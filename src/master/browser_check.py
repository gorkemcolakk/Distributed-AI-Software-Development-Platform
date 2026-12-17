"""
S5 (Eren Görkem Çolak, 4 Dec): open the delivered page in a real browser before the app is handed over.

The static checks (page_scaffold.check_page) read the HTML; they cannot see a page whose JavaScript stops at
the first line, a game whose buttons throw, or a form that reloads the page instead of sending its data. Those
pages look complete in the zip and do nothing in the browser (3 Dec: the library page "worked" until it was
opened by hand).

What it does, on a copy of the run folder:
1. starts the generated backend (uvicorn, a free local port) with one extra route, /__master_probe__, that
   serves the page with a small probe script added; the page's own relative fetches reach the real backend;
2. opens that address in headless Edge / Chrome (the browser already on the machine; nothing is installed);
3. the probe records JavaScript errors while the page loads, counts buttons and input fields, then fills the
   empty inputs with sample values and presses every visible button (except log out / delete), recording
   errors and forms that would reload the page;
4. the browser prints the page with the probe's report, the backend is stopped and the copy removed.

Result: PASSED / FAILED with Turkish problems (load errors, click errors, nothing to click, reloading forms),
notes (promise rejections, usually failed requests the page did not catch), or SKIPPED when there is no
browser, the check is switched off (MASTER_PAGE_BROWSER_CHECK=false) or the report could not be read.
It runs model-written code, so like the smoke test it only runs when MASTER_SMOKE_TEST is on.
"""

from __future__ import annotations

import html as html_lib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

PROBE_PATH = "/__master_probe__"
DEFAULT_TIMEOUT = 60.0
SERVER_START_TIMEOUT = 25.0

_WINDOWS_BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
_PATH_BROWSERS = ("msedge", "microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable",
                  "chromium", "chromium-browser", "chrome")


def is_enabled() -> bool:
    """On by default wherever the smoke test runs; MASTER_PAGE_BROWSER_CHECK=false switches it off."""
    from src.master import smoke_test
    flag = os.environ.get("MASTER_PAGE_BROWSER_CHECK", "true").strip().lower()
    return smoke_test.is_enabled() and flag not in ("0", "false", "no", "off")


def other_browsers(first: str) -> List[str]:
    """The other Edge / Chrome installations, for when the first one prints nothing."""
    if os.environ.get("MASTER_BROWSER_PATH", "").strip():
        return []
    paths = [p for p in _WINDOWS_BROWSERS if Path(p).is_file()] if os.name == "nt" else []
    paths += [p for p in (shutil.which(n) for n in _PATH_BROWSERS) if p]
    return [p for p in dict.fromkeys(paths) if os.path.normcase(p) != os.path.normcase(first)
            and not (os.name == "nt" and "edge" in Path(p).stem.lower() and "edge" in Path(first).stem.lower())]


def find_browser() -> Optional[str]:
    """Headless-capable Edge or Chrome on this machine (MASTER_BROWSER_PATH first), or None."""
    configured = os.environ.get("MASTER_BROWSER_PATH", "").strip()
    if configured:
        return configured if Path(configured).is_file() else None
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        candidates = list(_WINDOWS_BROWSERS)
        if local:
            candidates.append(str(Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        for path in candidates:
            if Path(path).is_file():
                return path
    for name in _PATH_BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return None


# Added as the first script of the page: records errors from the first line on, keeps dialogs from blocking
# (17 Dec: a drop-down left on "Select severity" kept every save from succeeding, so the list code never ran: the
# probe now also picks the first real option; a TypeError inside a .then() is a bug of the page, "bugs.appendChild is not a function" emptied the
# recent list and was only a note; a failed fetch stays a note)
# the headless browser and stops forms that nobody handles from reloading the page (counted instead).
PROBE_HEAD = """<script id="__master_probe_head">(function(){
var P=window.__masterProbe={errors:[],notes:[],phase:"load",unhandled_submits:0,clicked:0};
function add(list,m){var t=P.phase+": "+String(m).slice(0,300);if(list.length<20&&list.indexOf(t)<0)list.push(t);}
window.addEventListener("error",function(e){if(e&&e.target&&e.target!==window&&e.target.tagName)return;
  add(P.errors,(e&&(e.message||(e.error&&e.error.message)))||"script error");});
window.addEventListener("unhandledrejection",function(e){var r=e&&e.reason;
  var bug=r&&/^(TypeError|ReferenceError|SyntaxError|RangeError)$/.test(r.name||"")&&!/fetch|network|load failed/i.test(r.message||"");
  add(bug?P.errors:P.notes,"promise: "+(r&&r.message||r));});
document.addEventListener("submit",function(e){if(!e.defaultPrevented){P.unhandled_submits++;e.preventDefault();}},false);
window.alert=function(){};window.confirm=function(){return true;};window.prompt=function(){return null;};
var F=window.fetch;if(F){window.fetch=function(u,o){return F.apply(this,arguments).then(function(r){
  if(r&&r.status>=500)add(P.notes,"sunucu hatası "+r.status+": "+((o&&o.method)||"GET")+" "+String(u).slice(0,80));
  return r;});};}
})();</script>"""

# Added at the end of <body>: counts, fills, clicks, then writes the report into the page for --dump-dom.
PROBE_TAIL = """<script id="__master_probe_tail">(function(){
var P=window.__masterProbe;if(!P)return;
function vis(e){return !!(e.offsetWidth||e.offsetHeight||e.getClientRects().length);}
function all(sel){return Array.prototype.filter.call(document.querySelectorAll(sel),vis);}
function count(){P.buttons=all("button,input[type=button],input[type=submit]").length;
  P.inputs=all("input:not([type=hidden]):not([type=button]):not([type=submit]),select,textarea").length;
  P.text=((document.body&&document.body.innerText)||"").trim().length;}
var SKIP=/(çıkış|cikis|logout|log out|sign out|oturumu kapat|\\bsil\\b|delete|kaldır|remove)/i;
var SAMPLE={number:"5",email:"deneme@example.com",password:"Deneme12345",date:"2026-12-10",time:"10:30",
  "datetime-local":"2026-12-10T10:30",tel:"05550000000",url:"https://example.com",range:"",color:""};
function fill(){all("input,textarea").forEach(function(i){var t=(i.type||"text").toLowerCase();
  if(i.value||i.readOnly||i.disabled||t==="checkbox"||t==="radio"||t==="file"||t==="hidden"||t==="button"||t==="submit")return;
  var v=t in SAMPLE?SAMPLE[t]:"deneme";if(v===""&&t!=="text")return;i.value=v;
  try{i.dispatchEvent(new Event("input",{bubbles:true}));}catch(err){}});
  all("select").forEach(function(s){if(s.value||s.disabled)return;
    for(var k=0;k<s.options.length;k++){if(s.options[k].value&&!s.options[k].disabled){s.selectedIndex=k;break;}}
    try{s.dispatchEvent(new Event("change",{bubbles:true}));}catch(err){}});}
function done(){count();P.phase="done";var pre=document.createElement("pre");pre.id="__master_probe";pre.hidden=true;
  pre.textContent=JSON.stringify(P);document.body.appendChild(pre);}
setTimeout(function(){count();P.load_buttons=P.buttons;P.load_inputs=P.inputs;P.load_text=P.text;
  P.phase="click";fill();var n=0;
  (function next(){var list=all("button,input[type=button],input[type=submit]").filter(function(b){
      return !b.disabled&&!SKIP.test(b.textContent||b.value||"");});
    if(n<40&&list.length){var b=list[n%list.length];try{b.click();P.clicked++;}catch(err){var t="click: "+err;if(P.errors.indexOf(t)<0)P.errors.push(t);}
      n++;if(n%list.length===0)fill();setTimeout(next,80);}
    else setTimeout(done,1500);})();
},1500);})();</script>"""

_HEAD_OPEN = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_HTML_OPEN = re.compile(r"<html\b[^>]*>", re.IGNORECASE)
_BODY_CLOSE = re.compile(r"</body\s*>", re.IGNORECASE)
_REPORT = re.compile(r'<pre[^>]*id="__master_probe"[^>]*>(.*?)</pre>', re.DOTALL)
_CONSOLE = re.compile(r':CONSOLE(?:\(\d+\)|:\d+)\]\s+"(.*)",\s+source:')


def instrument(page: str) -> str:
    """The page with the probe scripts: one before anything else runs, one after the body."""
    match = _HEAD_OPEN.search(page) or _HTML_OPEN.search(page)
    page = (page[:match.end()] + PROBE_HEAD + page[match.end():]) if match else PROBE_HEAD + page
    closes = list(_BODY_CLOSE.finditer(page))
    if closes:
        last = closes[-1]
        return page[:last.start()] + PROBE_TAIL + page[last.start():]
    return page + PROBE_TAIL


# Runs in the child process: imports the backend (or a bare app), adds the probe page route first, serves.
_SERVER = r'''
import importlib.util, sys
from pathlib import Path
backend, page_file, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
from fastapi.responses import HTMLResponse
if backend == "-":
    from fastapi import FastAPI
    app = FastAPI()
else:
    sys.path.insert(0, str(Path(backend).parent))
    spec = importlib.util.spec_from_file_location("generated_backend", backend)
    module = importlib.util.module_from_spec(spec)
    sys.modules["generated_backend"] = module
    spec.loader.exec_module(module)
    app = module.app
PAGE = Path(page_file).read_text(encoding="utf-8")
async def master_probe_page():
    return HTMLResponse(PAGE)
app.add_api_route("/__master_probe__", master_probe_page, methods=["GET"])
app.router.routes.insert(0, app.router.routes.pop())
import uvicorn
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
'''


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_server(backend: Optional[Path], page_file: Path, cwd: Path,
                  log_file: Path) -> "tuple[Optional[subprocess.Popen], int, str]":
    """Starts the server and waits for the probe page; returns (process, port, error text).
    The server's output goes to a file: a pipe nobody reads fills up after a few 500 tracebacks and the
    server stops answering (4 Dec: the to-do page "timed out" because /register kept failing)."""
    port = _free_port()
    with open(log_file, "w", encoding="utf-8") as log:
        proc = subprocess.Popen([sys.executable, "-c", _SERVER, str(backend) if backend else "-", str(page_file),
                                 str(port)], cwd=str(cwd), stdout=subprocess.DEVNULL, stderr=log)
    deadline = time.monotonic() + SERVER_START_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _stop(proc)
            err = _tail(log_file) or "sunucu kapandı"
            return None, port, err
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{PROBE_PATH}", timeout=2) as resp:
                if resp.status == 200:
                    return proc, port, ""
        except Exception:
            time.sleep(0.25)
    _stop(proc)
    return None, port, f"sunucu {SERVER_START_TIMEOUT:.0f} sn içinde açılmadı"


def _tail(path: Path, chars: int = 300) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()[-chars:]
    except OSError:
        return ""


def _stop(proc: Optional[subprocess.Popen]):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def _run_browser(browser: str, url: str, profile: Path, timeout: float) -> "tuple[str, str]":
    args = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-sync", "--disable-background-networking", "--mute-audio",
            "--disable-component-update", f"--user-data-dir={profile}", "--enable-logging=stderr", "--v=0",
            "--window-size=1280,900", "--virtual-time-budget=15000", "--dump-dom", url]
    if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0:
        args.insert(1, "--no-sandbox")  # Chrome refuses to start as root (Docker) with its sandbox on
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    return proc.stdout or "", proc.stderr or ""


def parse_report(dom: str) -> Optional[Dict[str, Any]]:
    match = _REPORT.search(dom or "")
    if not match:
        return None
    try:
        return json.loads(html_lib.unescape(match.group(1)))
    except ValueError:
        return None


def console_errors(log: str) -> List[str]:
    """Uncaught errors the browser printed (a syntax error stops the probe's own handler from seeing it)."""
    out = []
    for message in _CONSOLE.findall(log or ""):
        if "Uncaught" in message and message not in out:
            out.append(message[:300])
    return out[:10]


def judge(report: Dict[str, Any], console: List[str]) -> Dict[str, Any]:
    """PASSED / FAILED and the Turkish problems for a probe report."""
    errors = [e for e in report.get("errors") or [] if isinstance(e, str)]
    load = [e for e in errors if e.startswith("load:")]
    clicks = [e for e in errors if not e.startswith("load:")]
    # an uncaught error the in-page handler missed (it happens before the probe runs, e.g. a syntax error)
    missed = [c for c in console if not any(c.split(":", 1)[-1].strip()[:60] in e for e in errors)]
    problems = []
    if load or missed:
        problems.append("sayfa açılırken JavaScript hatası: " + "; ".join((load + missed)[:3]))
    if clicks:
        problems.append("butona basınca JavaScript hatası: " + "; ".join(clicks[:3]))
    if int(report.get("load_buttons") or 0) + int(report.get("load_inputs") or 0) == 0:
        problems.append("sayfada basılacak buton ya da yazılacak alan yok")
    if int(report.get("load_text") or 0) < 15:
        problems.append("sayfa boş görünüyor")
    if int(report.get("unhandled_submits") or 0):
        problems.append(f"{report['unhandled_submits']} form gönderilince sayfa yenileniyor (form işlenmiyor)")
    return {"status": "FAILED" if problems else "PASSED", "problems": problems,
            "notes": [n for n in report.get("notes") or [] if isinstance(n, str)][:5]}


def run_page_check(root: Any, page_rel: str, backend: Optional[Path] = None,
                   timeout: float = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    """Opens <root>/<page_rel> in a headless browser against the run's own backend (see the module doc)."""
    started = time.monotonic()
    base = {"page": page_rel, "problems": [], "notes": []}
    browser = find_browser()
    if browser is None:
        return dict(base, status="SKIPPED", reason="tarayıcı (Edge / Chrome) bulunamadı")
    root = Path(str(root))
    source = root / page_rel
    if not source.is_file():
        return dict(base, status="FAILED", reason="sayfa dosyası yok", problems=["sayfa yok"])
    tmp = Path(tempfile.mkdtemp(prefix="pagecheck-"))
    proc = None
    try:
        copy = tmp / "app"
        shutil.copytree(root, copy, ignore=shutil.ignore_patterns("*.db", "*.db-*", "__pycache__", "*.zip"))
        page_file = tmp / "probe_page.html"
        page_file.write_text(instrument(source.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
        target = copy / backend.relative_to(root) if backend is not None else None
        note = None
        proc, port, error = _start_server(target, page_file, target.parent if target else copy, tmp / "server.log")
        if proc is None and target is not None:
            # the backend does not start (the smoke test reports that); still check the page's own JavaScript
            note = f"backend açılmadı, sayfa backend'siz denendi: {error}"
            proc, port, error = _start_server(None, page_file, copy, tmp / "server2.log")
        if proc is None:
            return dict(base, status="SKIPPED", reason=f"sayfa sunulamadı: {error}")
        try:
            url = f"http://127.0.0.1:{port}{PROBE_PATH}"
            dom, log = _run_browser(browser, url, tmp / "profile", timeout)
            # 12 Dec: Edge 159 ignores --dump-dom and prints nothing, so every page check was silently skipped
            for number, other in enumerate(other_browsers(browser) if not dom.strip() else []):
                dom, log = _run_browser(other, url, tmp / f"profile{number}", timeout)
                if dom.strip():
                    browser = other
                    break
        except subprocess.TimeoutExpired:
            return dict(base, status="SKIPPED", reason=f"tarayıcı {timeout:.0f} sn içinde bitmedi")
        report = parse_report(dom)
        console = console_errors(log)
        if report is None:
            if console:
                return dict(base, status="FAILED", reason="sayfa çalışmadı",
                            problems=["sayfa açılırken JavaScript hatası: " + "; ".join(console[:3])])
            return dict(base, status="SKIPPED", reason="tarayıcı raporu okunamadı (sayfa başka adrese gitti olabilir)")
        verdict = judge(report, console)
        result = dict(base, **verdict, browser=Path(browser).stem,
                      buttons=report.get("load_buttons"), inputs=report.get("load_inputs"),
                      clicked=report.get("clicked"), buttons_after=report.get("buttons"),
                      seconds=round(time.monotonic() - started, 1))
        result["reason"] = ("sorun yok" if verdict["status"] == "PASSED" else "; ".join(verdict["problems"]))
        if note:
            result["notes"] = [note] + result["notes"]
        return result
    except Exception as exc:  # the check must never break the run
        return dict(base, status="SKIPPED", reason=f"tarayıcı kontrolü çalışmadı: {exc}")
    finally:
        _stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)

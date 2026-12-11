"""
Frontend Specialist Agent implementation.
Generates a self-contained HTML/CSS/JS page with local Ollama inference
(default: qwen2.5-coder:7b since Dec 5; FRONTEND_AGENT_MODEL overrides it, e.g. back to 3b).

S3-03 (Kübra Hepcan):
- Sends a structured prompt to local Ollama and expects one ```html code block.
- Validates the reply before the task can succeed: empty, prose-only, malformed or
  truncated (no closing </html>) output makes the task FAILED, never "successful".
- When Ollama is unreachable, an optional, clearly labelled fallback template is returned
  (generation_mode="fallback"); with fallback disabled the task fails instead.
- Returns the generated file in ``files`` so the Master writes it under workspaces/{run_id}/.
- No hardcoded secrets or tokens.
"""

import html
import json
import os
import re
import socket
import urllib.error
import urllib.request
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.agents.api_contract import contract_endpoints, off_contract, path_matches
from src.agents.base_agent import BaseAgent, AgentCapabilityProfile
from src.master.workspace import normalize_relative_path


class ModelOutputError(ValueError):
    """The model answered, but the reply is not usable HTML (empty, prose-only, malformed, truncated)."""


class OllamaCallError(RuntimeError):
    """Ollama could not be reached or returned an HTTP/protocol error."""

    def __init__(self, message: str, error_type: str = "UNKNOWN", status_code: Optional[int] = None):
        super().__init__(message)
        self.error_type = error_type  # TIMEOUT, CONNECTION_REFUSED, NOT_FOUND, HTTP_ERROR, INVALID_RESPONSE
        self.status_code = status_code


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, "").strip() or default))
    except ValueError:
        return default


# S5-03 (Dec 5): qwen2.5-coder:7b replaces 3b. Measured on the frontend worker (RTX 5050, 8 GB):
# library page with the 8192 context in 22-37 s, 100% GPU, 5.0 GB, accepted with no correction and every
# contract endpoint used (3b needed 2 corrections and still left out the return action).
# The worker reads FRONTEND_AGENT_MODEL from .env; the Master passes the model from agents_config.json.
DEFAULT_MODEL = "qwen2.5-coder:7b"

# S5-03 (Nov 26 test): 2048 output tokens cut the page before </body></html>.
DEFAULT_NUM_PREDICT = 4096
# The prompt (~1.5k tokens with the contract) plus 4096 output tokens must fit in the context window;
# Ollama's default window is smaller, which would cut the page again.
DEFAULT_NUM_CTX = 8192

# S5-03: the small model (qwen2.5-coder:3b) does not get the design right every time, so the agent
# owns the stylesheet. The model only writes the HTML skeleton and JS using these classes;
# the agent puts this block into <head> after validation.
BASE_CSS_ID = "app-base-css"
BASE_CSS = """:root{--bg:#f6f7fb;--surface:#fff;--text:#1f2937;--muted:#6b7280;--primary:#2563eb;--primary-dark:#1d4ed8;
--accent:#f59e0b;--danger:#dc2626;--success:#16a34a;--border:#e5e7eb;--radius:12px;--shadow:0 2px 8px rgba(0,0,0,.06)}
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--text);line-height:1.5}
.app-header{background:var(--primary);color:#fff;padding:16px 24px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.app-header h1{margin:0;font-size:1.5rem}
.app-header nav{display:flex;gap:8px;flex-wrap:wrap}
.app-header nav a,.app-header nav button{color:#fff;background:rgba(255,255,255,.15);border:0;border-radius:8px;padding:6px 12px;text-decoration:none;font:inherit;cursor:pointer}
.container{max-width:1100px;margin:0 auto;padding:24px 16px}
.section{margin-bottom:32px}
.section h2{margin:0 0 12px;font-size:1.25rem}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:16px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);box-shadow:var(--shadow);padding:16px;display:flex;flex-direction:column;gap:8px}
.card h3{margin:0;font-size:1.05rem}
.price{font-weight:700;color:var(--primary)}
.muted{color:var(--muted);font-size:.9rem}
button{border:0;border-radius:8px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer;background:var(--border);color:var(--text)}
.form button[type=submit]{background:var(--primary);color:#fff}
.btn{display:inline-block;border:0;border-radius:8px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer;background:var(--border);color:var(--text)}
.btn:disabled{opacity:.6;cursor:not-allowed}
.btn-primary{background:var(--primary);color:#fff}
.btn-primary:hover{background:var(--primary-dark)}
.btn-danger{background:var(--danger);color:#fff}
.form{display:flex;flex-direction:column;gap:10px;max-width:420px}
.form label{font-weight:600;font-size:.9rem}
.form input,.form select,.form textarea{padding:10px 12px;border:1px solid var(--border);border-radius:8px;font:inherit;background:#fff}
.tabs{display:flex;gap:8px;margin-bottom:12px;border-bottom:1px solid var(--border)}
.tab{background:none;border:0;border-bottom:3px solid transparent;padding:8px 12px;font:inherit;cursor:pointer;color:var(--muted)}
.tab.active{border-color:var(--primary);color:var(--text);font-weight:600}
.hidden{display:none!important}
.alert{padding:10px 14px;border-radius:8px;margin:8px 0;background:#eff6ff;color:#1e40af}
.alert-success{background:#f0fdf4;color:#166534}
.alert-error{background:#fef2f2;color:#991b1b}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:.8rem;background:var(--border)}
.list{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:8px}
.list li{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:10px 14px;display:flex;justify-content:space-between;align-items:center;gap:8px}
.total{font-weight:700;text-align:right}
table{width:100%;border-collapse:collapse;background:var(--surface)}
th,td{padding:8px 12px;border-bottom:1px solid var(--border);text-align:left}
.board{display:grid;grid-template-columns:repeat(3,76px);gap:8px;justify-content:center;margin:12px 0}
.board.four{grid-template-columns:repeat(4,68px)}
.board button{height:76px;font-size:2rem;background:var(--surface);border:1px solid var(--border)}
.keys{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;max-width:340px}
.display{font-size:2rem;font-weight:700;text-align:right;padding:12px 16px;background:var(--surface);border:1px solid var(--border);border-radius:8px;min-height:3.4rem;max-width:340px;overflow-wrap:anywhere}
@media (max-width:600px){.app-header{padding:12px 16px}.container{padding:16px}.form{max-width:none}}"""

# Shown to the model so it uses the stylesheet instead of writing its own
CSS_CLASS_GUIDE = (
    "header.app-header (top bar: <h1> app name + <nav>), main.container (page body), section.section (+ <h2>), "
    "div.grid (responsive card grid), div.card (one item; h3, p.muted, span.price, buttons), "
    "button.btn / .btn-primary / .btn-danger, form.form (label + input stacked), div.tabs + button.tab "
    "(.active marks the open tab), .hidden (hide an element), div.alert / .alert-success / .alert-error "
    "(messages), span.badge (status), ul.list (rows: order items, cart lines), div.total (cart sum), table"
)
# S5 (4 Dec): games and tools (XOX, calculator, converter) need a board, a keypad and a big result line
TOOL_CLASS_GUIDE = (
    "div.board (game board: a 3x3 grid of cell <button>s; div.board.four for 4x4), div.keys (4-column keypad "
    "of <button>s, e.g. a calculator), div.display (big result / current value line)"
)

_HEAD_OPEN = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_HEAD_CLOSE = re.compile(r"</head\s*>", re.IGNORECASE)
_HTML_OPEN = re.compile(r"<html\b[^>]*>", re.IGNORECASE)


def apply_base_css(code: str) -> str:
    """
    Puts the agent's stylesheet at the end of <head>: after <meta charset> (which must stay in the first
    1024 bytes) and before <body>. The model is told not to write its own <style>.
    """
    if f'id="{BASE_CSS_ID}"' in code:
        return code
    block = f'<style id="{BASE_CSS_ID}">\n{BASE_CSS}\n</style>\n'
    match = _HEAD_CLOSE.search(code)
    if match:
        return f"{code[:match.start()]}{block}{code[match.start():]}"
    match = _HEAD_OPEN.search(code)
    if match:
        return f"{code[:match.end()]}\n{block}{code[match.end():]}"
    match = _HTML_OPEN.search(code)
    if match:  # validate_ui_code does not require <head>
        return f"{code[:match.end()]}\n<head>\n{block}\n</head>{code[match.end():]}"
    return code


_CODE_BLOCK = re.compile(r"```[ \t]*(?:html|htm)?[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_html_code(raw_response: str) -> str:
    """Takes the fenced html code block from the model reply, or the whole reply if nothing is fenced."""
    if not raw_response or not raw_response.strip():
        raise ModelOutputError("Model boş yanıt döndürdü.")
    blocks = [b.strip() for b in _CODE_BLOCK.findall(raw_response) if b.strip()]
    if blocks:
        return max(blocks, key=len)
    return raw_response.strip()


_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                        "param", "source", "track", "wbr"})
# Tags that do not show anything to the user; they do not count as UI elements.
_NON_VISIBLE = frozenset({"html", "head", "title", "meta", "link", "style", "script", "body"})
_COMPONENT_TAGS = ("nav", "header", "main", "section", "form", "table", "button", "input",
                   "select", "textarea", "ul", "ol", "footer", "canvas", "svg")
MIN_UI_ELEMENTS = 3


# Tags whose end tag HTML lets the author leave out; a missing </li> or </p> is not a mistake.
_OPTIONAL_END = frozenset({"li", "p", "td", "th", "tr", "thead", "tbody", "tfoot", "option", "optgroup",
                           "dt", "dd", "colgroup", "rt", "rp", "caption"})
# Text of these elements is what the user reads (used for the English label warning)
_LABEL_TAGS = frozenset({"button", "label", "h1", "h2", "h3", "a", "th", "legend", "option"})
MAX_REPORTED_TAG_ISSUES = 5


class _HtmlInspector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.start_tags: Dict[str, int] = {}
        self.end_tags: Dict[str, int] = {}
        self.visible_elements = 0
        self.stack: List[Tuple[str, int]] = []   # (tag, line) of elements still open
        self.tag_issues: List[str] = []           # S5-03: unclosed / stray tags
        self.title_text = ""
        self.h1_text = ""
        self.label_texts: List[str] = []
        self.placeholders: List[str] = []
        self.scripts: List[str] = []
        self._text_target: Optional[str] = None
        self._text_buf: List[str] = []

    def _count_start(self, tag, attrs):
        self.start_tags[tag] = self.start_tags.get(tag, 0) + 1
        if tag not in _NON_VISIBLE:
            self.visible_elements += 1
        for name, value in attrs:
            if name == "placeholder" and value:
                self.placeholders.append(value.strip())

    def handle_starttag(self, tag, attrs):
        self._count_start(tag, attrs)
        if tag in _VOID_TAGS:
            return
        self.stack.append((tag, self.getpos()[0]))
        if self._text_target is None and (tag in ("title", "h1", "script") or tag in _LABEL_TAGS):
            self._text_target, self._text_buf = tag, []

    def handle_startendtag(self, tag, attrs):
        # <div/> counts as opened and closed; it never stays on the stack
        self._count_start(tag, attrs)
        if tag not in _VOID_TAGS:
            self.end_tags[tag] = self.end_tags.get(tag, 0) + 1

    def handle_data(self, data):
        if self._text_target is not None:
            self._text_buf.append(data)

    def handle_endtag(self, tag):
        self.end_tags[tag] = self.end_tags.get(tag, 0) + 1
        if tag in _VOID_TAGS:
            return
        if self._text_target == tag:
            self._store_text(tag, "".join(self._text_buf))
            self._text_target = None
        if not any(open_tag == tag for open_tag, _ in self.stack):
            self.tag_issues.append(f"</{tag}> açılmadan kapatılmış (satır {self.getpos()[0]})")
            return
        while self.stack:
            open_tag, line = self.stack.pop()
            if open_tag == tag:
                break
            if open_tag not in _OPTIONAL_END:
                self.tag_issues.append(f"<{open_tag}> (satır {line}) kapatılmamış")

    def _store_text(self, tag, text):
        if tag == "script":
            self.scripts.append(text)
            return
        text = " ".join(text.split())
        if tag == "title" and not self.title_text:
            self.title_text = text
        elif tag == "h1" and not self.h1_text:
            self.h1_text = text
        if tag in _LABEL_TAGS and text:
            self.label_texts.append(text)

    def finish(self):
        for open_tag, line in self.stack:
            if open_tag not in _OPTIONAL_END:
                self.tag_issues.append(f"<{open_tag}> (satır {line}) kapatılmamış")
        self.stack = []


def inspect_html(code: str) -> _HtmlInspector:
    inspector = _HtmlInspector()
    try:
        inspector.feed(code)
        inspector.close()
    except Exception as exc:  # HTMLParser rarely raises, but never trust model output
        raise ModelOutputError(f"Model çıktısı HTML olarak okunamadı: {exc}") from exc
    inspector.finish()
    return inspector


def validate_ui_code(code: str) -> Tuple[int, List[str]]:
    """
    Checks that the reply is a complete HTML document with real UI elements and balanced tags.
    Returns (visible_element_count, detected_components). Raises ModelOutputError otherwise.
    """
    if not code or not code.strip():
        raise ModelOutputError("Model çıktısı boş.")

    inspector = inspect_html(code)
    starts, ends = inspector.start_tags, inspector.end_tags
    if "html" not in starts or "body" not in starts:
        raise ModelOutputError("Model çıktısı geçerli bir HTML sayfası değil (<html> / <body> yok).")
    if not ends.get("html") or not ends.get("body"):
        raise ModelOutputError("Model çıktısı yarım kalmış (</body> veya </html> yok).")
    for tag in ("script", "style"):
        if starts.get(tag, 0) > ends.get(tag, 0):
            raise ModelOutputError(f"Model çıktısında kapatılmamış <{tag}> bloğu var.")
    if inspector.tag_issues:
        shown = inspector.tag_issues[:MAX_REPORTED_TAG_ISSUES]
        more = len(inspector.tag_issues) - len(shown)
        raise ModelOutputError("Model çıktısında uyumsuz etiketler var: " + "; ".join(shown)
                               + (f" (+{more} daha)" if more > 0 else ""))
    if inspector.visible_elements < MIN_UI_ELEMENTS:
        raise ModelOutputError(
            f"Model çıktısında yeterli arayüz öğesi yok ({inspector.visible_elements} < {MIN_UI_ELEMENTS}).")

    components = [tag for tag in _COMPONENT_TAGS if starts.get(tag)]
    return inspector.visible_elements, components


# ---------------------------------------------------------------- S5-03: app name and Turkish labels
GENERIC_TITLES = frozenset({
    "", "frontend", "frontend interface", "frontend ui", "frontend ui/ux", "frontend page", "ui", "user interface",
    "web app", "web application", "web page", "app", "application", "my app", "document", "untitled", "home",
    "generated ui", "index", "kullanıcı arayüzü", "arayüz", "uygulama", "ana sayfa",
})


# Words that do not name an application (they appear in almost every requirement / title)
_NAME_FILLER_STEMS = frozenset({
    "uygu", "sist", "plat", "yöne", "sayf", "aray", "port", "pane", "proj", "web", "app", "onli", "isti",
    "için", "bir", "olan", "olsu", "yapı", "kull", "the", "and", "with", "syst", "mana", "appl", "page",
})
_WORD = re.compile(r"[a-zçğıöşüâîû]+")


def _tr_lower(text: str) -> str:
    return str(text or "").replace("I", "ı").replace("İ", "i").lower()


def _name_stems(text: str) -> set:
    """First 4 letters of each meaningful word ('Kulübü' and 'kulübü' -> 'kulü'), without filler words."""
    stems = {w[:4] for w in _WORD.findall(_tr_lower(text)) if len(w) >= 3}
    return stems - _NAME_FILLER_STEMS


_APP_NOUN = re.compile(r"((?:[a-zçğıöşüâîû]+\s+){1,3})(?:uygulamas[ıi]|sistemi|sitesi|platformu|portal[ıi])\b")


def app_name_stems(requirement: str) -> set:
    """
    Stems of the app's own name in a Turkish requirement: up to 3 words right before 'uygulaması /
    sistemi / sitesi / platformu' ("bir kütüphane uygulaması" -> {'kütü'}, "kafe için sipariş uygulaması"
    -> {'kafe', 'sipa'}). Empty when the requirement does not name the app that way.
    """
    stems: set = set()
    for match in _APP_NOUN.finditer(_tr_lower(requirement)):
        stems |= _name_stems(match.group(1))
    return stems


def check_app_title(code: str, task: Dict[str, Any]) -> str:
    """
    <title> (and <h1>, if any) must name the application: not 'Frontend Interface' or the task title, and
    (S5-03, Nov 30) built from the requirement's own words - a book club page titled 'Kütüphane' is rejected.
    Returns the title.
    """
    inspector = inspect_html(code)
    task_title = " ".join(str(task.get("title") or "").split()).lower()
    for label, text in (("<title>", inspector.title_text), ("<h1>", inspector.h1_text)):
        norm = text.lower().strip(" -|:")
        if label == "<h1>" and not norm:
            continue  # a page without <h1> is allowed; the title still names the app
        if norm in GENERIC_TITLES or (task_title and norm == task_title) or "frontend" in norm:
            raise ModelOutputError(f"Sayfa başlığı uygulamanın adı değil ({label}: '{text or '(boş)'}'). "
                                   "Gereksinimden, gereksinimin dilinde kısa bir uygulama adı kullanılmalı.")

    context = task.get("context_artifacts") or {}
    source = " ".join(str(context.get(k) or "") for k in ("requirement", "project_title"))
    # Dec 3: a library ("kütüphane uygulaması") page was titled 'Kitap Kulübü' and passed because the
    # requirement also says "kitapları". When the requirement names the app ("bir X Y uygulaması"),
    # the title must share a word with that name, not with any word of the requirement.
    named = app_name_stems(source)
    if named and not (_name_stems(inspector.title_text) & named):
        raise ModelOutputError(
            f"Sayfa başlığı ('{inspector.title_text}') gereksinimdeki uygulamanın adını kullanmıyor. Başlık, "
            "gereksinimde 'uygulaması / sistemi / sitesi' kelimesinden hemen önce gelen kelimelerden oluşmalı "
            "(farklı ya da daha genel bir ad kullanmayın).")
    source_stems = _name_stems(source)
    if source_stems and not (_name_stems(inspector.title_text) & source_stems):
        raise ModelOutputError(
            f"Sayfa başlığı ('{inspector.title_text}') gereksinimdeki uygulamayı anlatmıyor; gereksinimde geçen "
            "kelimeler başlıkta yok. Başlık, gereksinimin uygulamaya verdiği adla aynı kelimelerden oluşmalı "
            "(daha genel ya da farklı bir kelime kullanmayın).")
    return inspector.title_text


ENGLISH_LABELS = frozenset({
    "login", "log in", "sign in", "register", "sign up", "logout", "log out", "submit", "add", "add to cart",
    "cart", "shopping cart", "my orders", "orders", "order", "place order", "checkout", "products", "menu",
    "password", "email", "username", "name", "price", "quantity", "total", "delete", "remove", "save", "cancel",
    "edit", "update", "search", "welcome", "home", "create", "send", "back", "next", "items", "description",
})


def find_english_labels(code: str) -> List[str]:
    """Visible button/label/heading texts and placeholders that are plain English words (warning only)."""
    inspector = inspect_html(code)
    found = []
    for text in inspector.label_texts + inspector.placeholders:
        if text.lower().strip(" :!?.*") in ENGLISH_LABELS and text not in found:
            found.append(text)
    return found


# ---------------------------------------------------------------- S5-03: fetch() calls vs. the shared contract
_FETCH = re.compile(r"\bfetch\s*\(\s*")
_STRING = re.compile(r"""(['"`])((?:\\.|(?!\1).)*)\1""", re.DOTALL)
_BASE_PLUS = re.compile(r"[A-Za-z_$][\w$.]*\s*\+\s*")
_METHOD = re.compile(r"""\bmethod\s*:\s*(['"`])(\w+)\1""", re.IGNORECASE)


def _call_args(text: str, start: int) -> str:
    """Text of the fetch( ... ) arguments, up to the parenthesis that closes the call."""
    depth, i, quote = 1, start, None
    while i < len(text) and depth:
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    return text[start:i - 1] if not depth else text[start:i]


def _normalize_fetch_path(url: str, has_tail: bool) -> Optional[str]:
    url = re.sub(r"\$\{[^}]*\}", "{}", url.strip())
    if "://" in url:
        url = "/" + url.split("://", 1)[1].partition("/")[2]
    if url.startswith("{}/"):        # `${API_BASE}/orders`
        url = url[2:]
    if has_tail:                      # '/orders/' + id
        url = url.rstrip("/") + "/{}"
    if not url or url.startswith("{}"):
        return None                   # fully dynamic URL: cannot be checked
    if not url.startswith("/"):
        url = "/" + url.lstrip("./")
    return url.split("?", 1)[0].split("#", 1)[0]


def _literal_url(arg: str) -> Optional[Tuple[str, str]]:
    """(path, text after the URL) of a URL argument: 'x', `x`, "x", BASE + 'x' or '/x/' + id; None if dynamic."""
    head = arg.lstrip()
    base = _BASE_PLUS.match(head)
    if base:
        head = head[base.end():]
    literal = _STRING.match(head)
    if not literal:
        return None
    url, rest = literal.group(2), head[literal.end():]
    # Dec 7 (real model): '/reservations/' + id + '/cancel' was read as /reservations/{} and a page that
    # called a contract endpoint was rejected as off-contract. Follow every '+' piece, not only the first.
    while True:
        plus = re.match(r"\s*\+\s*", rest)
        if not plus:
            break
        rest = rest[plus.end():]
        piece = _STRING.match(rest)
        if piece:
            url += re.sub(r"\$\{[^}]*\}", "{}", piece.group(2))
            rest = rest[piece.end():]
            continue
        end = _expression_end(rest)
        if end == 0:
            break
        url = url.rstrip("/") + "/{}"
        rest = rest[end:]
    path = _normalize_fetch_path(url, has_tail=False)
    return (path, rest) if path is not None else None


def _expression_end(text: str) -> int:
    """Length of one JS operand (id, row.id, encodeURIComponent(x), a[0]) up to a top-level + , or )."""
    depth, quote, i = 0, None, 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and ch in "+,":
            break
        i += 1
    return len(text[:i].rstrip())


def _split_args(args: str) -> List[str]:
    """Top-level arguments of a call (commas inside strings, (), [] and {} do not split)."""
    parts, depth, quote, start, i = [], 0, None, 0, 0
    while i < len(args):
        ch = args[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(args[start:i])
            start = i + 1
        i += 1
    parts.append(args[start:])
    return [p.strip() for p in parts if p.strip()]


def _body_after(text: str, pos: int) -> str:
    """Body of a function whose parameter list ends at ``pos``: a {...} block or an arrow expression."""
    i = pos
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    if text.startswith("=>", i):
        i += 2
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
    if i >= len(text) or text[i] != "{":
        end = min([e for e in (text.find("\n", i), text.find(";", i)) if e != -1] or [len(text)])
        return text[i:end]
    depth, j, quote = 0, i, None
    while j < len(text):
        ch = text[j]
        if quote:
            if ch == "\\":
                j += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
        j += 1
    return text[i:]


# function name(a, b) { ... }  /  const name = async (a, b) => ...  /  const name = function (a) { ... }
_FUNC_DEF = re.compile(
    r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)"
    r"|\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\s*)?\(([^)]*)\)")
_HTTP_LITERAL = re.compile(r"""^(['"`])(GET|POST|PUT|PATCH|DELETE)\1$""", re.IGNORECASE)


def _fetch_wrappers(code: str) -> Dict[str, Tuple[int, Optional[str], Optional[int]]]:
    """
    S5-03 (Dec 3, real model): the library page loaded its lists through a helper -
    ``async function fetchData(path) { fetch(path, {headers}) }`` called as ``fetchData('/books')`` -
    which a plain fetch('...') search does not see. Returns {name: (url_param_index, fixed_method,
    method_param_index)} for every function that passes one of its parameters to fetch() as the URL.
    """
    wrappers: Dict[str, Tuple[int, Optional[str], Optional[int]]] = {}
    for match in _FUNC_DEF.finditer(code):
        name = match.group(1) or match.group(3)
        raw_params = match.group(2) if match.group(1) else match.group(4)
        params = [p.split("=")[0].strip() for p in (raw_params or "").split(",")]
        if not name or name == "fetch" or not any(params):
            continue
        body = _body_after(code, match.end())
        for call in _FETCH.finditer(body):
            args = _split_args(_call_args(body, call.end()))
            if not args:
                continue
            url = args[0]
            base = _BASE_PLUS.match(url)
            url_tail = url[base.end():] if base else url
            names_in_url = re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", url_tail) or [url_tail.split("+")[0].strip()]
            index = next((params.index(n) for n in names_in_url if n in params), None)
            if index is None:
                continue
            options = ",".join(args[1:])
            fixed = _METHOD.search(options)
            method_param = None
            if not fixed:
                ref = re.search(r"\bmethod\s*:\s*([A-Za-z_$][\w$]*)|[{,]\s*method\s*[,}]", options)
                if ref:
                    target = ref.group(1) or "method"
                    method_param = params.index(target) if target in params else None
            wrappers[name] = (index, fixed.group(2).upper() if fixed else None, method_param)
            break
    return wrappers


def find_fetch_calls(code: str) -> List[Tuple[str, str]]:
    """
    (METHOD, path) of every fetch() whose URL is a literal, a template string or BASE + literal, plus
    calls made through small helpers that forward a URL parameter to fetch (fetchData('/books')).
    """
    calls = []
    for match in _FETCH.finditer(code):
        found = _literal_url(_call_args(code, match.end()))
        if not found:
            continue
        path, rest = found
        method = _METHOD.search(rest)
        calls.append(((method.group(2).upper() if method else "GET"), path))

    for name, (url_index, fixed_method, method_index) in _fetch_wrappers(code).items():
        for use in re.finditer(r"(?<![\w$.])" + re.escape(name) + r"\s*\(", code):
            if re.search(r"function\s+$", code[max(0, use.start() - 20):use.start()]):
                continue  # the definition itself
            args = _split_args(_call_args(code, use.end()))
            if url_index >= len(args):
                continue
            found = _literal_url(args[url_index])
            if not found:
                continue
            method = fixed_method
            if method_index is not None and method_index < len(args):
                literal = _HTTP_LITERAL.match(args[method_index])
                method = literal.group(2).upper() if literal else method
            if method is None:
                in_options = _METHOD.search(",".join(a for k, a in enumerate(args) if k != url_index))
                literals = [_HTTP_LITERAL.match(a) for a in args]
                method = (in_options.group(2) if in_options
                          else next((m.group(2) for m in literals if m), "GET")).upper()
            calls.append((method, found[0]))
    return calls


def list_endpoints(endpoints: List[Tuple[str, str]]) -> List[str]:
    """Paths of the contract's list reads: GET without a {param} (GET /books, GET /menu), not / or /health."""
    return [p for m, p in endpoints
            if m == "GET" and "{" not in p and ":" not in p and p.rstrip("/") not in ("", "/health")]


def missing_list_loads(code: str, endpoints: List[Tuple[str, str]]) -> List[str]:
    """
    S5-03 (Dec 1): list endpoints the page never fetches. A book club page that never calls GET /books
    (or a restaurant page that never calls GET /menu) shows nothing the app is about.
    """
    calls = find_fetch_calls(code)
    return [f"GET {p}" for p in list_endpoints(endpoints)
            if not any(m == "GET" and path_matches(p, c) for m, c in calls)]


# Sign-up / log-in are optional for the page (a restaurant customer only needs the menu); they never
# count as the app's actions.
_AUTH_SEGMENTS = frozenset({"register", "login", "logout", "signup", "signin", "token", "auth", "me"})
_WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")


def action_endpoints(endpoints: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """
    S5-03 (Dec 2): the contract's add / do endpoints (POST /loans, POST /orders, DELETE /loans/{id}),
    i.e. every write except sign-up and log-in.
    """
    out = []
    for method, path in endpoints:
        segments = [s.lower() for s in path.strip("/").split("/") if s]
        if method in _WRITE_METHODS and not (set(segments) & _AUTH_SEGMENTS):
            out.append((method, path))
    return out


def missing_actions(code: str, endpoints: List[Tuple[str, str]]) -> List[str]:
    """
    S5-03 (Dec 2): action endpoints the page never calls. The library page listed books but had no
    'Ödünç Al' button: POST /loans was never called, so the user could not do what the app is for.
    """
    calls = find_fetch_calls(code)
    return [f"{m} {p}" for m, p in action_endpoints(endpoints)
            if not any(cm == m and path_matches(p, cp) for cm, cp in calls)]


def contract_request_fields(context: Optional[Dict[str, Any]]) -> Dict[Tuple[str, str], List[str]]:
    """(METHOD, path) -> request field names, from the shared contract (used to tell the model what to send)."""
    fields: Dict[Tuple[str, str], List[str]] = {}
    for ep in ((context or {}).get("shared_contract") or {}).get("endpoints") or []:
        if isinstance(ep, dict):
            names = [str(f.get("name") if isinstance(f, dict) else f) for f in ep.get("request") or []]
            fields[(str(ep.get("method") or "").upper(), str(ep.get("path") or "").strip())] = [n for n in names if n]
    return fields


def _off_contract_hints(off: List[str], endpoints: List[Tuple[str, str]]) -> str:
    """
    Targeted advice for the retry prompt. Dec 1 (real model): after loading GET /books the page also asked
    for GET /books/{id}, which the contract does not have, and repeated it on the retry.
    """
    hints = []
    for label in off:
        method, _, path = label.partition(" ")
        for base in list_endpoints(endpoints):
            if method == "GET" and path.startswith(base.rstrip("/") + "/"):
                hints.append(f"{label} yok: tek bir kaydın ayrıntısı için yeni istek atmayın, GET {base} ile "
                             "zaten yüklenen listedeki veriyi kullanın.")
                break
    return (" ".join(hints) + " ") if hints else ""


def check_fetch_against_contract(code: str, endpoints: List[Tuple[str, str]]) -> Dict[str, Any]:
    """Warnings, never a failure: fetch calls outside the contract and contract endpoints the page never calls."""
    calls = find_fetch_calls(code)
    warnings = [f"Sözleşmede olmayan çağrı: {label}" for label in off_contract(calls, endpoints)]
    if not calls:
        warnings.append("Sayfa sözleşmedeki hiçbir uç noktayı fetch ile çağırmıyor.")
    missing = missing_list_loads(code, endpoints)
    if missing and calls:
        warnings.append("Sayfa şu listeleri yüklemiyor (veriler ekranda görünmez): " + ", ".join(missing))
    actions = missing_actions(code, endpoints)
    if actions and calls:
        warnings.append("Sayfa şu işlemleri sunmuyor (kullanıcı bunları yapamaz): " + ", ".join(actions))
    unused = [f"{m} {p}" for m, p in endpoints
              if not any(cm == m and path_matches(p, cp) for cm, cp in calls)]
    return {"fetch_calls": sorted({f"{m} {p}" for m, p in calls}), "contract_warnings": warnings,
            "unused_endpoints": unused}


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", value or "").strip("_").lower()
    return slug or "generated"


class FrontendAgent(BaseAgent):
    """Specialized Agent for Frontend UI/UX development."""

    def __init__(self, agent_id: str = None, name: str = "Frontend Specialist Agent",
                 model_name: Optional[str] = None, use_ollama: Optional[bool] = None,
                 ollama_host: Optional[str] = None, timeout: Optional[float] = None,
                 fallback_enabled: Optional[bool] = None,
                 llm_client: Optional[Callable[[str], str]] = None,
                 num_predict: Optional[int] = None, num_ctx: Optional[int] = None):
        profile = AgentCapabilityProfile(
            coding_score=98.0,
            reasoning_score=88.0,
            context_capacity=95.0,
            specialties=["frontend", "ui_ux", "react", "css_design_system"]
        )
        # explicit argument (Master: agents_config.json) > FRONTEND_AGENT_MODEL (.env, worker) > DEFAULT_MODEL
        model_name = (model_name or os.getenv("FRONTEND_AGENT_MODEL", "").strip() or DEFAULT_MODEL)
        super().__init__(agent_id=agent_id, name=name, model_name=model_name, capability_profile=profile)
        self.use_ollama = _env_flag("FRONTEND_AGENT_USE_OLLAMA", True) if use_ollama is None else use_ollama
        self.ollama_host = (ollama_host or os.getenv("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        self.timeout = float(timeout if timeout is not None else os.getenv("OLLAMA_TIMEOUT", "180"))
        self.fallback_enabled = _env_flag("FALLBACK_ENABLED", True) if fallback_enabled is None else fallback_enabled
        self.num_predict = num_predict or _env_int("FRONTEND_NUM_PREDICT", DEFAULT_NUM_PREDICT, minimum=256)
        self.num_ctx = num_ctx or _env_int("FRONTEND_NUM_CTX", DEFAULT_NUM_CTX, minimum=1024)
        # Dec 1: 2 retries (3 attempts) - the page must pass tags, app name, contract and list checks,
        # and the 3b model sometimes needs a second correction.
        self.max_validation_retries = _env_int("FRONTEND_VALIDATION_RETRIES", 2, minimum=0)
        # Injectable for tests; defaults to a real HTTP call to Ollama
        self.llm_client = llm_client or self._call_ollama

    # ------------------------------------------------------------------ task processing
    def _process(self, task: Dict[str, Any], logs: List[str]) -> Dict[str, Any]:
        filename = self._target_filename(task)
        # Fail before spending model time if the payload asks for an unsafe path
        normalize_relative_path(filename)  # raises UnsafePathError -> task FAILED

        logs.append(f"[{self.name}] Analyzing UI/UX requirements for '{task.get('title', '')}'...")

        if not self.use_ollama:
            logs.append(f"[{self.name}] [TEMPLATE] FRONTEND_AGENT_USE_OLLAMA is false; returning labelled template page.")
            return self._template_result(task, filename, generation_mode="template")

        endpoints = contract_endpoints(task.get("context_artifacts"))
        prompt = self.build_prompt(task)
        total_attempts = 1 + self.max_validation_retries
        last_usable = None  # newest page that passed every hard check (only lists / actions were missing)
        logs.append(f"[{self.name}] Sending UI prompt to local Ollama model '{self.model_name}' at {self.ollama_host} "
                    f"(num_predict={self.num_predict}, num_ctx={self.num_ctx})...")
        for attempt in range(1, total_attempts + 1):
            try:
                raw = self.llm_client(prompt)
            except OllamaCallError as exc:
                if not self.fallback_enabled:
                    logs.append(f"[{self.name}] Ollama call failed and fallback is disabled: {exc}")
                    raise
                logs.append(f"[{self.name}] [FALLBACK] Ollama unavailable ({exc.error_type}): {exc}. "
                            "Returning labelled fallback page, not model output.")
                return self._template_result(task, filename, generation_mode="fallback",
                                             fallback_reason=exc.error_type)

            code = None
            try:
                code = extract_html_code(raw)
                element_count, components = validate_ui_code(code)
                app_title = check_app_title(code, task)
                # S5-03 (Nov 30 test, book club): the page called /cart, /checkout and /orders, which the
                # contract does not have. A call outside the contract is a rejection, not a warning: the
                # model is asked again, and if the page still calls them the task fails.
                if endpoints:
                    off = off_contract(find_fetch_calls(code), endpoints)
                    if off:
                        raise ModelOutputError(
                            "Sayfa sözleşmede olmayan uç noktaları çağırıyor: " + ", ".join(off)
                            + ". Yalnızca şunları kullanın: " + ", ".join(f"{m} {p}" for m, p in endpoints)
                            + ". " + _off_contract_hints(off, endpoints)
                            + "Sözleşmede karşılığı olmayan özellikleri (ör. sepet) sunucuya göndermeyin; "
                              "gerekiyorsa yalnızca JavaScript'te tutun.")
                # The page passed every hard check; what follows only asks for a better version. Keep it in
                # case a later correction comes back broken (Dec 3: the third library page was truncated
                # and the whole task failed although the first two pages were usable).
                last_usable = (code, element_count, components, app_title, attempt)
                # S5-03 (Dec 9): the page must pass the same check the Master runs after delivery
                # (page_scaffold.check_page). On Dec 8 both tests used the Master's page instead of ours:
                # the library page had no 'Ödünç al' on the book rows, the meeting room page had no sign-up /
                # log-in. Any problem it finds (sign-up / log-in with {username, password}, the Bearer token,
                # lists, actions - per-row ones included, no fetch at all) is a rejection and the model is
                # asked again. After the last correction the page is kept with these as warnings: the Master
                # then serves its own page, and a failed frontend task would block the tasks after it.
                problems = self.master_page_problems(task, code)
                if problems and attempt < total_attempts:
                    raise ModelOutputError(self._page_fix_message(task, problems))
            except ModelOutputError as exc:
                if attempt < total_attempts:
                    logs.append(f"[{self.name}] Sayfa doğrulama hatası (deneme {attempt}/{total_attempts}): {exc} "
                                "Düzeltilmiş sayfa yeniden isteniyor...")
                    prompt = self.build_retry_prompt(task, code or raw or "", str(exc))
                    continue
                if last_usable is None:
                    raise
                code, element_count, components, app_title, kept = last_usable
                logs.append(f"[{self.name}] [UYARI] Son düzeltme kullanılamadı ({exc}); deneme {kept}'deki "
                            "geçerli sayfa uyarılarla kullanılıyor.")
            break
        logs.append(f"[{self.name}] Model output validated: {len(code.splitlines())} lines, "
                    f"{element_count} UI elements ({', '.join(components) or 'no component tags'}), "
                    f"app name '{app_title}'.")

        # Warnings only (no fetch at all after the retry, unused endpoints, English labels); off-contract
        # calls never get here because they are rejected above.
        english = [] if self.spec_language(task) == "en" else find_english_labels(code)  # 11 Dec: English is asked for
        if english:
            logs.append(f"[{self.name}] [UYARI] İngilizce etiketler: {', '.join(english)}")
        contract = check_fetch_against_contract(code, endpoints) if endpoints else {
            "fetch_calls": sorted({f"{m} {p}" for m, p in find_fetch_calls(code)}),
            "contract_warnings": [], "unused_endpoints": []}
        # What the Master's check would still find (lists / actions are already in contract_warnings)
        master_problems = self.master_page_problems(task, code)
        for problem in master_problems:
            if not problem.startswith(("liste yüklenmiyor", "işlem kullanılmıyor", "sayfa hiçbir")):
                contract["contract_warnings"].append(f"Master kontrolü: {problem}")
        for warning in contract["contract_warnings"]:
            logs.append(f"[{self.name}] [UYARI] {warning}")
        if contract["unused_endpoints"]:
            logs.append(f"[{self.name}] Sayfanın çağırmadığı sözleşme uç noktaları: "
                        f"{', '.join(contract['unused_endpoints'])}")

        code = apply_base_css(code)
        logs.append(f"[{self.name}] Base stylesheet (#{BASE_CSS_ID}) added to <head>.")

        return {
            "files": [{"filename": filename, "content": code, "language": "html"}],
            "ui_files_generated": [filename],
            "ui_element_count": element_count,
            "components_detected": components,
            "app_title": app_title,
            "validation_retries": attempt - 1,
            "contract_checked": bool(endpoints),
            "fetch_calls": contract["fetch_calls"],
            "contract_warnings": contract["contract_warnings"],
            "unused_endpoints": contract["unused_endpoints"],
            "master_check_problems": master_problems,
            "english_labels": english,
            "model_used": self.model_name,
            "generation_mode": "ollama",
            "status": "FRONTEND_UI_GENERATED"
        }

    @classmethod
    def master_page_problems(cls, task: Dict[str, Any], code: str) -> List[str]:
        """
        S5-03 (Dec 9): the problems the Master's own page check would find in this page, so the agent can fix
        them before delivery instead of the Master silently replacing the page. A record app uses
        page_scaffold.check_page (sign-up / log-in, Bearer token, lists, actions); a game / tool uses
        tool_page_problems plus the lists and actions it must call, as the orchestrator does.
        """
        from src.master import page_scaffold  # imported here: page_scaffold imports this module too
        context = task.get("context_artifacts") or {}
        contract = context.get("shared_contract") if isinstance(context.get("shared_contract"), dict) else {}
        if cls.is_tool(task):
            endpoints = contract_endpoints(context)
            return (page_scaffold.tool_page_problems(code)
                    + [f"liste yüklenmiyor: {x}" for x in missing_list_loads(code, endpoints)]
                    + [f"işlem kullanılmıyor: {x}" for x in missing_actions(code, endpoints)])
        return page_scaffold.check_page(code, contract)

    @classmethod
    def _page_fix_message(cls, task: Dict[str, Any], problems: List[str]) -> str:
        """Turkish rejection reason for the retry prompt: what is missing and exactly how to fix it."""
        # 12 Dec: a written specification names its own sign-in addresses and fields (/api/auth/signup, email)
        from src.master.app_model import auth_paths
        contract = (task.get("context_artifacts") or {}).get("shared_contract") or {}
        register, login = auth_paths(contract) or ("/register", "/login")
        stated = contract.get("auth") or {}
        identity = str(stated.get("identity") or "username")
        secret = str(stated.get("password") or "password")
        sign_up = [str(x) for x in stated.get("fields") or []] or [identity, secret]
        auth = [p for p in problems if register in p or login in p or "Authorization" in p]
        lists = [p.split(": ", 1)[1] for p in problems if p.startswith("liste yüklenmiyor")]
        actions = [p.split(": ", 1)[1] for p in problems if p.startswith("işlem kullanılmıyor")]
        no_fetch = any(p.startswith("sayfa hiçbir") for p in problems)
        other = [p for p in problems if p not in auth
                 and not p.startswith(("liste yüklenmiyor", "işlem kullanılmıyor", "sayfa hiçbir"))]
        parts = []
        if no_fetch:  # Nov 27: the 3b model left "// JavaScript code will be added here"
            parts.append(
                "Sayfanın JavaScript'i hiçbir API uç noktasını fetch ile çağırmıyor (boş ya da yer tutucu yorum). "
                "Formları ve listeleri sözleşmedeki uç noktalara bağlayan, eksiksiz çalışan kodu yazın.")
        if auth:
            parts.append(
                "Sözleşmede kayıt ve giriş var ama sayfa bunları kullanmıyor (" + "; ".join(auth) + "). "
                f"Giriş Yap / Kayıt Ol formları gönderilince fetch('{register}', ...) ve fetch('{login}', ...) "
                "method 'POST', headers {'Content-Type': 'application/json'} ve body "
                f"JSON.stringify({{{', '.join(sign_up)}}}) ile çağrılmalı (alan adları tam olarak {identity} ve "
                f"{secret}). {login}'in döndürdüğü token localStorage'a yazılmalı ve diğer her fetch'te "
                "headers içinde Authorization: 'Bearer ' + token gönderilmeli.")
        if lists:
            parts.append(
                "Sayfa şu listeleri hiç yüklemiyor, bu yüzden uygulamanın asıl verisi ekranda görünmüyor: "
                + ", ".join(lists) + ". Her birini sayfa açılınca (giriş gerekiyorsa girişten hemen sonra) "
                "fetch ile yükleyip div.grid içinde div.card olarak gösterin.")
        if actions:
            row = [a for a in actions if "{" in a]
            parts.append(
                "Sayfa şu işlemleri hiç kullanmıyor, kullanıcı uygulamanın asıl işini yapamıyor: "
                + cls._describe_actions(task, actions) + ". Her biri için bir buton ya da form ekleyin ve "
                "tıklanınca bu uç noktayı fetch ile, gövdede sözleşmedeki alanlarla çağırın."
                + (" Yolunda {...} olan işlemler (" + ", ".join(row) + ") tek bir kayıt üzerinde çalışır: "
                   "o listedeki HER kartta bir buton olsun (ör. her kitabın kartında 'Ödünç al') ve "
                   "{...} yerine o kartın id'si yazılsın." if row else ""))
        if other:
            parts.append("Ayrıca: " + "; ".join(other) + ". Formları ve listeleri sözleşmedeki uç noktalara "
                         "bağlayan, eksiksiz çalışan JavaScript yazın.")
        return " ".join(parts)

    @staticmethod
    def is_tool(task: Dict[str, Any]) -> bool:
        """S5 (4 Dec): the Master marks games / calculators / converters as kind "tool" in the shared contract."""
        contract = (task.get("context_artifacts") or {}).get("shared_contract") or {}
        return isinstance(contract, dict) and str(contract.get("kind") or "").lower() == "tool"

    @staticmethod
    def spec_language(task: Dict[str, Any]) -> Optional[str]:
        """11 Dec: 'en' / 'tr' when the Master read the contract from a written specification, else None."""
        contract = (task.get("context_artifacts") or {}).get("shared_contract") or {}
        if not isinstance(contract, dict):
            return None
        if contract.get("spec"):
            return "en" if contract.get("lang") == "en" else "tr"
        # an app asked for in English is built in English (games / tools keep the Turkish tool prompt)
        return "en" if contract.get("lang") == "en" and contract.get("kind") != "tool" else None

    @staticmethod
    def is_spec_task(task: Dict[str, Any]) -> bool:
        contract = (task.get("context_artifacts") or {}).get("shared_contract") or {}
        return isinstance(contract, dict) and bool(contract.get("spec"))

    def build_spec_prompt(self, task: Dict[str, Any], lang: str) -> str:
        """
        11 Dec: the instructor's sample brief describes its own screens ("Add Book" and "Search Books" pages, a
        navigation bar with the current page highlighted), labels and messages ("Book saved.", "No books found.")
        in English, without login. The usual rules (Turkish, a card per record, sign-up first) would contradict
        it, so the page follows the SPECIFICATION the Master puts into the task description.
        """
        context = task.get("context_artifacts") or {}
        context_text = json.dumps(context, ensure_ascii=False, indent=2)[:3000] if context else "(none)"
        language = "English" if lang == "en" else "Turkish"
        return (
            "You are a senior frontend engineer. Build ONE complete web page that implements the SPECIFICATION "
            "in the task description exactly"
            + ("" if self.is_spec_task(task) else
               " (here the SPECIFICATION is the user's requirement in the context: build what it asks for, "
               "with a page per main task, e.g. add and list)")
            + ".\n"
            "Rules:\n"
            "- Reply with exactly one ```html code block and nothing else.\n"
            f"- Full HTML document: <!DOCTYPE html>, <html lang=\"{lang}\">, <head> with <meta charset=\"utf-8\">, "
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"> and <title> (the application "
            "name the specification gives), then <body>, ending with </body></html>. Close every tag you open.\n"
            f"- LANGUAGE: every visible text is {language}. Copy the specification's own headings, field labels, "
            "button texts and messages word for word (e.g. its success, error, count and empty-result messages).\n"
            "- PAGES: every page the specification lists is one <section class=\"section\"> of this file. A <nav> "
            "in <header class=\"app-header\"> has one link per page; clicking a link shows that section and hides the "
            "others with .hidden; the link of the visible page gets class \"active\"; the first page is visible "
            "when the app opens. Build ONLY the pages and features the specification lists (no login unless it "
            "has one).\n"
            "- STYLE: the page already gets a ready stylesheet. Do NOT write a <style> block, style=\"...\" "
            f"attributes, CDN links or CSS frameworks. Use ONLY these classes: {CSS_CLASS_GUIDE}.\n"
            "- JS: one <script> at the end of <body>. Use fetch ONLY on the API CONTRACT paths below, relative "
            "(e.g. fetch('/api/books')), with JSON bodies; read list answers in the shape the specification shows "
            "(e.g. data.books, data.count); show the error text the server returns in its error body. Put user "
            "data on the page ONLY with textContent (never innerHTML), so typed HTML stays text. Forms submit "
            "with the button and with Enter. Write the complete working code, never a placeholder comment.\n"
            "- Keep it compact (about 200 lines), no comments.\n\n"
            f"{self._contract_rules(task)}"
            f"Task title: {task.get('title', '')}\n"
            f"Task description: {task.get('description', '')}\n"
            f"Context from upstream agents:\n{context_text}\n"
        )

    def build_prompt(self, task: Dict[str, Any]) -> str:
        context = task.get("context_artifacts") or {}
        spec_lang = self.spec_language(task)
        if spec_lang:
            return self.build_spec_prompt(task, spec_lang)
        context_text = json.dumps(context, ensure_ascii=False, indent=2)[:4000] if context else "(none)"
        requirement = str(context.get("requirement") or "").strip()[:1500]
        tool = self.is_tool(task)
        return (
            "You are a senior frontend engineer. Build ONE complete web page for the application below.\n"
            "Rules:\n"
            "- Reply with exactly one ```html code block and nothing else.\n"
            "- Full HTML document: <!DOCTYPE html>, <html lang=\"tr\">, <head> with <meta charset=\"utf-8\">, "
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"> and <title>, then <body>, "
            "ending with </body></html>. Close every tag you open.\n"
            "- APP NAME: the application's own name, made from the words the requirement uses for the app "
            "(2-4 words, Turkish, title case): take the words that come right before 'uygulaması', 'sistemi' "
            "or 'sitesi' in the requirement. Do not replace them with a different, more general or related "
            "word, and do not take a name from these instructions. Use it in <title> and in the <h1> of the "
            "header. Never use \"Frontend Interface\", \"Frontend UI\", \"Web App\" or the task title.\n"
            "- LANGUAGE: every visible text (headings, labels, buttons, placeholders, messages) is Turkish, "
            "e.g. Giriş Yap, Kayıt Ol, Ekle, Kaydet, Sil, Çıkış.\n"
            "- STYLE: the page already gets a ready stylesheet. Do NOT write a <style> block, style=\"...\" "
            "attributes, CDN links or CSS frameworks. Use ONLY these classes:\n"
            f"  {CSS_CLASS_GUIDE}" + (f", {TOOL_CLASS_GUIDE}" if tool else "") + ".\n"
            + (self._tool_rules() if tool else
            "- LAYOUT: <header class=\"app-header\"> with <h1> and <nav>; <main class=\"container\"> with one "
            "<section class=\"section\"> (and a Turkish <h2>) per resource of the API contract - build sections "
            "ONLY for what the contract has, never for features it does not have:\n"
            "  * if the contract has /register or /login: one section with div.tabs (two button.tab: Giriş Yap / "
            "Kayıt Ol) switching between two form.form; hide the inactive form with .hidden;\n"
            "  * every GET that returns a list: a div.grid filled with div.card elements built from the API "
            "data (main field in h3, other fields in p.muted, an action button.btn-primary if the contract has "
            "a matching POST/PUT/DELETE);\n"
            "  * every POST that creates something: a form.form with the contract's request fields;\n"
            "  * a basket ('Sepet', ul.list + div.total) only if the contract has an orders endpoint; keep the "
            "basket in a JavaScript array and send it with that orders endpoint - there is no /cart or "
            "/checkout unless the contract lists it;\n"
            "  * show the result of every action in a div.alert-success or div.alert-error.\n"
            "- JS: one <script> at the end of <body>. Load and send data only with fetch on relative paths "
            "(fetch('/items')), never hard-coded sample data. After login keep the token in localStorage and "
            "send it as the header Authorization: 'Bearer ' + token. Write the complete working code (tab "
            "switching, form submit handlers, rendering cards) - never a placeholder comment "
            "like '// JavaScript code will be added here'.\n")
            + "- Keep it compact (about 200 lines), no comments.\n\n"
            f"{self._contract_rules(task)}"
            + (f"Requirement: {requirement}\n" if requirement else "")
            + f"Task title: {task.get('title', '')}\n"
            f"Task description: {task.get('description', '')}\n"
            f"Context from upstream agents:\n{context_text}\n"
        )

    @staticmethod
    def _tool_rules() -> str:
        """LAYOUT and JS rules for a game / calculator / converter: the page IS the tool, not a record form."""
        return (
            "- THIS APP IS A TOOL (a game, calculator, converter, timer...): the page itself does the job in the "
            "browser. Do NOT build a form for typing results and do NOT build a page of records.\n"
            "- LAYOUT: <header class=\"app-header\"> with <h1>; <main class=\"container\"> with (1) a "
            "<section class=\"section\"> that IS the tool: the game board (div.board of cell buttons), the "
            "calculator (div.display + div.keys of buttons), the converter inputs (form.form), with a visible "
            "result (div.display or div.alert) and a 'Yeni oyun' / 'Temizle' button; (2) if the contract has "
            "a GET list: a <section class=\"section\"> with a Turkish <h2> ('Skorlar', 'Geçmiş') and a ul.list "
            "filled from that GET; (3) if the contract has /register or /login: a section with div.tabs (Giriş "
            "Yap / Kayıt Ol) and two form.form, hiding the inactive one with .hidden.\n"
            "- JS: one <script> at the end of <body> with ALL the logic, complete and working: e.g. tic-tac-toe "
            "(XOX) has 9 cell buttons, X and O take turns, it finds the winner of every row, column and "
            "diagonal and a draw, and blocks moves after the end; a calculator handles digits, + - * /, '=' and "
            "'C' without eval of user text; a guessing game keeps a random secret and counts the tries. When a "
            "game ends or a calculation is done, send it right away with fetch POST to the contract's create "
            "endpoint (relative path, JSON with the contract's request fields, numbers as numbers) and reload "
            "the list. Show errors in a div.alert-error. Never a placeholder comment like '// logic here'.\n"
        )

    @staticmethod
    def _contract_rules(task: Dict[str, Any]) -> str:
        endpoints = contract_endpoints(task.get("context_artifacts"))
        if not endpoints:
            return ""
        listed = "\n".join(f"  - {m} {p}" for m, p in endpoints)
        return (
            "API CONTRACT - fetch may call ONLY these endpoints, with exactly this method and path "
            "(replace {param} with the real id):\n"
            f"{listed}\n"
            "Do not invent other paths (/cart, /checkout, /api/v1/...) or methods. A page that calls any "
            "other endpoint is rejected.\n"
            + (("MUST CALL - the page uses each of these lists where the specification shows it (e.g. a recent "
                "list under the add form, the results of a search): " if FrontendAgent.is_spec_task(task) else
                "MUST LOAD - fetch each of these lists when the page opens (or right after login) and show "
                "them as cards; this is the app's main data: ")
               + ", ".join(f"GET {p}" for p in list_endpoints(endpoints)) + "\n"
               if list_endpoints(endpoints) else "")
            + (("MUST USE - call each of these with fetch automatically when a game / calculation finishes "
                "(no separate form): " if FrontendAgent.is_tool(task) else
                "MUST USE - give the user a button or form for each of these actions and call it with fetch "
                "(e.g. an action button on each card); this is what the app is for: ")
               + FrontendAgent._describe_actions(task, [f"{m} {p}" for m, p in action_endpoints(endpoints)])
               + "\n" if action_endpoints(endpoints) else "")
            + ("ROW ACTIONS - an action whose path has {...} works on ONE record: put its button on EVERY card of "
               "that list (e.g. 'Ödünç al' on each book card) and call it with that card's id: "
               + ", ".join(f"{m} {p}" for m, p in action_endpoints(endpoints) if "{" in p) + "\n"
               if any("{" in p for _, p in action_endpoints(endpoints)) else "")
            + ("MUST SIGN UP / LOG IN - the contract has POST /register and POST /login: the page must call both "
               "with JSON.stringify({username, password}) (exactly these keys), keep the token /login returns in "
               "localStorage and send Authorization: 'Bearer ' + token on every other request.\n"
               if FrontendAgent._has_auth(endpoints) and not FrontendAgent.is_spec_task(task) else "")
            + "A page that misses any MUST line is rejected.\n\n"
        )

    @staticmethod
    def _has_auth(endpoints: List[Tuple[str, str]]) -> bool:
        """Same rule as page_scaffold.has_auth: both POST /register and POST /login are in the contract."""
        posts = {p.rstrip("/") for m, p in endpoints if m == "POST"}
        return {"/register", "/login"} <= posts

    @staticmethod
    def _describe_actions(task: Dict[str, Any], actions: List[str]) -> str:
        """'POST /loans (alanlar: book_id), DELETE /loans/{loan_id}' - request fields from the contract."""
        fields = contract_request_fields(task.get("context_artifacts"))
        parts = []
        for label in actions:
            method, _, path = label.partition(" ")
            names = fields.get((method, path)) or []
            parts.append(f"{label} (alanlar: {', '.join(names)})" if names else label)
        return ", ".join(parts)

    def build_retry_prompt(self, task: Dict[str, Any], previous_output: str, error: str) -> str:
        """Follow-up prompt asking the model to fix a rejected page (unclosed tags, generic title...)."""
        snippet = (previous_output or "").strip()[:6000]
        return (
            f"{self.build_prompt(task)}\n"
            "IMPORTANT - your previous page was REJECTED:\n"
            f"- Reason: {error}\n"
            "- Rewrite the complete page inside exactly one ```html block, fixing this. "
            "Every <div>, <section>, <form>, <ul>, <button> and <span> you open must be closed in the right order.\n"
            f"Previous rejected page:\n```html\n{snippet}\n```\n"
        )

    def _target_filename(self, task: Dict[str, Any]) -> str:
        context = task.get("context_artifacts") or {}
        requested = task.get("output_filename") or context.get("output_filename")
        if requested:
            return str(requested)
        return f"ui_{_safe_slug(task.get('task_id', 'generated'))}.html"

    def _template_result(self, task: Dict[str, Any], filename: str, generation_mode: str,
                         fallback_reason: Optional[str] = None) -> Dict[str, Any]:
        title = html.escape(str(task.get("title") or "Generated UI"))
        content = (
            "<!DOCTYPE html>\n<html lang=\"tr\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{title}</title>\n"
            "</head>\n<body>\n"
            f"<header class=\"app-header\"><h1>{title}</h1></header>\n"
            "<main class=\"container\">\n<div class=\"alert\">Yer tutucu sayfa: bu dosya model tarafından "
            "YAZILMADI.</div>\n</main>\n"
            "</body>\n</html>\n"
        )
        content = apply_base_css(content)
        result = {
            "files": [{"filename": filename, "content": content, "language": "html"}],
            "ui_files_generated": [filename],
            "ui_element_count": 3,
            "components_detected": ["header", "main"],
            "model_used": None,
            "generation_mode": generation_mode,
            "status": "FRONTEND_UI_TEMPLATE" if generation_mode == "template" else "FRONTEND_UI_FALLBACK"
        }
        if fallback_reason:
            result["fallback_reason"] = fallback_reason
        return result

    # ------------------------------------------------------------------ Ollama client
    def _call_ollama(self, prompt: str) -> str:
        """POSTs the prompt to Ollama /api/generate and returns the 'response' text."""
        body = json.dumps({
            "model": self.model_name,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.2, "seed": 42, "num_predict": self.num_predict, "num_ctx": self.num_ctx}
        }).encode("utf-8")
        req = urllib.request.Request(f"{self.ollama_host}/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise OllamaCallError(f"Model '{self.model_name}' Ollama üzerinde bulunamadı (HTTP 404).",
                                      error_type="NOT_FOUND", status_code=404)
            raise OllamaCallError(f"Ollama HTTP {e.code} hatası döndürdü.", error_type="HTTP_ERROR", status_code=e.code)
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)) or "timed out" in str(e.reason).lower():
                raise OllamaCallError(f"Ollama isteği zaman aşımına uğradı ({self.timeout}s).", error_type="TIMEOUT")
            raise OllamaCallError(f"Ollama sunucusuna bağlanılamadı ({self.ollama_host}).", error_type="CONNECTION_REFUSED")
        except (socket.timeout, TimeoutError):
            raise OllamaCallError(f"Ollama isteği zaman aşımına uğradı ({self.timeout}s).", error_type="TIMEOUT")

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise OllamaCallError("Ollama yanıtı JSON değil.", error_type="INVALID_RESPONSE")
        if not isinstance(data, dict) or not isinstance(data.get("response"), str):
            raise OllamaCallError("Ollama yanıtında 'response' alanı yok.", error_type="INVALID_RESPONSE")
        return data["response"]

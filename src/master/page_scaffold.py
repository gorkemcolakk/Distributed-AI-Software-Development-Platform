"""
S5 (Eren Görkem Çolak, 3 Dec): a working page built by the Master from the shared contract.

The 2 Dec library app had a backend that worked end to end, but the generated page did not: sign-up sent
{registerUsername, registerPassword} (422), the book list was requested without the token (401 on every
page load), and the "borrow" action was never called. The backend got a Master skeleton on 30 Nov; this is
the same safety net for the page.

- check_page(html, contract): the problems that stop a user from using the app through the page.
- page_skeleton(contract, title): a self-contained page (Turkish, no external files) that signs up / logs
  in, keeps the token, sends it as Authorization: Bearer on every request, shows every list endpoint,
  has a form for every create endpoint and a button per row for every action endpoint (/books/{id}/borrow).

The orchestrator keeps the Frontend agent's page when check_page finds nothing; otherwise it also writes
this page as index.html (served at GET /), and the agent's page stays in the run folder.
4 Dec: the page is driven by the app model (app_model: Turkish labels, who sees which rows, a button per row
action) and, for a game / tool (contract kind "tool"), carries a working tool from tool_pages whose finished
results are saved through the contract's create endpoint (saveResult). tool_page_problems() is the check
for a tool page. Deterministic, no model call.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

AUTH_PATHS = ("/register", "/login")
INDEX_PAGE = "index.html"


def _endpoints(contract: Optional[Dict[str, Any]]) -> List[Tuple[str, str]]:
    out = []
    for ep in (contract or {}).get("endpoints") or []:
        if isinstance(ep, dict) and str(ep.get("path") or "").startswith("/"):
            out.append((str(ep.get("method") or "GET").upper(), str(ep["path"]).strip()))
    return out


def has_auth(contract: Optional[Dict[str, Any]]) -> bool:
    from src.master.app_model import auth_paths
    return auth_paths(contract) is not None


def _json_keys_near(html: str, path: str) -> List[set]:
    """Keys of the JSON.stringify({...}) object literal that follows each mention of `path` (within 600 chars)."""
    found = []
    for m in re.finditer(r"""['"`]""" + re.escape(path) + r"""['"`]""", html):
        window = html[m.end():m.end() + 600]
        body = re.search(r"JSON\.stringify\s*\(\s*\{([^{}]*)\}", window)
        if body:
            keys = set()
            for part in body.group(1).split(","):
                part = part.strip()
                key = re.match(r"""['"]?([A-Za-z_$][\w$]*)['"]?\s*(?::|$)""", part)
                if key:
                    keys.add(key.group(1))
            found.append(keys)
    return found


def check_page(html: Optional[str], contract: Optional[Dict[str, Any]]) -> List[str]:
    """Problems that stop a user from using the app through this page (empty list = usable)."""
    if not html or "<" not in html:
        return ["sayfa yok"]
    from src.agents.frontend_agent import find_fetch_calls, missing_actions, missing_list_loads
    from src.master.spec_page import MARKER
    if MARKER in html and (contract or {}).get("spec"):
        return []  # 11 Dec: the Master's own specification page, built from this contract (paths come from data)
    endpoints = _endpoints(contract)
    problems: List[str] = []
    from src.master.app_model import auth_paths
    signing = auth_paths(contract)
    if signing:
        from src.master.contract_completion import own_spelling
        stated = own_spelling(contract)
        identity, secret = str(stated.get("identity") or "username"), str(stated.get("password") or "password")
        for path in signing:
            if path not in html:
                problems.append(f"sayfa {path} çağırmıyor (kullanıcı {'kayıt olamaz' if path == signing[0] else 'giriş yapamaz'})")
                continue
            for keys in _json_keys_near(html, path):
                if not {identity, secret} <= keys:
                    problems.append(f"{path} isteği {identity}/{secret} yerine {sorted(keys) or 'boş gövde'} gönderiyor (422)")
        if not re.search(r"Authorization", html) or "Bearer" not in html:
            problems.append("sayfa token'ı Authorization: Bearer başlığıyla göndermiyor (korumalı uçlar 401 döner)")
    domain = [(m, p) for m, p in endpoints if p.rstrip("/") not in (signing or AUTH_PATHS)]
    if domain and not find_fetch_calls(html):
        problems.append("sayfa hiçbir uç noktayı çağırmıyor")
    else:
        problems += [f"liste yüklenmiyor: {x}" for x in missing_list_loads(html, domain)]
        problems += [f"işlem kullanılmıyor: {x}" for x in missing_actions(html, domain)]
    if (contract or {}).get("spec"):
        problems += spec_page_problems(html, contract)
    return problems


# a record's text written as HTML: '.innerHTML = `<li>${bug.name}</li>`' or '.innerHTML += "<b>" + x'
_RAW_HTML = re.compile(r"\.innerHTML\s*\+?=\s*(?:`[^`]*\$\{|[^;\n]*['\"`]\s*\+\s*[A-Za-z_$])")


def spec_page_problems(html: str, contract: Optional[Dict[str, Any]]) -> List[str]:
    """
    17 Dec (bug reporting run): Kübra's page searched with ?name= where the document's API takes ?search=
    (every bug came back) and wrote names with innerHTML (the document's AC-16: <script> must show as text).
    Only for a written specification, whose query names and display rule are stated.
    """
    problems: List[str] = []
    for ep in (contract or {}).get("endpoints") or []:
        if str(ep.get("method") or "").upper() != "GET" or not ep.get("request"):
            continue
        path, allowed = str(ep.get("path") or ""), {str(x) for x in ep["request"]}
        for m in re.finditer(re.escape(path) + r"""\?([^'"`\s)]*)""", html):
            sent = set(re.findall(r"(?:^|&)([A-Za-z_][\w]*)=", m.group(1)))
            wrong = sorted(sent - allowed)
            if wrong:
                problems.append(f"{path} sorgusu {', '.join('?' + w + '=' for w in wrong)} gönderiyor, belge "
                                f"{', '.join('?' + a + '=' for a in sorted(allowed))} istiyor")
                break
    if _RAW_HTML.search(html):
        problems.append("kayıt metni innerHTML ile basılıyor (belge düz metin istiyor: <script> çalışabilir); "
                        "textContent ya da createTextNode kullan")
    return problems


def tool_page_problems(html: Optional[str]) -> List[str]:
    """4 Dec: for a game / tool only a page that cannot be played at all is replaced: no page, no script, or
    nothing to press or type into (buttons may also be made by the script). Saving gaps are check_page notes."""
    if not html or "<" not in html:
        return ["sayfa yok"]
    problems = []
    if not re.search(r"<script\b", html, re.IGNORECASE):
        problems.append("sayfada JavaScript yok (oyun / araç çalışmaz)")
    if not re.search(r"<(button|input|select|textarea|canvas)\b|createElement\(\s*['\"](button|input|canvas)",
                     html, re.IGNORECASE):
        problems.append("sayfada basılacak buton ya da yazılacak alan yok")
    return problems


UI_BRIEF_HEADER = "APP SCREENS (from the Master: use these Turkish labels and exactly these calls):"
ROW_ROLES = ("link", "close", "close_via", "state", "delete", "update", "unlink", "nested", "get")


def own_language(contract: Optional[Dict[str, Any]]) -> bool:
    """11 Dec: the page follows the requirement's own words and language, not the Master's Turkish screens:
    a written specification, or a records app asked for in English."""
    c = contract or {}
    return bool(c.get("spec")) or (c.get("lang") == "en" and c.get("kind") != "tool")


def ui_brief(contract: Optional[Dict[str, Any]]) -> str:
    """
    4 Dec: a short plan of the page for the Frontend agent: one line per screen with who sees the rows, the
    Turkish labels, the add form and the button on each row (POST /books/{id}/borrow is "Ödünç al" on a book).
    The agent's context is cut at 4000 characters, so the contract alone did not always reach it.
    """
    from src.master.app_model import action_label, build_app_model, singular
    if not contract or own_language(contract):
        return ""  # 11 Dec: its Turkish labels would contradict the requirement's own words
    model = build_app_model(contract)
    lines = [UI_BRIEF_HEADER]
    if contract.get("kind") == "tool":
        lines.append("- The app is a TOOL: the page itself is the game / calculator / converter, all its logic "
                     "in JavaScript, with buttons and a visible result.")
    if model.auth:
        lines.append('- Giriş / Kayıt: POST /register and POST /login with JSON {"username", "password"}; keep the '
                     'returned "token" and send Authorization: "Bearer " + token on every other request.')
    order = sorted(model.tables, key=lambda t: model.tables[t]["is_link"])
    for table in order:
        info = model.tables[table]
        eps = [ep for ep in model.endpoints if table in (ep.get("table"), ep.get("target"), ep.get("link"))]
        lists = [ep for ep in eps if ep["role"] in ("list", "search", "mine") and ep.get("table") == table]
        creates = [ep for ep in eps if ep["role"] == "create" and ep.get("table") == table]
        rows = [ep for ep in eps if ep["role"] in ROW_ROLES and (ep.get("table") == table or ep.get("target") == table)
                and ep["role"] != "get"]
        if not (lists or creates or rows):
            continue
        shown = [f for f in info["fields"] if f not in ("user_id",)][:6]
        who = "every user sees all rows" if info["visibility"] == "shared" else "only the logged-in user's rows"
        if not model.auth:
            who = "all rows"
        parts = [f"- {info['label']} ({who})"]
        for ep in lists:
            fields = ", ".join(f"{f} ({info['labels'].get(f, f)})" for f in shown)
            query = " (?q= search box)" if ep["role"] == "search" else ""
            parts.append(f"GET {ep['path']}{query} -> cards with {fields}")
        tool = contract.get("kind") == "tool"
        for ep in creates:
            req = ep.get("request") or []
            if tool:
                parts.append(f"save each finished result automatically -> POST {ep['path']} {{{', '.join(req)}}}")
            else:
                parts.append(f'form "{action_label(None, "create")}" -> POST {ep["path"]} {{{", ".join(req)}}}')
        for ep in rows:
            if ep["role"] == "nested":
                label = model.tables.get(ep.get("link") or "", {}).get("label") or action_label(None, "nested")
            else:
                label = action_label(ep.get("verb") or (singular(ep.get("link") or "") if ep["role"] == "link"
                                                        else None), ep["role"])
            body = [f for f in ep.get("request") or [] if f not in ep.get("params", [])]
            fields = f" {{{', '.join(body)}}}" if body and ep["method"] in ("POST", "PUT", "PATCH") else ""
            parts.append(f'button "{label}" on each card -> {ep["method"]} {ep["path"]}{fields} (id = the card\'s id)')
        lines.append("; ".join(parts))
    return "\n".join(lines)


def _field_types(contract: Dict[str, Any]) -> Dict[str, str]:
    types: Dict[str, str] = {}
    for entity in contract.get("entities") or []:
        for field in entity.get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                types.setdefault(str(field["name"]), str(field.get("type") or "text").lower())
    return types


def _page_model(contract: Dict[str, Any]) -> Dict[str, Any]:
    """
    4 Dec: what the page needs from the application model: Turkish names of tables, fields and buttons, the
    main field of a row, its state field, and for every endpoint the table whose rows it lists or acts on
    (POST /books/{id}/borrow is a button on each book, POST /loans/{id}/return a button on each loan).
    """
    from src.master.app_model import (INACTIVE_STATES, MAIN_FIELD_NAMES, build_app_model, close_label, endpoint_label,
                                      field_label, singular, state_label)
    try:
        model = build_app_model(contract)
    except Exception:  # the page must still be written
        return {"tables": {}, "eps": {}, "fields": {}}
    tables, fields = {}, {}
    for table, info in model.tables.items():
        # a loan's heading is its book's name, not its due date (main is only a real name on link tables)
        main = info["main"] if not info["links"] or info["main"] in MAIN_FIELD_NAMES else None
        labels = dict(info["labels"])
        for fk, target in info["links"].items():  # the backend adds the linked name as "book" next to book_id
            labels.setdefault(singular(target), field_label(fk))
        tables[table] = {"label": info["label"], "labels": labels, "main": main, "one": singular(table),
                         "state": info["state_field"], "visibility": info["visibility"], "links": info["links"],
                         "membership": bool(info.get("membership"))}
        for name, label in labels.items():
            fields.setdefault(name, label)
    fields.update({"q": "Ara", "query": "Ara", "search": "Ara", "username": "Kullanıcı adı", "password": "Parola",
                   "ekleyen": "Ekleyen"})
    eps = {}
    for ep in model.endpoints:
        role = ep.get("role")
        if role in ("auth", "skip"):
            continue
        home = ep.get("target") if role in ("link", "close_via", "nested", "unlink") else ep.get("table")
        done = None  # the state this action writes: no "İade et" on a loan that is already returned
        if role == "close":
            done = close_label(ep.get("verb") or "")
        elif role == "state":
            done = state_label(ep.get("verb") or "")
        # a book that is out on loan gets no "Ödünç al" button (the backend shows it as "ödünçte", not "müsait")
        exclusive = role == "link" and bool(model.tables.get(ep.get("link") or "", {}).get("exclusive"))
        eps[f"{ep['method']} {ep['path']}"] = {"role": role, "table": ep.get("table"), "home": home,
                                               "link": ep.get("link"), "label": endpoint_label(model, ep),
                                               "done": done, "exclusive": exclusive, "fk": ep.get("fk")}
    totals = [dict(t, label=("Toplam: " if t["op"] == "sum" else "Ortalama: ")) for t in contract.get("totals") or []]
    return {"tables": tables, "eps": eps, "fields": fields, "totals": totals, "kind": contract.get("kind") or "data",
            "inactive": list(INACTIVE_STATES)}


def page_skeleton(contract: Optional[Dict[str, Any]], title: str, requirement: str = "") -> str:
    """Self-contained working page for the contract (all behaviour comes from the embedded contract).
    For a game / tool (contract kind "tool") it also carries a working tool from tool_pages when the
    requirement names a known one (XOX, calculator...); its results are saved to the contract's table."""
    from src.master import tool_pages
    contract = contract or {}
    if contract.get("spec") or (own_language(contract) and not has_auth(contract)):
        # 11 Dec: a written specification (or an English app without sign-in) gets its own screens and language
        from src.master.app_model import short_title
        from src.master.spec_page import spec_page
        return spec_page(contract, short_title(title) or title)
    tool = tool_pages.choose_tool(f"{title} {requirement}") if contract.get("kind") == "tool" else None
    data = {
        "endpoints": [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)],
        "entities": [{"name": e.get("name"), "table": e.get("table")} for e in contract.get("entities") or []
                     if isinstance(e, dict)],
        "types": _field_types(contract),
        "auth": has_auth(contract),
        "model": _page_model(contract),
        "tool": {"name": tool, "title": tool_pages.tool_title(tool, f"{title} {requirement}")} if tool else None,
    }
    from src.master.app_model import short_title
    safe_title = html_lib.escape(short_title(title) or "Uygulama")
    # "</" inside the JSON would end the <script> block early
    contract_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    tool_code = tool_pages.tool_js(tool, f"{title} {requirement}").replace("</", "<\\/") if tool else ""
    return (_PAGE.replace("__TITLE__", safe_title).replace("__TOOL_JS__", tool_code)
            .replace("__CONTRACT__", contract_json))


_PAGE = r"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { --bg:#f5f6f8; --card:#fff; --text:#1f2933; --muted:#6b7280; --line:#e5e7eb; --accent:#2563eb; --bad:#b91c1c; --ok:#047857; }
  * { box-sizing: border-box; }
  [hidden] { display:none !important; }
  #app { display:grid; gap:16px; }
  body { margin:0; font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--text); }
  header { background:var(--card); border-bottom:1px solid var(--line); padding:14px 20px; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; }
  h1 { font-size:1.3rem; margin:0; }
  main { max-width:960px; margin:0 auto; padding:20px 16px 60px; display:grid; gap:16px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; }
  h2 { font-size:1.05rem; margin:0 0 12px; }
  form { display:flex; flex-wrap:wrap; gap:8px; align-items:flex-end; margin:0 0 8px; }
  label { display:flex; flex-direction:column; font-size:.8rem; color:var(--muted); gap:3px; }
  input { padding:7px 9px; border:1px solid var(--line); border-radius:6px; font-size:.95rem; min-width:140px; }
  button { padding:8px 14px; border:0; border-radius:6px; background:var(--accent); color:#fff; font-size:.9rem; cursor:pointer; }
  button.secondary { background:#e5e7eb; color:var(--text); }
  ul.rows { list-style:none; margin:0; padding:0; display:grid; gap:8px; }
  ul.rows li { border:1px solid var(--line); border-radius:8px; padding:10px 12px; }
  .meta { color:var(--muted); font-size:.85rem; }
  .row-actions { display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }
  #msg { min-height:1.4em; margin:0; }
  #msg.bad { color:var(--bad); } #msg.ok { color:var(--ok); }
  .row-top { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .badge { background:#eef2ff; color:#3730a3; border-radius:999px; padding:2px 9px; font-size:.75rem; }
  button.danger { background:#fee2e2; color:var(--bad); }
  .nested { margin-top:8px; padding-left:10px; border-left:3px solid var(--line); }
  form.search input { min-width:200px; }
  pre { white-space:pre-wrap; background:var(--bg); padding:8px; border-radius:6px; font-size:.8rem; }
  .display { font-size:1.6rem; font-weight:700; padding:10px 14px; background:var(--bg); border:1px solid var(--line); border-radius:8px; min-height:3rem; margin:8px 0; overflow-wrap:anywhere; }
  .board { display:grid; grid-template-columns:repeat(3, 76px); gap:8px; margin:10px 0; }
  .board.four { grid-template-columns:repeat(4, 64px); }
  .board button.cell { height:76px; font-size:2rem; background:var(--card); color:var(--text); border:1px solid var(--line); }
  .board.four button.cell { height:64px; font-size:1.6rem; }
  .keys { display:grid; grid-template-columns:repeat(4, 1fr); gap:8px; max-width:320px; }
  .keys button { font-size:1.2rem; padding:12px 0; }
  .keys.pad { grid-template-columns:repeat(3, 56px); margin-top:8px; }
  canvas.game-canvas { display:block; max-width:100%; border:1px solid var(--line); border-radius:8px; margin:8px 0; touch-action:none; }
  select { padding:7px 9px; border:1px solid var(--line); border-radius:6px; font-size:.95rem; }
  input[type=checkbox] { min-width:0; }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <div id="who"></div>
</header>
<main>
  <p id="msg" role="status"></p>
  <section class="card" id="auth" hidden>
    <h2>Giriş yap ya da kayıt ol</h2>
    <form id="auth-form">
      <label>Kullanıcı adı <input name="username" required autocomplete="username"></label>
      <label>Parola <input name="password" type="password" required autocomplete="current-password"></label>
      <button type="submit">Giriş yap</button>
      <button type="button" class="secondary" id="register-btn">Kayıt ol</button>
    </form>
  </section>
  <div id="app" hidden></div>
</main>
<script>
const CONTRACT = __CONTRACT__;
let token = "";
try { token = localStorage.getItem("token") || ""; } catch (e) {}

const AUTH = ["/register", "/login"];
const HIDDEN = ["password", "password_hash", "token"];
const el = (tag, props = {}, kids = []) => {
  const n = Object.assign(document.createElement(tag), props);
  for (const k of [].concat(kids)) n.append(k);
  return n;
};
const human = (s) => String(s).replace(/_/g, " ");
const say = (text, ok) => { const m = document.getElementById("msg"); m.textContent = text || ""; m.className = ok ? "ok" : "bad"; };

async function api(method, path, body) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers["Authorization"] = "Bearer " + token;
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  let data = null;
  try { data = await res.json(); } catch (e) {}
  if (res.status === 401 && CONTRACT.auth) { setToken(""); }
  if (!res.ok) {
    const detail = data && data.detail !== undefined ? data.detail : data;
    throw new Error((typeof detail === "string" ? detail : JSON.stringify(detail)) || ("HTTP " + res.status));
  }
  return data;
}

function setToken(value) {
  token = value || "";
  try { value ? localStorage.setItem("token", value) : localStorage.removeItem("token"); } catch (e) {}
  render();
}

const isAuth = (ep) => AUTH.includes(String(ep.path).replace(/\/+$/, ""));
const params = (path) => (String(path).match(/\{[^}]+\}|:\w+/g) || []);
const prefix = (path) => String(path).split(/\/\{|\/:/)[0];
const bodyFields = (ep) => (ep.request || []).map(f => typeof f === "string" ? f : f && f.name)
  .filter(f => f && f !== "user_id" && !params(ep.path).some(p => p.replace(/[{}:]/g, "") === f));
// 4 Dec: Turkish names and row buttons come from the Master's application model (CONTRACT.model)
const MODEL = CONTRACT.model || { tables: {}, eps: {}, fields: {} };
const info = (ep) => MODEL.eps[String(ep.method).toUpperCase() + " " + String(ep.path).trim()] || {};
const tableInfo = (t) => MODEL.tables[t] || {};
const fieldLabel = (name, table) => (tableInfo(table).labels || {})[name] || (MODEL.fields || {})[name] || human(name);
const titleFor = (path) => {
  const seg = String(path).split("/").filter(Boolean)[0] || path;
  if (tableInfo(seg).label) return tableInfo(seg).label;
  const ent = CONTRACT.entities.find(e => e.table === seg);
  return ent && ent.name ? ent.name : human(seg);
};
const opName = (ep) => info(ep).label || ep.description || (ep.method + " " + ep.path);

function input(name, table, value) {
  const t = (CONTRACT.types[name] || "text").toLowerCase();
  const type = /int|real|float|num|decimal/.test(t) ? "number" : /date/.test(t) || /_date$|^date$/.test(name) ? "date" : "text";
  const box = el("input", { name, type, step: type === "number" ? "any" : undefined });
  if (value !== undefined && value !== null) box.value = String(value);
  return el("label", {}, [fieldLabel(name, table), box]);
}

function readForm(form, fields) {
  const body = {};
  for (const f of fields) {
    const v = form.elements[f] ? form.elements[f].value.trim() : "";
    if (v === "") continue;
    body[f] = form.elements[f].type === "number" ? Number(v) : v;
  }
  return body;
}

function fill(path, row) {
  let i = 0;
  return String(path).replace(/\{[^}]+\}|:\w+/g, () => (i++ === 0 ? row.id : ""));
}

// POST /loans {book_id} is offered on every row of the books list, with book_id = that row's id
// the Master's singular ("movies" -> "movie", "courses" -> "course"); the regex is only for unknown names
const singular = (t) => tableInfo(t).one || String(t).replace(/ies$/, "y").replace(/(sses|xes|ches|shes)$/, (m) => m.slice(0, -2)).replace(/s$/, "");
function linkActions(home, eps) {
  const table = String(home).split("/").filter(Boolean).pop() || "";
  const out = [];
  for (const ep of eps) {
    if (!["POST", "PUT", "PATCH"].includes(ep.method) || params(ep.path).length || isAuth(ep)) continue;
    if ((info(ep).home || prefix(ep.path)) === home) continue;
    const field = bodyFields(ep).find(f => f.endsWith("_id") && singular(table) === f.slice(0, -3));
    if (field) out.push({ ...ep, idField: field });
  }
  return out;
}

// 6 Dec (event planning test): rows of every list, by table. A loan / attendance row whose backend returns only
// event_id shows the event's name, and an event the user already joined shows "Katılımı iptal et", not "Katıl".
const ROWS = {};
const NAME_KEYS = ["title", "name", "username", "full_name"];
function nameOf(table, id) {
  const r = (ROWS[table] || []).find(x => x && String(x.id) === String(id));
  if (!r) return null;
  const key = [tableInfo(table).main].concat(NAME_KEYS).find(k => k && r[k] !== undefined && r[k] !== null && r[k] !== "");
  return key ? String(r[key]) : null;
}
// true / false when the user's rows of the link table are loaded (a private table lists only the user's rows),
// null when the page cannot tell (then both buttons stay)
function joined(link, fk, id) {
  if (!link || !fk || !(link in ROWS) || tableInfo(link).visibility !== "private") return null;
  const state = tableInfo(link).state || "durum";
  return ROWS[link].some(x => x && String(x[fk]) === String(id) && !(MODEL.inactive || []).includes(String(x[state] ?? "")));
}

// One row: the main field (title / name, or the linked thing's name) as heading, the state as a badge,
// the other filled fields with their Turkish names; ids, owners, passwords and tokens are not shown.
function rowView(row, actions, table) {
  const t = tableInfo(table);
  const skip = new Set(["id", "user_id"].concat(HIDDEN));
  const plain = Object.entries(row).filter(([k, v]) => !skip.has(k) && v !== null && v !== "" && typeof v !== "object");
  const shownKeys = plain.filter(([k]) => !(k.endsWith("_id") && row[k.slice(0, -3)] !== undefined));
  const linkedName = Object.keys(t.links || {}).map(fk => fk.slice(0, -3)).find(k => row[k] !== undefined && row[k] !== null);
  let headKey = t.main && row[t.main] !== undefined && row[t.main] !== null && row[t.main] !== "" ? t.main : linkedName;
  let head = headKey ? String(row[headKey]) : null;
  if (!headKey) {  // the backend sent only event_id: the event's name from the events list
    const fk = Object.keys(t.links || {}).find(k => nameOf(t.links[k], row[k]));
    if (fk) { headKey = fk; head = nameOf(t.links[fk], row[fk]); }
  }
  if (!headKey) headKey = (shownKeys.find(([k]) => k !== t.state && k !== "durum") || [null])[0];
  if (head === null) head = headKey ? String(row[headKey]) : "#" + row.id;
  const stateKey = t.state && row[t.state] !== undefined ? t.state : (row.durum !== undefined ? "durum" : null);
  const title = el("strong", { textContent: head });
  const top = el("div", { className: "row-top" }, [title]);
  if (stateKey && row[stateKey] !== null && row[stateKey] !== "") top.append(el("span", { className: "badge", textContent: String(row[stateKey]) }));
  const meta = shownKeys.filter(([k]) => k !== headKey && k !== stateKey)
    .map(([k, v]) => fieldLabel(k, table) + ": " + (k.endsWith("_id") ? (nameOf((t.links || {})[k], v) || "#" + v) : v));
  const li = el("li", {}, [top, el("div", { className: "meta", textContent: meta.join(" · ") })]);
  if (actions.length && row.id !== undefined) {
    const box = el("div", { className: "row-actions" });
    const state = stateKey ? row[stateKey] : undefined;
    // "Tamamla" / "İade et" first, "Sil" last
    for (const ep of [...actions].sort((a, b) => (a.method === "DELETE") - (b.method === "DELETE"))) {
      const role = info(ep).role;
      if (state !== undefined && (state === info(ep).done || (role === "close" && (MODEL.inactive || []).includes(state)))) continue;
      if (info(ep).exclusive && state !== undefined && state !== null && state !== "müsait") continue;  // already out
      const linkTable = ["link", "unlink"].includes(role) ? info(ep).link : (ep.idField ? info(ep).table : null);
      if (linkTable && tableInfo(linkTable).membership) {
        const done = joined(linkTable, info(ep).fk || ep.idField, row.id);
        if (done === true && role !== "unlink") continue;  // already joined: no second "Katıl"
        if (done === false && role === "unlink") continue;  // not joined: nothing to cancel
      }
      // POST /events/{id}/attend {event_id}: the event is this row, the user is not asked for its number
      const selfField = params(ep.path).length ? bodyFields(ep).find(f => f === info(ep).fk || f === singular(table) + "_id") : null;
      const fields = bodyFields(ep).filter(f => f !== ep.idField && f !== selfField);
      const form = el("form", {}, fields.map(f => input(f, info(ep).link || table, role === "update" ? row[f] : undefined)));
      form.append(el("button", { type: "submit", textContent: opName(ep), className: ep.method === "DELETE" ? "danger" : "" }));
      const out = el("div", { className: "nested", hidden: true });
      form.onsubmit = async (e) => {
        e.preventDefault();
        try {
          let body = ep.method === "GET" || ep.method === "DELETE" ? undefined : readForm(form, fields);
          if (ep.idField) body = Object.assign(body || {}, { [ep.idField]: row.id });
          if (selfField && body !== undefined) body[selfField] = row.id;
          const res = await api(ep.method, ep.idField ? ep.path : fill(ep.path, row), body);
          if (ep.method === "GET") {
            const rows = toRows(res);
            out.hidden = false;
            out.replaceChildren(rows.length ? el("ul", { className: "rows" }, rows.map(r => rowView(r, [], info(ep).link || table)))
                                            : el("p", { className: "meta", textContent: "Henüz kayıt yok." }));
            return;
          }
          say(opName(ep) + ": tamam", true);
          await loadAll();
        } catch (err) { say(opName(ep) + ": " + err.message); }
      };
      box.append(form, out);
    }
    li.append(box);
  }
  return li;
}

const toRows = (data) => Array.isArray(data) ? data : (data && typeof data === "object" ? (Object.values(data).find(Array.isArray) || [data]) : []);
const LISTS = [];
async function fetchList(list, query) {
  const ep = query && list.searchEp ? list.searchEp : list.ep;
  const qs = query && Object.keys(query).length ? "?" + new URLSearchParams(query).toString() : "";
  try {
    const rows = toRows(await api("GET", ep.path + qs));
    if (!query) ROWS[list.home] = rows;
    return rows;
  } catch (err) { return err; }
}
function showList(list, rows, query) {
  if (rows instanceof Error) {
    list.ul.replaceChildren(el("li", { className: "meta", textContent: "Yüklenemedi: " + rows.message }));
    return;
  }
  list.ul.replaceChildren(...rows.map(r => rowView(r, list.actions, list.home)));
  for (const t of (MODEL.totals || []).filter(t => t.table === list.home && rows.length)) {  // "harcamaların toplamı"
    const all = rows.map(r => r[t.field]).filter(v => v !== null && v !== undefined && v !== "").map(Number);
    const sum = all.reduce((a, b) => a + b, 0);
    list.ul.append(el("li", { className: "total", textContent: t.label + Math.round((t.op === "sum" ? sum : sum / (all.length || 1)) * 100) / 100 }));
  }
  if (!rows.length) list.ul.append(el("li", { className: "meta", textContent: query ? "Sonuç yok." : "Henüz kayıt yok." }));
}
async function loadList(list, query) { showList(list, await fetchList(list, query), query); }
async function loadAll() {
  const results = [];
  for (const list of LISTS) results.push(await fetchList(list));
  LISTS.forEach((list, i) => showList(list, results[i]));
}

// 4 Dec: a game / tool saves each finished result: its outcome's names (winner, score, result...) are mapped
// onto the contract's own request fields, so it lands in whatever table the planner made
async function saveResult(outcome) {
  const ep = CONTRACT.endpoints.find(e => String(e.method).toUpperCase() === "POST" && !isAuth(e) && info(e).role === "create");
  if (!ep || (CONTRACT.auth && !token)) return;
  const body = {};
  for (const f of bodyFields(ep)) {
    const t = (CONTRACT.types[f] || "text").toLowerCase();
    let v = outcome[f];
    if (/int|real|float|num|decimal|bool/.test(t)) {
      v = Number(v !== undefined && v !== null && v !== "" ? v : (outcome.score ?? outcome.value ?? 0));
      body[f] = Number.isFinite(v) ? (/int|bool/.test(t) ? Math.round(v) : v) : 0;
    } else if (v !== undefined && v !== null) {
      body[f] = String(v);
    } else {
      body[f] = /date/.test(t) || /(^|_)date$/.test(f) ? new Date().toISOString().slice(0, 10) : String(outcome.summary ?? outcome.result ?? "");
    }
  }
  try { await api("POST", ep.path, body); say("Sonuç kaydedildi.", true); await loadAll(); }
  catch (err) { say("Sonuç kaydedilemedi: " + err.message); }
}
const HAS_TOOL = typeof TOOL === "function" && !!CONTRACT.tool;

const LIST_ROLES = ["list", "search", "mine", undefined];
function buildApp() {
  const app = document.getElementById("app");
  app.replaceChildren();
  LISTS.length = 0;
  if (HAS_TOOL) {
    const card = el("section", { className: "card", id: "tool" }, [el("h2", { textContent: CONTRACT.tool.title || "Oyun" })]);
    app.append(card);
    try { TOOL(card, saveResult); } catch (err) { card.append(el("p", { className: "meta", textContent: "Araç başlatılamadı: " + err.message })); }
  }
  const eps = CONTRACT.endpoints.filter(ep => !isAuth(ep) && info(ep).role !== "skip" && info(ep).role !== "auth");
  // Group by the table whose rows an endpoint lists or acts on (POST /books/{id}/borrow belongs to books)
  const groups = new Map();
  for (const ep of eps) {
    const home = info(ep).home || prefix(ep.path);
    if (!groups.has(home)) groups.set(home, []);
    groups.get(home).push(ep);
  }
  for (const [home, group] of groups) {
    const card = el("section", { className: "card" }, [el("h2", { textContent: tableInfo(home).label || titleFor(home) })]);
    const lists = group.filter(e => e.method === "GET" && !params(e.path).length && LIST_ROLES.includes(info(e).role));
    const rowActions = group.filter(e => params(e.path).length).concat(linkActions(home, eps));
    const coveredIds = new Set(eps.flatMap(e => linkActions(info(e).home || prefix(e.path), eps)).map(e => e.method + e.path));
    for (const ep of group.filter(e => ["POST", "PUT", "PATCH"].includes(e.method) && !params(e.path).length)) {
      const fields = bodyFields(ep);
      if (coveredIds.has(ep.method + ep.path) && fields.every(f => f.endsWith("_id"))) continue;  // a row button
      if (HAS_TOOL && info(ep).role === "create") continue;  // the tool saves its results itself
      const form = el("form", {}, fields.map(f => input(f, info(ep).table || home)));
      form.append(el("button", { type: "submit", textContent: opName(ep) }));
      form.onsubmit = async (e) => {
        e.preventDefault();
        try { await api(ep.method, ep.path, readForm(form, fields)); form.reset(); say(opName(ep) + ": kaydedildi", true); await loadAll(); }
        catch (err) { say(opName(ep) + ": " + err.message); }
      };
      card.append(form);
    }
    const listEp = lists.find(e => info(e).role !== "search") || lists[0];
    const searchEp = lists.find(e => info(e).role === "search" && bodyFields(e).length) ||
                     lists.find(e => (e.request || []).length && e.method === "GET");
    if (listEp) {
      const list = { ep: listEp, searchEp, home, actions: rowActions, ul: el("ul", { className: "rows" }) };
      LISTS.push(list);
      if (searchEp) {
        const sfields = (searchEp.request || []).map(f => typeof f === "string" ? f : f && f.name).filter(Boolean);
        const sform = el("form", { className: "search" }, sfields.map(f => input(f, home)));
        sform.append(el("button", { type: "submit", textContent: "Ara" }));
        const clear = el("button", { type: "button", className: "secondary", textContent: "Tümü" });
        clear.onclick = () => { sform.reset(); loadList(list); };
        sform.append(clear);
        sform.onsubmit = (e) => { e.preventDefault(); loadList(list, readForm(sform, sfields)); };
        card.append(sform);
      }
      card.append(list.ul);
    } else if (rowActions.length) {
      for (const ep of rowActions.filter(e => !e.idField)) {
        const fields = bodyFields(ep);
        const form = el("form", {}, [el("label", {}, ["Kayıt no", el("input", { name: "__id", type: "number", required: true })]), ...fields.map(f => input(f, home))]);
        form.append(el("button", { type: "submit", textContent: opName(ep) }));
        const out = el("div", { className: "nested", hidden: true });
        form.onsubmit = async (e) => {
          e.preventDefault();
          try {
            const res = await api(ep.method, fill(ep.path, { id: form.elements.__id.value }), ep.method === "GET" || ep.method === "DELETE" ? undefined : readForm(form, fields));
            if (ep.method === "GET") { out.hidden = false; out.replaceChildren(el("ul", { className: "rows" }, toRows(res).map(r => rowView(r, [], info(ep).link || home)))); }
            say(opName(ep) + ": tamam", true);
            if (ep.method !== "GET") await loadAll();
          } catch (err) { say(opName(ep) + ": " + err.message); }
        };
        card.append(form, out);
      }
    }
    for (const ep of group.filter(e => e.method === "GET" && !params(e.path).length && !LIST_ROLES.includes(info(e).role))) {
      const out = el("div", { className: "nested", hidden: true });
      const btn = el("button", { type: "button", className: "secondary", textContent: opName(ep) });
      btn.onclick = async () => {
        try {
          const res = await api("GET", ep.path);
          out.hidden = false;
          out.replaceChildren(...(Array.isArray(res) ? [el("ul", { className: "rows" }, res.map(r => rowView(r, [], info(ep).table || home)))]
            : [el("div", { className: "meta", textContent: Object.entries(res || {}).filter(([k]) => !HIDDEN.includes(k)).map(([k, v]) => fieldLabel(k, home) + ": " + (typeof v === "object" ? JSON.stringify(v) : v)).join(" · ") })]));
        } catch (err) { say(opName(ep) + ": " + err.message); }
      };
      card.append(btn, out);
    }
    if (card.children.length > 1) app.append(card);
  }
}

function render() {
  const loggedIn = !CONTRACT.auth || !!token;
  document.getElementById("auth").hidden = loggedIn;
  document.getElementById("app").hidden = !loggedIn;
  const who = document.getElementById("who");
  who.replaceChildren();
  if (CONTRACT.auth && token) {
    const out = el("button", { className: "secondary", textContent: "Çıkış" });
    out.onclick = () => { setToken(""); say("Çıkış yapıldı.", true); };
    who.append(out);
  }
  if (loggedIn) loadAll();
}

async function login(form) {
  const body = { username: form.elements.username.value.trim(), password: form.elements.password.value };
  const data = await api("POST", "/login", body);
  const t = data && (data.token || data.access_token);
  if (!t) throw new Error("giriş yanıtında token yok");
  setToken(t);
  say("Hoş geldin, " + body.username + ".", true);
}

const authForm = document.getElementById("auth-form");
authForm.onsubmit = async (e) => {
  e.preventDefault();
  try { await login(authForm); } catch (err) { say("Giriş: " + err.message); }
};
document.getElementById("register-btn").onclick = async () => {
  if (!authForm.reportValidity()) return;
  try {
    await api("POST", "/register", { username: authForm.elements.username.value.trim(), password: authForm.elements.password.value });
    await login(authForm);
  } catch (err) { say("Kayıt: " + err.message); }
};

__TOOL_JS__
buildApp();
render();
</script>
</body>
</html>
"""

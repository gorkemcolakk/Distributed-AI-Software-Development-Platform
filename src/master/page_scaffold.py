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
Deterministic, no model call.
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
    paths = {p.rstrip("/") for m, p in _endpoints(contract) if m == "POST"}
    return all(a in paths for a in AUTH_PATHS)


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
    endpoints = _endpoints(contract)
    problems: List[str] = []
    if has_auth(contract):
        for path in AUTH_PATHS:
            if path not in html:
                problems.append(f"sayfa {path} çağırmıyor (kullanıcı {'kayıt olamaz' if path == '/register' else 'giriş yapamaz'})")
                continue
            for keys in _json_keys_near(html, path):
                if not {"username", "password"} <= keys:
                    problems.append(f"{path} isteği username/password yerine {sorted(keys) or 'boş gövde'} gönderiyor (422)")
        if not re.search(r"Authorization", html) or "Bearer" not in html:
            problems.append("sayfa token'ı Authorization: Bearer başlığıyla göndermiyor (korumalı uçlar 401 döner)")
    domain = [(m, p) for m, p in endpoints if p.rstrip("/") not in AUTH_PATHS]
    if domain and not find_fetch_calls(html):
        problems.append("sayfa hiçbir uç noktayı çağırmıyor")
    else:
        problems += [f"liste yüklenmiyor: {x}" for x in missing_list_loads(html, domain)]
        problems += [f"işlem kullanılmıyor: {x}" for x in missing_actions(html, domain)]
    return problems


def _field_types(contract: Dict[str, Any]) -> Dict[str, str]:
    types: Dict[str, str] = {}
    for entity in contract.get("entities") or []:
        for field in entity.get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                types.setdefault(str(field["name"]), str(field.get("type") or "text").lower())
    return types


def page_skeleton(contract: Optional[Dict[str, Any]], title: str) -> str:
    """Self-contained working page for the contract (all behaviour comes from the embedded contract)."""
    contract = contract or {}
    data = {
        "endpoints": [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)],
        "entities": [{"name": e.get("name"), "table": e.get("table")} for e in contract.get("entities") or []
                     if isinstance(e, dict)],
        "types": _field_types(contract),
        "auth": has_auth(contract),
    }
    safe_title = html_lib.escape(title or "Uygulama")
    # "</" inside the JSON would end the <script> block early
    contract_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return _PAGE.replace("__TITLE__", safe_title).replace("__CONTRACT__", contract_json)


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
  pre { white-space:pre-wrap; background:var(--bg); padding:8px; border-radius:6px; font-size:.8rem; }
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
const titleFor = (path) => {
  const seg = String(path).split("/").filter(Boolean)[0] || path;
  const ent = CONTRACT.entities.find(e => e.table === seg);
  return ent && ent.name ? ent.name : human(seg);
};
const opName = (ep) => ep.description || (ep.method + " " + ep.path);

function input(name) {
  const t = (CONTRACT.types[name] || "text").toLowerCase();
  const type = /int|real|float|num|decimal/.test(t) ? "number" : /date/.test(t) || /_date$|^date$/.test(name) ? "date" : "text";
  return el("label", {}, [human(name), el("input", { name, type, step: type === "number" ? "any" : undefined })]);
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
const singular = (t) => String(t).replace(/ies$/, "y").replace(/(ses|xes|ches|shes)$/, (m) => m.slice(0, -2)).replace(/s$/, "");
function linkActions(base, eps) {
  const table = String(base).split("/").filter(Boolean).pop() || "";
  const out = [];
  for (const ep of eps) {
    if (!["POST", "PUT", "PATCH"].includes(ep.method) || params(ep.path).length || isAuth(ep)) continue;
    if (prefix(ep.path) === base) continue;
    const field = bodyFields(ep).find(f => f.endsWith("_id") && singular(table) === f.slice(0, -3));
    if (field) out.push({ ...ep, idField: field });
  }
  return out;
}

function rowView(row, actions) {
  const shown = Object.entries(row).filter(([k]) => !HIDDEN.includes(k) && k !== "id" && k !== "user_id");
  const head = shown.length ? String(shown[0][1]) : "#" + row.id;
  const li = el("li", {}, [el("strong", { textContent: head }),
    el("div", { className: "meta", textContent: shown.slice(1).map(([k, v]) => human(k) + ": " + v).join(" · ") })]);
  if (actions.length && row.id !== undefined) {
    const box = el("div", { className: "row-actions" });
    for (const ep of actions) {
      const fields = bodyFields(ep).filter(f => f !== ep.idField);
      const form = el("form", {}, fields.map(input));
      form.append(el("button", { type: "submit", textContent: opName(ep) }));
      const out = el("pre", { hidden: true });
      form.onsubmit = async (e) => {
        e.preventDefault();
        try {
          let body = ep.method === "GET" || ep.method === "DELETE" ? undefined : readForm(form, fields);
          if (ep.idField) body = Object.assign(body || {}, { [ep.idField]: row.id });
          const res = await api(ep.method, ep.idField ? ep.path : fill(ep.path, row), body);
          if (ep.method === "GET") { out.hidden = false; out.textContent = JSON.stringify(res, null, 2); }
          say(opName(ep) + ": tamam", true);
          if (ep.method !== "GET") await loadAll();
        } catch (err) { say(opName(ep) + ": " + err.message); }
      };
      box.append(form, out);
    }
    li.append(box);
  }
  return li;
}

const lists = {};
async function loadList(ep) {
  const ul = lists[ep.path];
  if (!ul) return;
  try {
    const data = await api("GET", ep.path);
    const rows = Array.isArray(data) ? data : (data && typeof data === "object" ? (Object.values(data).find(Array.isArray) || [data]) : []);
    ul.replaceChildren(...rows.map(r => rowView(r, ul.actions)));
    if (!rows.length) ul.append(el("li", { className: "meta", textContent: "Henüz kayıt yok." }));
  } catch (err) { ul.replaceChildren(el("li", { className: "meta", textContent: "Yüklenemedi: " + err.message })); }
}
async function loadAll() { for (const ep of CONTRACT.endpoints.filter(e => e.method === "GET" && !params(e.path).length)) await loadList(ep); }

function buildApp() {
  const app = document.getElementById("app");
  app.replaceChildren();
  const eps = CONTRACT.endpoints.filter(ep => !isAuth(ep));
  const listEps = eps.filter(ep => ep.method === "GET" && !params(ep.path).length);
  const used = new Set();
  const groups = {};
  for (const ep of eps) (groups[prefix(ep.path)] = groups[prefix(ep.path)] || []).push(ep);
  for (const [base, group] of Object.entries(groups)) {
    const card = el("section", { className: "card" }, [el("h2", { textContent: titleFor(base) })]);
    for (const ep of group.filter(e => ["POST", "PUT", "PATCH"].includes(e.method) && !params(e.path).length)) {
      used.add(ep);
      const fields = bodyFields(ep);
      const form = el("form", {}, fields.map(input));
      form.append(el("button", { type: "submit", textContent: opName(ep) }));
      form.onsubmit = async (e) => {
        e.preventDefault();
        try { await api(ep.method, ep.path, readForm(form, fields)); form.reset(); say(opName(ep) + ": kaydedildi", true); await loadAll(); }
        catch (err) { say(opName(ep) + ": " + err.message); }
      };
      card.append(form);
    }
    const rowActions = group.filter(e => params(e.path).length);
    rowActions.forEach(e => used.add(e));
    const listEp = listEps.find(e => e.path.replace(/\/+$/, "") === base.replace(/\/+$/, ""));
    if (listEp) {
      used.add(listEp);
      const ul = el("ul", { className: "rows" });
      ul.actions = rowActions.concat(linkActions(base, eps));
      lists[listEp.path] = ul;
      card.append(el("h3", { className: "meta", textContent: opName(listEp) }), ul);
    } else if (rowActions.length) {
      for (const ep of rowActions) {
        const fields = bodyFields(ep);
        const form = el("form", {}, [el("label", {}, ["kayıt no", el("input", { name: "__id", type: "number", required: true })]), ...fields.map(input)]);
        form.append(el("button", { type: "submit", textContent: opName(ep) }));
        const out = el("pre", { hidden: true });
        form.onsubmit = async (e) => {
          e.preventDefault();
          try {
            const res = await api(ep.method, fill(ep.path, { id: form.elements.__id.value }), ep.method === "GET" || ep.method === "DELETE" ? undefined : readForm(form, fields));
            out.hidden = false; out.textContent = JSON.stringify(res, null, 2);
            say(opName(ep) + ": tamam", true);
          } catch (err) { say(opName(ep) + ": " + err.message); }
        };
        card.append(form, out);
      }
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

buildApp();
render();
</script>
</body>
</html>
"""

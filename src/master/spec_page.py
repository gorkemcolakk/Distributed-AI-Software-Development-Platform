"""
S5 (Eren Görkem Çolak, 11 Dec): the Master's page for a written specification (contract["spec"]).

page_scaffold's page is built for the Master's own apps: Turkish, sign-up / log-in first, a card list per
table with row buttons. A specification asks for its own screens in its own language ("Add a Book" and
"Search Books" pages with a navigation bar, "Book saved.", "No books found."), with no login when it says so.
When the Frontend agent's page cannot be used, this page is served instead. It is built only from the
contract the specification produced:

- one view per add endpoint (POST /api/books): a form with the request fields, a Save button, a message area,
  and under it the table's other list (GET /api/books/recent, "recently added");
- one view per search endpoint (GET /api/books?search=): a search box, the count message and the results;
- a list view for a table that has neither;
- a navigation bar with one link per view, the current one highlighted; "/" opens the first view;
- delete / action / edit buttons on each row for the endpoints with an {id};
- list answers may be wrapped ({"count": 2, "books": [...]}); errors are read from the document's error key
  ({"error": "..."}), FastAPI's detail, or "Server error, please try again." when the server fails;
- 12 Dec: an app with sign-in opens with Log in / Sign up (the document's addresses and fields) and sends the
  token with every call; a doctor_id is picked from the doctors' list, a "low, medium or high" field from its
  values, dates and numbers get their own inputs; summary endpoints show their numbers;
- every value is shown with textContent, so a title like <script>alert(1)</script> stays text.
"""

from __future__ import annotations

import html as html_lib
import json
from typing import Any, Dict, List, Optional

from src.master.app_model import EN_VALUES, auth_paths, build_app_model, field_label, humanize, singular, singular_tr, turkish_label

TEXTS = {
    "en": {"add": "Add a {one}", "save": "Save", "saved": "{One} saved.", "search": "Search {many}",
           "search_button": "Search", "found": "{n} {many} found", "found_one": "1 {one} found",
           "none": "No {many} found.", "server": "Server error, please try again.", "recent": "Recently added {many}",
           "all": "All {many}", "delete": "Delete", "edit": "Edit", "cancel": "Cancel", "empty": "Nothing yet.",
           "done": "Done.", "nav": "Main navigation", "lang": "en", "login": "Log in", "register": "Sign up",
           "logout": "Log out", "summary": "Summary", "choose": "Choose...", "any": "All", "yes": "yes", "no": "no",
           "registered": "Your account is ready. Please log in."},
    "tr": {"add": "{One} ekle", "save": "Kaydet", "saved": "{One} kaydedildi.", "search": "{Many} ara",
           "search_button": "Ara", "found": "{n} kayıt bulundu", "found_one": "1 kayıt bulundu",
           "none": "Kayıt bulunamadı.", "server": "Sunucu hatası, lütfen tekrar deneyin.",
           "recent": "Son eklenenler", "all": "Tüm kayıtlar", "delete": "Sil", "edit": "Düzenle",
           "cancel": "Vazgeç", "empty": "Henüz kayıt yok.", "done": "Tamam.", "nav": "Ana menü", "lang": "tr", "login": "Giriş yap", "register": "Kayıt ol",
           "logout": "Çıkış yap", "summary": "Özet", "choose": "Seçin...", "any": "Hepsi", "yes": "evet", "no": "hayır",
           "registered": "Hesabınız hazır. Giriş yapabilirsiniz."},
}
RECENT_WORDS = ("recent", "latest", "newest", "last", "son")
# 11 Dec: the Master stores its state column as "durum" with Turkish values (app_model); an English page
# shows them in English
EN_NAMES = {"durum": "Status"}
PAGING = ("page", "limit", "offset", "page_size", "per_page", "size", "sort", "sort_by", "order", "order_by",
          "sort_order", "direction")
LONG_TEXT = ("description", "content", "comment", "notes", "body", "details", "aciklama", "icerik", "yorum")
HIDDEN_FIELDS = ("id", "user_id", "password", "password_hash", "token")


def _words(table: str, lang: str, label: str = "") -> Dict[str, str]:
    if lang == "tr" and label:  # "Araçlar" -> "Araç ekle", "Araçlar ara"
        one = singular_tr(label)
        return {"one": one.lower(), "One": one, "many": label.lower(), "Many": label}
    one = singular(table).replace("_", " ")
    many = table.replace("_", " ")
    return {"one": one, "One": humanize(one), "many": many, "Many": humanize(many)}


def _fill(template: str, words: Dict[str, str]) -> str:
    out = template.replace("a {one}", "an {one}") if words["one"][:1] in "aeio" else template
    for key, value in words.items():
        out = out.replace("{" + key + "}", value)
    return out


def _field_types(contract: Dict[str, Any]) -> Dict[str, str]:
    types: Dict[str, str] = {}
    for entity in contract.get("entities") or []:
        for field in entity.get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                types.setdefault(str(field["name"]), str(field.get("type") or "text").lower())
    return types


# check_page cannot read this page's calls (paths come from APP data): it is built from the contract
MARKER = '<meta name="generator" content="master-spec-page">'


def spec_views(contract: Dict[str, Any]) -> Dict[str, Any]:
    """The page's views and row actions, from the contract's endpoints."""
    lang = contract.get("lang") if contract.get("lang") in TEXTS else "en"
    t = TEXTS[lang]
    model = build_app_model(contract)
    raw = {(str(ep.get("method") or "GET").upper(), str(ep.get("path") or "")): ep
           for ep in contract.get("endpoints") or [] if isinstance(ep, dict)}
    views: List[Dict[str, Any]] = []
    rows: Dict[str, List[Dict[str, Any]]] = {}
    fields_of: Dict[str, List[str]] = {}
    for table, info in model.tables.items():
        fields_of[table] = [f for f in info["fields"] if f not in HIDDEN_FIELDS]
    for ep in model.endpoints:
        table, role, path, method = ep.get("table"), ep.get("role"), ep["path"], ep["method"]
        src = raw.get((method, path), {})
        if not table or role == "auth":
            continue
        if role == "nested":  # GET /doctors/{id}/appointments: a button on the doctor that opens the list
            rows.setdefault(table, []).append({"method": "GET", "path": path, "table": ep.get("link"), "request": [],
                                               "label": model.tables[ep["link"]]["label"] if lang == "tr" and ep.get("link")
                                               in model.tables else humanize(ep.get("link"))})
        elif src.get("stats") and "{" in path:  # GET /students/{id}/average: a button that shows the numbers
            rows.setdefault(table, []).append({"method": "GET", "path": path, "stats": True, "request": [],
                                               "label": (turkish_label if lang == "tr" else humanize)(path.rstrip("/").split("/")[-1])})
        if role in ("delete", "update", "link", "close", "state") or (method != "GET" and "{" in path):
            label = (t["delete"] if role == "delete" else t["edit"] if role == "update"
                     else (turkish_label if lang == "tr" else humanize)(ep.get("verb") or path.rstrip("/").split("/")[-1]))
            rows.setdefault(table, []).append({"method": method, "path": path, "label": label,
                                               "request": [f for f in src.get("request") or []
                                                           if isinstance(f, str)]})
    for table in model.tables:
        words = _words(table, lang, model.tables[table]["label"])
        eps = [ep for ep in model.endpoints if ep.get("table") == table]
        lists = [ep for ep in eps if ep["method"] == "GET" and "{" not in ep["path"]
                 and not raw.get((ep["method"], ep["path"]), {}).get("stats")]
        searches = [ep for ep in lists if _asked(raw.get((ep["method"], ep["path"]), {}))]
        plain = [ep for ep in lists if ep not in searches]
        recent = next((ep for ep in plain if any(w in ep["path"].lower().rstrip("/").split("/")[-1]
                                                 for w in RECENT_WORDS)), None)
        for ep in eps:
            if ep["method"] != "POST" or "{" in ep["path"]:
                continue
            # a records app without a plain list shows its search endpoint's full list under the form
            under = recent or (plain[0] if plain else (searches[0] if searches else None))
            views.append({"id": f"add-{table}", "kind": "add", "table": table, "title": _fill(t["add"], words),
                          "path": ep["path"], "fields": [f for f in raw.get(("POST", ep["path"]), {}).get("request") or []
                                                         if isinstance(f, str)],
                          "saved": _fill(t["saved"], words),
                          "list": under["path"] if under else None,
                          "list_title": _fill(t["recent"] if under is recent else t["all"], words) if under else ""})
        for ep in searches:
            views.append({"id": f"search-{table}", "kind": "search", "table": table, "title": _fill(t["search"], words),
                          "path": ep["path"], "params": _asked(raw[(ep["method"], ep["path"])]),
                          "found": _fill(t["found"], words), "found_one": _fill(t["found_one"], words),
                          "none": _fill(t["none"], words)})
        shown = {v.get("list") for v in views if v["table"] == table} | {v["path"] for v in views if v["table"] == table}
        for ep in plain:
            if ep["path"] in shown:
                continue
            views.append({"id": f"list-{table}-{len(views)}", "kind": "list", "table": table, "path": ep["path"],
                          "title": _fill(t["recent"] if ep is recent else t["all"], words)})
    for (method, path), ep in raw.items():
        if ep.get("stats") and "{" not in path:
            views.append({"id": f"summary-{len(views)}", "kind": "stats", "table": "", "path": path, "title": t["summary"]})
    signing = auth_paths(contract)
    auth = None
    if signing:
        stated = contract.get("auth") or {}
        register, login = (raw.get(("POST", p)) or raw.get(("POST", p + "/")) or {} for p in signing)
        auth = {"register": signing[0], "login": signing[1],
                "register_fields": [f for f in register.get("request") or [] if isinstance(f, str)] or ["username", "password"],
                "login_fields": [f for f in login.get("request") or [] if isinstance(f, str)]
                                or [stated.get("identity") or "username", stated.get("password") or "password"]}
    # doctor_id is chosen from the doctors' list when the document has one
    links: Dict[str, Dict[str, Any]] = {}
    for table, info in model.tables.items():
        for field, target in info["links"].items():
            source = next((ep["path"] for ep in model.endpoints if ep.get("table") == target and ep["method"] == "GET"
                           and ep.get("role") in ("list", "search", "mine") and "{" not in ep["path"]
                           and not raw.get(("GET", ep["path"]), {}).get("stats")), None)
            if source and model.tables[target]["main"]:
                links[field] = {"path": source, "main": model.tables[target]["main"]}
    options = {r["field"]: r["values"] for r in contract.get("checks") or [] if r.get("kind") == "one_of"}
    if (contract.get("roles") or {}).get("assign") == "sent":
        options.setdefault(contract["roles"]["field"], [contract["roles"]["other"], contract["roles"]["name"]])
    envelopes = {str(ep.get("path")): ep.get("envelope") for ep in contract.get("endpoints") or []
                 if isinstance(ep, dict) and ep.get("envelope")}
    # "Günlük ücret" for gunluk_ucret, also for what only the form asks for
    turkish = {f: field_label(f) for f in {*(x for names in fields_of.values() for x in names),
                                          *(x for ep in raw.values() for x in ep.get("request") or [] if isinstance(x, str))}}
    words = {"sum": "Total", "avg": "Average"} if lang == "en" else {"sum": "Toplam", "avg": "Ortalama"}
    totals = [dict(x, label=words[x["op"]] + ": ") for x in contract.get("totals") or []]
    return {"views": views, "rows": rows, "totals": totals, "fields": fields_of, "types": _field_types(contract), "texts": t,
            "error_key": contract.get("error_key") or "error", "envelopes": envelopes, "auth": auth, "links": links,
            "options": options, "long": list(LONG_TEXT), "main": {t_: i["main"] for t_, i in model.tables.items()},
            "own": contract.get("names") or {}, "names": EN_NAMES if lang == "en" else turkish, "values": EN_VALUES if lang == "en" else {}}


def _asked(ep: Dict[str, Any]) -> List[str]:
    """The query fields a person fills in (paging and sorting are not search fields)."""
    return [f for f in ep.get("request") or [] if isinstance(f, str) and f.lower() not in PAGING]


def spec_page(contract: Optional[Dict[str, Any]], title: str) -> str:
    contract = contract or {}
    data = spec_views(contract)
    lang = data["texts"]["lang"]
    safe_title = html_lib.escape(title or ("Application" if lang == "en" else "Uygulama"))
    data_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (_PAGE.replace("__LANG__", lang).replace("__TITLE__", safe_title).replace("__DATA__", data_json))


_PAGE = r"""<!DOCTYPE html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="master-spec-page">
<title>__TITLE__</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background: #f5f6f8; color: #1d2330; }
  header { background: #243b6b; color: #fff; padding: 14px 24px; }
  header h1 { margin: 0 0 10px; font-size: 1.3rem; }
  nav a { color: #dbe4ff; text-decoration: none; margin-right: 8px; padding: 6px 12px; border-radius: 6px; display: inline-block; }
  nav a.active { background: #fff; color: #243b6b; font-weight: 600; }
  main { max-width: 760px; margin: 24px auto; padding: 0 16px; }
  section { background: #fff; border-radius: 10px; padding: 20px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
  h2 { margin-top: 0; font-size: 1.2rem; }
  h3 { font-size: 1rem; margin: 22px 0 8px; }
  label { display: block; margin: 10px 0 4px; font-weight: 600; }
  input, select, textarea { font-family: inherit; background: #fff; width: 100%; padding: 9px 10px; border: 1px solid #c5cbd6; border-radius: 6px; font-size: 1rem; }
  input[type=checkbox] { width: auto; }
  nav button.link { margin: 0; background: transparent; color: #dbe4ff; padding: 6px 12px; }
  dl.stats { display: grid; grid-template-columns: 1fr auto; gap: 8px 16px; margin: 0; } dl.stats dd { margin: 0; font-weight: 700; }
  li ul.rows { width: 100%; padding-left: 14px; } li form { width: 100%; }
  button { margin-top: 12px; padding: 9px 18px; border: 0; border-radius: 6px; background: #2f5bd3; color: #fff; font-size: 1rem; cursor: pointer; }
  button.small { margin: 0 0 0 6px; padding: 4px 10px; font-size: .85rem; background: #5b6476; }
  .msg { min-height: 1.4em; margin-top: 10px; }
  .msg.ok { color: #18794e; } .msg.err { color: #b42318; }
  ul.rows { list-style: none; padding: 0; margin: 0; }
  ul.rows li { padding: 9px 4px; border-bottom: 1px solid #eceef2; display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .meta { color: #6b7385; font-size: .85rem; margin-left: 8px; }
</style>
</head>
<body>
<header><h1>__TITLE__</h1><nav id="nav"></nav></header>
<main id="main"></main>
<script>
const APP = __DATA__;
const T = APP.texts;

function el(tag, attrs, text) {
  const node = document.createElement(tag);
  Object.entries(attrs || {}).forEach(([k, v]) => { if (k === "class") node.className = v; else node.setAttribute(k, v); });
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}
function label(name) {
  if (APP.names && APP.names[name]) return APP.names[name];
  const s = String(name).replace(/(.)_id$/, "$1").replace(/_/g, " "); return s.charAt(0).toUpperCase() + s.slice(1);
}
const KEY = "token:" + document.title;
let token = null;
try { token = localStorage.getItem(KEY); } catch (e) { token = null; }
function setToken(value) {
  token = value;
  try { if (value) localStorage.setItem(KEY, value); else localStorage.removeItem(KEY); } catch (e) { /* private mode */ }
  drawNav();
}
function findToken(data) {
  if (!data || typeof data !== "object") return null;
  for (const [k, v] of Object.entries(data)) {
    if (typeof v === "string" && /token|jwt/i.test(k) && !/type/i.test(k)) return v;
    const inner = findToken(v);
    if (inner) return inner;
  }
  return null;
}
const refs = {};  // field -> {id: name}, e.g. doctor_id -> {1: "Dr. Kaya"}
async function loadRefs(fields) {
  for (const f of fields) {
    const link = APP.links[f];
    if (!link) continue;
    const r = await call("GET", link.path);
    if (!r.ok) continue;
    refs[f] = {};
    rowsOf(r.data, link.path).forEach(x => { refs[f][x.id] = x[link.main] !== undefined ? x[link.main] : "#" + x.id; });
  }
}
function cell(f, v) {
  if (refs[f] && refs[f][v] !== undefined) return refs[f][v];
  if (typeof v === "boolean") return v ? T.yes : T.no;
  if (Array.isArray(v)) return v.join(", ");
  return shown(v);
}
function makeInput(f, id, query, own) {
  const kind = APP.types[f] || "text";
  const list = own || APP.options[f] || (APP.links[f] ? [] : null);
  if (list) {
    const select = el("select", { id, name: f });
    select.appendChild(el("option", { value: "" }, query ? T.any : T.choose));
    list.forEach(v => select.appendChild(el("option", { value: v }, v)));
    if (APP.links[f]) loadRefs([f]).then(() => {
      const keep = select.dataset.value || select.value;
      Object.entries(refs[f] || {}).forEach(([key, name]) => select.appendChild(el("option", { value: key }, name)));
      if (keep) select.value = keep;
    });
    return select;
  }
  if (query) return el("input", { id, name: f, type: "search" });
  if (APP.long.includes(f)) return el("textarea", { id, name: f, rows: "3" });
  const type = /bool/.test(kind) ? "checkbox" : /password|passwd|parola|sifre/.test(f) ? "password" : /mail|posta/.test(f) ? "email"
    : /int|real|float|num|dec/.test(kind) ? "number" : /(^|_)(date|tarih)$|^due|_at$/.test(f) ? "date" : /(^|_)(time|saat)$/.test(f) ? "time" : "text";
  const input = el("input", { id, name: f, type });
  if (type === "number") input.step = "any";
  return input;
}
function setInput(input, v) {
  if (input.type === "checkbox") { input.checked = !!v; return; }
  const text = v === undefined || v === null ? "" : Array.isArray(v) ? v.join(", ") : String(v);
  input.dataset.value = text;
  input.value = input.type === "date" ? text.slice(0, 10) : text;
}
function bodyOf(inputs) {
  const body = {};
  inputs.forEach(i => { const v = value(i); if (v !== undefined) body[i.name] = v; });
  return body;
}
function shown(v) { return (APP.values && typeof v === "string" && APP.values[v]) || v; }
function rowsOf(data, path) {
  if (Array.isArray(data)) return data;
  if (!data || typeof data !== "object") return [];
  const env = APP.envelopes[path];
  if (env && Array.isArray(data[env.list])) return data[env.list];
  const first = Object.values(data).find(v => Array.isArray(v));
  return first || [];
}
function errorText(status, data) {
  if (status >= 500 || status === 0) return T.server;
  if (data && typeof data === "object") {
    const v = data[APP.error_key] || data.error || data.message || data.detail;
    if (typeof v === "string") return v;
    if (Array.isArray(v) && v.length) return v.map(x => (x && x.msg) || String(x)).join("; ");
  }
  return T.server;
}
function renamed(value, names) {  // due_date on this page, "dueDate" in the API
  if (Array.isArray(value)) return value.map(x => renamed(x, names));
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [names[k] || k, renamed(v, names)]));
}
const SNAKE = Object.fromEntries(Object.entries(APP.own || {}).map(([k, v]) => [v, k]));
async function call(method, path, body) {
  try {
    const opts = { method, headers: {} };
    if (token) opts.headers.Authorization = "Bearer " + token;
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(renamed(body, APP.own || {})); }
    const res = await fetch(path, opts);
    let data = null;
    try { data = renamed(await res.json(), SNAKE); } catch (e) { data = null; }
    if (res.status === 401 && APP.auth && token && path !== APP.auth.login) { setToken(null); show(); }
    return { ok: res.ok, status: res.status, data };
  } catch (e) {
    return { ok: false, status: 0, data: null };
  }
}
function value(input) {
  if (input.type === "checkbox") return input.checked;
  const v = input.type === "password" ? input.value : input.value.trim();
  if (APP.types[input.name] === "list") return v.split(",").map(x => x.trim()).filter(Boolean);
  const kind = APP.types[input.name] || "text";
  if (/int|real|float|num|dec/.test(kind) || APP.links[input.name]) {
    if (v === "") return undefined;  // not filled in: the field is left out
    return isNaN(Number(v)) ? v : Number(v);
  }
  return v;
}
function fill(path, id) { return path.replace(/\{[^}]+\}/, encodeURIComponent(id)); }

function renderRows(list, table, rows, reload) {
  list.innerHTML = "";
  const fields = APP.fields[table] || [];
  const main = APP.main[table] || fields.find(f => ["title", "name"].includes(f)) || fields[0];
  rows.forEach(row => {
    const li = el("li");
    const text = el("span");
    text.appendChild(el("strong", {}, row[main] !== undefined ? row[main] : (row.id !== undefined ? "#" + row.id : "")));
    fields.filter(f => f !== main && row[f] !== undefined && row[f] !== null && row[f] !== "")
      .forEach(f => text.appendChild(el("span", { class: "meta" }, label(f) + ": " + cell(f, row[f]))));
    li.appendChild(text);
    const actions = el("span");
    (APP.rows[table] || []).forEach(act => {
      const btn = el("button", { class: "small", type: "button" }, act.label);
      btn.addEventListener("click", async () => {
        if (act.method === "GET") { openNested(li, act, row); return; }
        // PATCH /tasks/{id}/complete takes nothing: it acts at once; PUT /tasks/{id} opens the record's form
        const edits = (act.method === "PUT" || act.method === "PATCH") && act.path.replace(/\/$/, "").endsWith("}");
        if (edits || act.request.length) { editRow(li, table, row, act, reload); return; }
        const r = await call(act.method, fill(act.path, row.id));
        if (!r.ok) { li.appendChild(el("span", { class: "msg err" }, errorText(r.status, r.data))); return; }
        reload();
      });
      actions.appendChild(btn);
    });
    li.appendChild(actions);
    list.appendChild(li);
  });
}
async function openNested(li, act, row) {
  const old = li.querySelector("ul.rows");
  if (old) { old.remove(); return; }
  const list = el("ul", { class: "rows" });
  li.appendChild(list);
  if (act.stats) {
    const r = await call("GET", fill(act.path, row.id));
    if (!r.ok) { list.appendChild(el("li", {}, errorText(r.status, r.data))); return; }
    Object.entries(r.data || {}).forEach(([k, n]) => list.appendChild(el("li", {}, label(k) + ": " + n)));
    return;
  }
  await loadList(fill(act.path, row.id), act.table, list, null, act.path);
}
function editRow(li, table, row, act, reload) {
  const form = el("form", { novalidate: "" });
  const editing = act.method !== "POST";
  const inputs = (act.request.length ? act.request : (APP.fields[table] || [])).map(f => {
    form.appendChild(el("label", {}, label(f)));
    const own = [f + "s", f + "es"].map(k => row[k]).find(v => Array.isArray(v));  // vote for one of this poll's options
    const input = makeInput(f, "row-" + row.id + "-" + f, false, own);
    input.setAttribute("aria-label", label(f));
    if (editing) setInput(input, row[f]);
    form.appendChild(input);
    return input;
  });
  const save = el("button", { type: "submit" }, T.save);
  const msg = el("div", { class: "msg" });
  const back = el("button", { type: "button", class: "small" }, T.cancel);
  back.addEventListener("click", reload);
  form.appendChild(save); form.appendChild(back); form.appendChild(msg);
  form.addEventListener("submit", async ev => {
    ev.preventDefault();
    const body = bodyOf(inputs);
    const r = await call(act.method, fill(act.path, row.id), body);
    if (!r.ok) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); return; }
    reload();
  });
  li.innerHTML = "";
  li.appendChild(el("strong", {}, act.label));
  li.appendChild(form);
}

function totals(list, data, path, table, rows) {  // {"expenses": [...], "total": 12.5}
  (APP.totals || []).filter(t => t.table === table).forEach(t => {  // a plain "I want to see the total"
    const all = rows.map(r => r[t.field]).filter(v => v !== null && v !== undefined && v !== "").map(Number);
    const sum = all.reduce((a, b) => a + b, 0);
    list.appendChild(el("li", { class: "total" }, t.label + Math.round((t.op === "sum" ? sum : sum / (all.length || 1)) * 100) / 100));
  });
  const env = APP.envelopes[path];
  Object.keys((env && env.sums) || {}).forEach(k => {
    if (data && data[k] !== undefined) list.appendChild(el("li", {}, label(k) + ": " + data[k]));
  });
}
async function loadList(path, table, list, msg, source) {
  const r = await call("GET", path);
  if (!r.ok) { if (msg) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); } return []; }
  const rows = rowsOf(r.data, source || path);
  await loadRefs(APP.fields[table] || []);
  renderRows(list, table, rows, () => loadList(path, table, list, msg, source));
  if (rows.length) totals(list, r.data, source || path, table, rows);
  if (!rows.length) list.appendChild(el("li", { class: "meta" }, T.empty));
  return rows;
}

function viewAdd(v, box) {
  const form = el("form", { id: v.id + "-form", novalidate: "" });  // the server's messages are shown
  const inputs = v.fields.map(f => {
    form.appendChild(el("label", { for: v.id + "-" + f }, label(f)));
    const input = makeInput(f, v.id + "-" + f);
    form.appendChild(input);
    return input;
  });
  form.appendChild(el("button", { type: "submit" }, T.save));
  const msg = el("div", { class: "msg", role: "status" });
  form.appendChild(msg);
  box.appendChild(form);
  let list = null;
  if (v.list) {
    box.appendChild(el("h3", {}, v.list_title));
    list = el("ul", { class: "rows" });
    box.appendChild(list);
    loadList(v.list, v.table, list);
  }
  form.addEventListener("submit", async ev => {
    ev.preventDefault();
    const body = bodyOf(inputs);
    const r = await call("POST", v.path, body);
    if (!r.ok) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); return; }
    msg.className = "msg ok"; msg.textContent = v.saved;
    inputs.forEach(i => { if (i.type === "checkbox") i.checked = false; else i.value = ""; });
    if (inputs[0]) inputs[0].focus();
    if (list) loadList(v.list, v.table, list);
  });
}
function viewSearch(v, box) {
  const form = el("form", { id: v.id + "-form" });
  const inputs = v.params.map(p => {
    form.appendChild(el("label", { for: v.id + "-" + p }, label(p)));
    const input = makeInput(p, v.id + "-" + p, true);
    form.appendChild(input);
    return input;
  });
  form.appendChild(el("button", { type: "submit" }, T.search_button));
  const msg = el("div", { class: "msg", role: "status" });
  form.appendChild(msg);
  const list = el("ul", { class: "rows" });
  box.appendChild(form); box.appendChild(list);
  async function run() {
    const q = new URLSearchParams();
    inputs.forEach(i => { if (i.value.trim() !== "") q.set(i.name, i.value.trim()); });
    const path = v.path + (q.toString() ? "?" + q.toString() : "");
    const r = await call("GET", path);
    list.innerHTML = "";
    if (!r.ok) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); return; }
    const rows = rowsOf(r.data, v.path);
    await loadRefs(APP.fields[v.table] || []);
    renderRows(list, v.table, rows, run);
    if (rows.length) totals(list, r.data, v.path, v.table, rows);
    msg.className = "msg ok";
    msg.textContent = rows.length === 0 ? v.none : rows.length === 1 ? v.found_one : v.found.replace("{n}", rows.length);
  }
  form.addEventListener("submit", ev => { ev.preventDefault(); run(); });
}
async function viewStats(v, box) {
  const msg = el("div", { class: "msg" });
  const box2 = el("dl", { class: "stats" });
  box.appendChild(msg); box.appendChild(box2);
  const r = await call("GET", v.path);
  if (!r.ok) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); return; }
  if (Array.isArray(r.data)) {  // one line per group: [{"category": "food", "total": 12.5}]
    r.data.forEach(row => {
      const [first, ...rest] = Object.entries(row);
      box2.appendChild(el("dt", {}, first[1])); box2.appendChild(el("dd", {}, rest.map(([k, n]) => label(k) + ": " + n).join(" · ")));
    });
    return;
  }
  Object.entries(r.data || {}).forEach(([k, n]) => {
    const parts = n && typeof n === "object" ? Object.entries(n).map(([g, x]) => g + ": " + x).join(", ") : n;
    box2.appendChild(el("dt", {}, label(k))); box2.appendChild(el("dd", {}, parts));
  });
}
function viewSign(v, box) {
  const form = el("form", { id: v.id + "-form", novalidate: "" });
  const inputs = v.fields.map(f => {
    form.appendChild(el("label", { for: v.id + "-" + f }, label(f)));
    const input = makeInput(f, v.id + "-" + f);
    form.appendChild(input);
    return input;
  });
  form.appendChild(el("button", { type: "submit" }, v.title));
  const msg = el("div", { class: "msg", role: "status" });
  form.appendChild(msg);
  box.appendChild(form);
  form.addEventListener("submit", async ev => {
    ev.preventDefault();
    const body = bodyOf(inputs);
    let r = await call("POST", v.path, body);
    if (!r.ok) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); return; }
    if (v.id === "register") {  // signed up: log in with the same values
      const again = {};
      APP.auth.login_fields.forEach(f => { if (body[f] !== undefined) again[f] = body[f]; });
      r = await call("POST", APP.auth.login, again);
      if (!r.ok) { msg.className = "msg ok"; msg.textContent = T.registered; return; }
    }
    setToken(findToken(r.data));
    location.hash = "";
    show();
  });
}
function viewList(v, box) {
  const list = el("ul", { class: "rows" });
  const msg = el("div", { class: "msg" });
  box.appendChild(msg); box.appendChild(list);
  loadList(v.path, v.table, list, msg);
}

function currentViews() {
  if (!APP.auth || token) return APP.views;
  return [{ id: "login", kind: "sign", title: T.login, path: APP.auth.login, fields: APP.auth.login_fields },
          { id: "register", kind: "sign", title: T.register, path: APP.auth.register, fields: APP.auth.register_fields }];
}
function show() {
  const views = currentViews();
  const id = (location.hash || "").replace("#", "") || (views[0] && views[0].id);
  const v = views.find(x => x.id === id) || views[0];
  document.querySelectorAll("#nav a").forEach(a => {
    const on = v && a.dataset.view === v.id;
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const main = document.getElementById("main");
  main.innerHTML = "";
  if (!v) return;
  const box = el("section", { id: v.id });
  box.appendChild(el("h2", {}, v.title));
  main.appendChild(box);
  ({ add: viewAdd, search: viewSearch, list: viewList, stats: viewStats, sign: viewSign })[v.kind](v, box);
}
const nav = document.getElementById("nav");
nav.setAttribute("aria-label", T.nav);
function drawNav() {
  nav.innerHTML = "";
  currentViews().forEach(v => {
    const a = el("a", { href: "#" + v.id }, v.title);
    a.dataset.view = v.id;
    nav.appendChild(a);
  });
  if (APP.auth && token) {
    const out = el("button", { class: "link", type: "button" }, T.logout);
    out.addEventListener("click", () => { setToken(null); location.hash = ""; show(); });
    nav.appendChild(out);
  }
}
drawNav();
window.addEventListener("hashchange", show);
show();
</script>
</body>
</html>
"""

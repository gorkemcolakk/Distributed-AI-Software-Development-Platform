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
- every value is shown with textContent, so a title like <script>alert(1)</script> stays text.
"""

from __future__ import annotations

import html as html_lib
import json
from typing import Any, Dict, List, Optional

from src.master.app_model import build_app_model, humanize, singular

TEXTS = {
    "en": {"add": "Add a {one}", "save": "Save", "saved": "{One} saved.", "search": "Search {many}",
           "search_button": "Search", "found": "{n} {many} found", "found_one": "1 {one} found",
           "none": "No {many} found.", "server": "Server error, please try again.", "recent": "Recently added {many}",
           "all": "All {many}", "delete": "Delete", "edit": "Edit", "cancel": "Cancel", "empty": "Nothing yet.",
           "done": "Done.", "nav": "Main navigation", "lang": "en"},
    "tr": {"add": "{One} ekle", "save": "Kaydet", "saved": "{One} kaydedildi.", "search": "{Many} ara",
           "search_button": "Ara", "found": "{n} kayıt bulundu", "found_one": "1 kayıt bulundu",
           "none": "Kayıt bulunamadı.", "server": "Sunucu hatası, lütfen tekrar deneyin.",
           "recent": "Son eklenenler", "all": "Tüm kayıtlar", "delete": "Sil", "edit": "Düzenle",
           "cancel": "Vazgeç", "empty": "Henüz kayıt yok.", "done": "Tamam.", "nav": "Ana menü", "lang": "tr"},
}
RECENT_WORDS = ("recent", "latest", "newest", "last", "son")
# 11 Dec: the Master stores its state column as "durum" with Turkish values (app_model); an English page
# shows them in English
EN_NAMES = {"durum": "Status"}
EN_VALUES = {"aktif": "active", "tamamlandı": "done", "iade edildi": "returned", "iptal edildi": "cancelled",
             "ayrıldı": "left", "kaldırıldı": "removed", "kapatıldı": "closed", "onaylandı": "approved",
             "reddedildi": "rejected", "ödendi": "paid", "kargolandı": "shipped", "teslim edildi": "delivered",
             "arşivlendi": "archived", "yayınlandı": "published", "başladı": "started", "etkin": "active",
             "pasif": "inactive", "çözüldü": "resolved", "okundu": "read", "değişti": "changed",
             "işaretlendi": "checked", "işaret kaldırıldı": "unchecked", "kullanımda": "in use"}
HIDDEN_FIELDS = ("id", "user_id", "password", "password_hash", "token")


def _words(table: str, lang: str) -> Dict[str, str]:
    one = singular(table).replace("_", " ")
    many = table.replace("_", " ")
    return {"one": one, "One": humanize(one), "many": many, "Many": humanize(many)}


def _fill(template: str, words: Dict[str, str]) -> str:
    out = template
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
        if not table:
            continue
        if role in ("delete", "update", "link", "close", "state") or (method != "GET" and "{" in path):
            label = (t["delete"] if role == "delete" else t["edit"] if role == "update"
                     else humanize(ep.get("verb") or path.rstrip("/").split("/")[-1]))
            rows.setdefault(table, []).append({"method": method, "path": path, "label": label,
                                               "request": [f for f in src.get("request") or []
                                                           if isinstance(f, str)]})
    for table in model.tables:
        words = _words(table, lang)
        eps = [ep for ep in model.endpoints if ep.get("table") == table]
        lists = [ep for ep in eps if ep["method"] == "GET" and "{" not in ep["path"]]
        searches = [ep for ep in lists if raw.get((ep["method"], ep["path"]), {}).get("request")]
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
                          "path": ep["path"], "params": [f for f in raw[(ep["method"], ep["path"])]["request"]
                                                         if isinstance(f, str)],
                          "found": _fill(t["found"], words), "found_one": _fill(t["found_one"], words),
                          "none": _fill(t["none"], words)})
        shown = {v.get("list") for v in views if v["table"] == table} | {v["path"] for v in views if v["table"] == table}
        for ep in plain:
            if ep["path"] in shown:
                continue
            views.append({"id": f"list-{table}-{len(views)}", "kind": "list", "table": table, "path": ep["path"],
                          "title": _fill(t["recent"] if ep is recent else t["all"], words)})
    envelopes = {str(ep.get("path")): ep.get("envelope") for ep in contract.get("endpoints") or []
                 if isinstance(ep, dict) and ep.get("envelope")}
    return {"views": views, "rows": rows, "fields": fields_of, "types": _field_types(contract), "texts": t,
            "error_key": contract.get("error_key") or "error", "envelopes": envelopes,
            "names": EN_NAMES if lang == "en" else {}, "values": EN_VALUES if lang == "en" else {}}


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
  input { width: 100%; padding: 9px 10px; border: 1px solid #c5cbd6; border-radius: 6px; font-size: 1rem; }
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
  const s = String(name).replace(/_/g, " "); return s.charAt(0).toUpperCase() + s.slice(1);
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
async function call(method, path, body) {
  try {
    const opts = { method, headers: {} };
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    const res = await fetch(path, opts);
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    return { ok: res.ok, status: res.status, data };
  } catch (e) {
    return { ok: false, status: 0, data: null };
  }
}
function value(input) {
  const v = input.value.trim();
  const kind = APP.types[input.name] || "text";
  if (/int|real|float|num|dec/.test(kind) && v !== "" && !isNaN(Number(v))) return Number(v);
  return v;
}
function fill(path, id) { return path.replace(/\{[^}]+\}/, encodeURIComponent(id)); }

function renderRows(list, table, rows, reload) {
  list.innerHTML = "";
  const fields = APP.fields[table] || [];
  const main = fields.find(f => ["title", "name"].includes(f)) || fields[0];
  rows.forEach(row => {
    const li = el("li");
    const text = el("span");
    text.appendChild(el("strong", {}, row[main] !== undefined ? row[main] : (row.id !== undefined ? "#" + row.id : "")));
    fields.filter(f => f !== main && row[f] !== undefined && row[f] !== null && row[f] !== "")
      .forEach(f => text.appendChild(el("span", { class: "meta" }, label(f) + ": " + shown(row[f]))));
    li.appendChild(text);
    const actions = el("span");
    (APP.rows[table] || []).forEach(act => {
      const btn = el("button", { class: "small", type: "button" }, act.label);
      btn.addEventListener("click", async () => {
        if (act.method === "PUT" || act.method === "PATCH") { editRow(li, table, row, act, reload); return; }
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
function editRow(li, table, row, act, reload) {
  const form = el("form");
  const inputs = (act.request.length ? act.request : (APP.fields[table] || [])).map(f => {
    const input = el("input", { name: f, "aria-label": label(f) });
    input.value = row[f] !== undefined && row[f] !== null ? row[f] : "";
    form.appendChild(input);
    return input;
  });
  const save = el("button", { type: "submit" }, T.save);
  const msg = el("div", { class: "msg" });
  form.appendChild(save); form.appendChild(msg);
  form.addEventListener("submit", async ev => {
    ev.preventDefault();
    const body = {}; inputs.forEach(i => body[i.name] = value(i));
    const r = await call(act.method, fill(act.path, row.id), body);
    if (!r.ok) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); return; }
    reload();
  });
  li.innerHTML = ""; li.appendChild(form);
}

async function loadList(path, table, list, msg) {
  const r = await call("GET", path);
  if (!r.ok) { if (msg) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); } return []; }
  const rows = rowsOf(r.data, path);
  renderRows(list, table, rows, () => loadList(path, table, list, msg));
  if (!rows.length) list.appendChild(el("li", { class: "meta" }, T.empty));
  return rows;
}

function viewAdd(v, box) {
  const form = el("form", { id: v.id + "-form" });
  const inputs = v.fields.map(f => {
    form.appendChild(el("label", { for: v.id + "-" + f }, label(f)));
    const input = el("input", { id: v.id + "-" + f, name: f });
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
    const body = {}; inputs.forEach(i => body[i.name] = value(i));
    const r = await call("POST", v.path, body);
    if (!r.ok) { msg.className = "msg err"; msg.textContent = errorText(r.status, r.data); return; }
    msg.className = "msg ok"; msg.textContent = v.saved;
    inputs.forEach(i => i.value = "");
    if (inputs[0]) inputs[0].focus();
    if (list) loadList(v.list, v.table, list);
  });
}
function viewSearch(v, box) {
  const form = el("form", { id: v.id + "-form" });
  const inputs = v.params.map(p => {
    form.appendChild(el("label", { for: v.id + "-" + p }, label(p)));
    const input = el("input", { id: v.id + "-" + p, name: p, type: "search" });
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
    renderRows(list, v.table, rows, run);
    msg.className = "msg ok";
    msg.textContent = rows.length === 0 ? v.none : rows.length === 1 ? v.found_one : v.found.replace("{n}", rows.length);
  }
  form.addEventListener("submit", ev => { ev.preventDefault(); run(); });
}
function viewList(v, box) {
  const list = el("ul", { class: "rows" });
  const msg = el("div", { class: "msg" });
  box.appendChild(msg); box.appendChild(list);
  loadList(v.path, v.table, list, msg);
}

function show() {
  const id = (location.hash || "").replace("#", "") || (APP.views[0] && APP.views[0].id);
  const v = APP.views.find(x => x.id === id) || APP.views[0];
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
  ({ add: viewAdd, search: viewSearch, list: viewList })[v.kind](v, box);
}
const nav = document.getElementById("nav");
nav.setAttribute("aria-label", T.nav);
APP.views.forEach(v => {
  const a = el("a", { href: "#" + v.id }, v.title);
  a.dataset.view = v.id;
  nav.appendChild(a);
});
window.addEventListener("hashchange", show);
show();
</script>
</body>
</html>
"""

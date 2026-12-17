"""
S5 (Eren Görkem Çolak): smoke test of the generated application.

After a run, the Master starts the generated FastAPI backend in a separate Python process (on a
temporary copy of the workspace, through FastAPI's TestClient, no open port) and calls /health and
every endpoint of the shared contract. The result says whether the delivered app really answers,
not only whether the agents returned files.

S5 (29 Nov): the calls follow a real user: register, log in (the token is sent as Authorization: Bearer
afterwards), create, list, then routes with ids. Sample bodies use the contract's field types. Failures:
5xx, a route that was never written, register/login that do not work or return no token, a token the
backend rejects (401/403), a POST/PUT with the contract's own fields rejected with 422, and GET / not
serving the page when the run produced one.

S5 (4 Dec): two users and real ids. The library run passed 9/9 while a second user saw an empty book list
and could not borrow a book someone else had added. With the application model (app_model) the smoke test
now also checks what a real user needs:
- a record the user added is in the list (and the list rows carry their id, the page's buttons need it);
- a shared list (books) shows the other user's records, a private one (loans) never does;
- the second user can borrow / join a thing the first one added (real ids, not /books/1);
- return / cancel / complete really change the record (not a new row, not nothing);
- the routes with ids are called with the ids the app returned.
Each failed check names the endpoint it belongs to (and the related ones in "routes"), so the Master can
replace exactly those endpoints.

This executes model-written code on the Master machine, so it is opt-in: MASTER_SMOKE_TEST=true.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from src.master.app_model import build_app_model, route_key

DEFAULT_TIMEOUT = 40.0

# Runs inside the child process: imports the backend, calls the endpoints, prints one JSON line.
_RUNNER = r'''
import importlib.util, json, re, sqlite3, sys
from pathlib import Path


def _arg_text(value):
    """An argument passed as @file (11 Dec: a long contract went over Windows' command-line limit)."""
    return Path(value[1:]).read_text(encoding="utf-8") if value.startswith("@") else value


class _Named:
    """An answer whose keys are the contract's (due_date) when the backend used the document's ("dueDate")."""

    def __init__(self, resp, names):
        self.resp, self.status_code, self.text, self.headers = resp, resp.status_code, resp.text, resp.headers
        self.back, self.snake = {v: k for k, v in names.items()}, names

    def json(self):
        def turn(value):
            if isinstance(value, list):
                return [turn(x) for x in value]
            if not isinstance(value, dict):
                return value
            # the contract's own spelling in an answer is wrong: the document writes "dueDate"
            return {self.back.get(k, k + " (belgede: " + self.snake[k] + ")" if k in self.snake else k): turn(v)
                    for k, v in value.items()}
        return turn(self.resp.json())


class own_names_client:
    """Sends and reads the document's field names; the rest of this script uses the contract's."""

    def __init__(self, client, names):
        self.client, self.names = client, names

    def request(self, method, url, json=None, headers=None, **more):
        if isinstance(json, dict):
            json = {self.names.get(k, k): v for k, v in json.items()}
        if "?" in url:
            path, query = url.split("?", 1)
            url = path + "?" + "&".join(self.names.get(p.split("=")[0], p.split("=")[0]) + p[len(p.split("=")[0]):]
                                        for p in query.split("&"))
        return _Named(self.client.request(method, url, json=json, headers=headers, **more), self.names)

    def get(self, url, **more):
        return self.request("GET", url, **more)

    def post(self, url, **more):
        return self.request("POST", url, **more)


result = {"checks": [], "error": None, "schema_applied": None, "schema_tables_missing": []}
try:
    from fastapi.testclient import TestClient
    spec = importlib.util.spec_from_file_location("generated_backend", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    contract = json.loads(_arg_text(sys.argv[2]))
    OWN = (contract.get("names") if isinstance(contract, dict) else None) or {}  # {"due_date": "dueDate"}
    client = TestClient(module.app) if not OWN else own_names_client(TestClient(module.app), OWN)
    if isinstance(contract, list):  # older callers passed only the endpoint list
        contract = {"endpoints": contract}
    endpoints = [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)]
    schema_arg = sys.argv[3] if len(sys.argv) > 3 else ""
    has_page = len(sys.argv) > 4 and sys.argv[4] == "1"
    app_text = _arg_text(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[5] else ""
    app = json.loads(app_text) if app_text else {"tables": {}, "endpoints": []}
    tables = app.get("tables") or {}
    flow = {"registered": None, "logged_in": None, "token": False}
    SPEC = bool(contract.get("spec"))  # 11 Dec: a written specification's statuses, shapes and errors are checked
    ERROR_KEY = contract.get("error_key") or "error"

    def said(ep, kind):
        """The document's error case of this kind for the endpoint: {"status", "message", "limit"?} or None."""
        main = (tables.get(info(ep).get("table")) or {}).get("main")
        return next((m for m in ep.get("messages") or [] if isinstance(m, dict) and m.get("kind") == kind
                     and (kind not in ("empty", "too_long") or not m.get("fields") or main in m["fields"])), None)

    def message_problem(resp, case):
        """The error body does not carry the document's message (the instructor's tests compare it)."""
        if not case or not case.get("message"):
            return None
        try:
            got = resp.json()
        except Exception:
            got = None
        text = got.get(ERROR_KEY) if isinstance(got, dict) else None
        if text is None and isinstance(got, dict):
            text = got.get("detail")
        if str(text or "").strip() != case["message"]:
            return f"hata mesajı belgedeki gibi değil: {str(text)[:80]!r} (belge: {case['message']!r})"
        return None

    # 12 Dec: the value rules the requirement states ("Rating must be between 1 and 5"), per table
    RULES = {}
    for rule in contract.get("checks") or []:
        RULES.setdefault(rule.get("table"), []).append(rule)
    from datetime import date, timedelta

    def fit(table, body):
        """The sample body moved inside the document's rules, so a valid request really is valid."""
        body = dict(body)
        for rule in RULES.get(table) or []:
            name, kind = rule["field"], rule["kind"]
            if name not in body:
                continue
            value = body[name]
            if kind == "range":
                low, high = rule.get("min"), rule.get("max")
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                if low is not None and (value < low or (rule.get("above") and value == low)):
                    value = low + 1 if rule.get("above") else low
                if high is not None and value > high:
                    value = high
                body[name] = value
            elif kind == "one_of":
                body[name] = rule["values"][0]
            elif kind == "max_length":
                body[name] = str(value)[:rule["max"]]
            elif kind == "min_length":
                body[name] = str(value).ljust(rule["min"], "x")
            elif kind == "digits":
                body[name] = str(5321000000 + len(result["checks"]))[-rule["count"]:].rjust(rule["count"], "5")
            elif kind == "length":
                body[name] = str(value)[:rule["count"]].ljust(rule["count"], "x")
            elif kind in ("date", "not_past"):
                body[name] = (date.today() + timedelta(days=7)).isoformat()
            elif kind == "email" and "@" not in str(value):
                body[name] = "smoke@example.com"
        for rule in RULES.get(table) or []:
            if rule["kind"] == "after" and rule["field"] in body:
                if "time" in rule["field"] or "saat" in rule["field"]:
                    body[rule["than"]], body[rule["field"]] = "10:00", "11:00"
                else:
                    body[rule["than"]] = (date.today() + timedelta(days=7)).isoformat()
                    body[rule["field"]] = (date.today() + timedelta(days=9)).isoformat()
        return body

    def broken(rule, body):
        """A value that breaks the rule, or None when the sample cannot show it."""
        kind = rule["kind"]
        if kind == "range":
            if rule.get("max") is not None:
                return rule["max"] + 1
            return rule["min"] if rule.get("above") else rule["min"] - 1
        if kind == "max_length":
            return "x" * (rule["max"] + 1)
        if kind == "min_length":
            return "x" * (rule["min"] - 1) if rule["min"] > 1 else None
        if kind in ("digits", "length"):
            return "1" * (rule["count"] + 1)
        return {"required": "   ", "unique": body.get(rule["field"]), "one_of": "smoke-wrong-value", "email": "smoke-not-an-email", "date": "smoke-not-a-date",
                "not_past": "2001-01-01", "after": "09:00" if "time" in rule["field"] or "saat" in rule["field"]
                else date.today().isoformat()}.get(kind)

    def rkey(method, path):
        parts = ["{}" if p.startswith(("{", ":")) else p.lower() for p in str(path or "").strip().strip("/").split("/") if p]
        return str(method or "GET").upper(), "/" + "/".join(parts)

    roles = {rkey(ep["method"], ep["path"]): ep for ep in app.get("endpoints") or []}

    # Field types from the contract's entities, so the sample body is what the backend's model accepts
    types = {}
    for entity in contract.get("entities") or []:
        for field in (entity or {}).get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                types[str(field["name"]).lower()] = str(field.get("type") or "").lower()
            elif isinstance(field, str):
                types.setdefault(field.lower(), "")
    USER = {"username": "smoke_user", "password": "Smoke-pass-1", "email": "smoke@example.com",
            "name": "Smoke User", "full_name": "Smoke User"}
    USER_B = {"username": "smoke_user_b", "password": "Smoke-pass-2"}

    SIGN = contract.get("auth") or {}
    PASSWORD = str(SIGN.get("password") or "password")  # a Turkish document says "parola"

    def secrets_of(names, value):
        """The password and, when the form asks for it twice, its repetition."""
        return {f: value for f in list(names or []) + [PASSWORD] if f == PASSWORD or (
            PASSWORD in f.lower() and f != PASSWORD)}

    def sample(field):
        name = field.lower()
        kind = types.get(name, "")
        if name in USER:
            return USER[name]
        if "email" in name or "posta" in name:
            return "smoke@example.com"
        if kind in ("text", "") and (name in ("time", "saat") or name.endswith("_time")):
            return "10:00"
        if kind in ("integer", "int") or name == "id" or name.endswith("_id") or name in (
                "quantity", "year", "age", "count", "capacity", "seats", "stock"):
            return 1
        if kind in ("real", "float", "decimal", "numeric", "number", "double") or name in (
                "price", "amount", "total", "cost", "rating"):
            return 1.5
        if kind in ("boolean", "bool") or name in ("completed", "done", "is_active", "available"):
            return False
        if kind in ("datetime", "timestamp") or name.endswith("_at"):
            return "2026-12-01T10:00:00"
        if kind == "date" or "date" in name or name == "tarih" or name.endswith("_tarihi"):
            return "2026-12-01"
        if kind in ("text", "varchar", "string", "str", "char"):
            return "smoke " + name  # a known text field is never guessed as a list ('species', 'notes')
        if kind in ("list", "array", "json") or (not kind and name.endswith("s") and name not in (
                "address", "status", "password", "username", "notes", "species", "class", "series")):
            return ["smoke"] if SPEC else [1]
        return "smoke " + name

    SIGN_UP, SIGN_IN = (app.get("auth_paths") or ["/register", "/login"])[:2]

    def role(path):
        last = path.rstrip("/").rsplit("/", 1)[-1].lower()
        if SPEC:  # the document's own addresses (/api/auth/signup)
            at = path.rstrip("/")
            return ("register" if at == SIGN_UP else "login" if at == SIGN_IN else "logout" if last in (
                "logout", "log-out", "signout", "sign-out") else "")
        if last in ("register", "signup", "sign-up"):
            return "register"
        if last in ("login", "signin", "sign-in", "token"):
            return "login"
        return ""

    def has_param(path):
        return any(part.startswith(("{", ":")) for part in path.split("/"))

    def info(ep):
        return roles.get(rkey(ep.get("method"), ep.get("path"))) or {}

    def is_link_table(table):
        return bool((tables.get(table) or {}).get("links"))

    # Real user flow: register, log in (token), create, list, then routes with ids, deletes last
    def order(ep):
        method, path = str(ep.get("method") or "").upper(), str(ep.get("path") or "")
        r = role(path)
        if r == "register":
            return 0
        if r == "login":
            return 1
        i = info(ep)
        kind, table = i.get("role"), i.get("table")
        if r == "logout":
            return 10
        if kind:
            link_side = is_link_table(table)
            return {"create": 4 if link_side else 2, "list": 6 if link_side else 3, "search": 3, "get": 4,
                    "update": 4, "link": 5, "mine": 6, "nested": 6, "by_user": 6, "me": 3, "summary": 3,
                    "state": 7, "bump": 5, "toggle": 5, "tally": 5, "random": 4, "close": 7, "close_via": 7, "delete": 9, "unlink": 8}.get(kind, 7)
        if method == "DELETE":
            return 9
        if has_param(path):
            return 7 if method != "GET" else 8
        return 2 if method in ("POST", "PUT", "PATCH") else 3

    def depth(table, seen=()):  # the enrollment is deleted before its course, the course before its teacher
        targets = [t for t in ((tables.get(table) or {}).get("links") or {}).values() if t != table and t not in seen]
        return 1 + max([depth(t, (*seen, table)) for t in targets], default=0) if table in tables else 0

    plan = [{"method": "GET", "path": "/health"}] + sorted(
        endpoints, key=lambda e: (order(e), -depth(info(e).get("table")) if order(e) == 9 else 0))
    if has_page:
        plan.append({"method": "GET", "path": "/", "page": True})

    tokens = {"A": None, "B": None}
    created = {}  # table -> {"id", "actor", "main": (field, value)}

    def headers_for(actor):
        token = tokens.get(actor)
        return {"Authorization": "Bearer " + token} if token else {}

    def rows_of(data):
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return next((v for v in data.values() if isinstance(v, list)), None)
        return None

    def body_json(resp):
        try:
            return resp.json()
        except Exception:
            return None

    def find_token(data):
        if not isinstance(data, dict):
            return None
        if data.get("token") or data.get("access_token"):
            return str(data.get("token") or data.get("access_token"))
        for key, value in data.items():
            if isinstance(value, str) and "token" in key.lower() and "type" not in key.lower() and value:
                return value
            found = find_token(value)
            if found:
                return found
        return None

    def contains(rows, rec):
        if not isinstance(rows, list):
            return None
        for row in rows:
            if isinstance(row, dict):
                if rec.get("id") is not None and row.get("id") == rec["id"]:
                    return True
                field, value = rec.get("main") or (None, None)
                if rec.get("id") is None and field and row.get(field) == value:
                    return True
        return False

    def find_row(rows, row_id):
        for row in rows or []:
            if isinstance(row, dict) and row.get("id") == row_id:
                return row
        return None

    def list_endpoint(table):
        for ep in endpoints:
            i = info(ep)
            if i.get("table") == table and i.get("role") in ("list", "mine") and not has_param(ep["path"]):
                return ep
        return None

    def snapshot(table, actor, row_id):
        ep = list_endpoint(table)
        if ep is None or row_id is None:
            return None
        try:
            resp = client.get(ep["path"], headers=headers_for(actor))
            return find_row(rows_of(body_json(resp)) or [], row_id) if resp.status_code < 300 else None
        except Exception:
            return None

    ROLES = contract.get("roles") or {}
    ADMIN_PATHS = {(str(x["method"]).upper(), str(x["path"])): x for x in ROLES.get("only") or []}

    def with_role(body, name):
        return dict(body, **{ROLES["field"]: ROLES[name]}) if ROLES.get("assign") == "sent" and ROLES["field"] in {
            str(k).lower() for k in body} else body

    def fill(path, first_id):
        out, used = [], False
        for part in path.split("/"):
            if part.startswith(("{", ":")):
                out.append(str(first_id) if (first_id is not None and not used) else "1")
                used = True
            else:
                out.append(part)
        return "/".join(out)

    def record(ep, code, ok, error=None, note=None, kind=None, routes=None):
        entry = {"method": str(ep.get("method") or "GET").upper(), "path": str(ep.get("path") or "/"),
                 "status_code": code, "ok": ok, "error": error, "note": note}
        if kind:
            entry["kind"] = kind
        if routes:
            entry["routes"] = routes
        result["checks"].append(entry)

    two_users = False
    signed_in_with = None
    for ep in plan:
        method, path = str(ep.get("method") or "GET").upper(), str(ep.get("path") or "/")
        r = role(path)
        param = has_param(path)
        i = info(ep)
        kind, table = i.get("role"), i.get("table")
        actor, row_id, link_table = "A", None, i.get("link")
        target_rec = created.get(table) if table else None
        # which record the call is about and who does it
        if kind in ("get", "update", "delete", "state", "nested", "bump", "toggle", "tally") and target_rec:
            row_id, actor = target_rec["id"], target_rec["actor"]
        elif kind == "link" and target_rec:
            row_id = target_rec["id"]
            shared = (tables.get(table) or {}).get("visibility") == "shared"
            actor = "B" if (two_users and shared and target_rec["actor"] == "A") else target_rec["actor"]
        elif kind == "close" and target_rec:
            row_id, actor = target_rec["id"], target_rec["actor"]
        elif kind in ("close_via", "unlink") and target_rec:
            row_id = target_rec["id"]
            actor = (created.get(link_table) or {}).get("actor") or "A"
        elif kind in ("list", "mine", "search") and target_rec:
            actor = target_rec["actor"]  # the user who added the record lists it first
        if (method, path) in ADMIN_PATHS:
            actor = "A"  # the admin
        url = fill(path, row_id) if param else path
        body = {f: sample(f) for f in ep.get("request") or []}
        target_table = link_table if kind == "link" else table
        if kind in ("create", "link", "update") and RULES.get(target_table):
            body = fit(target_table, body)
        if kind == "tally" and target_rec:  # a vote needs one of the record's own options
            own = (target_rec.get("row") or {}).get(i.get("choices"))
            if isinstance(own, list) and own:
                body[i.get("by")] = own[0]
        if r in ("register", "login"):
            if SPEC:
                body = dict(fit("users", body), **secrets_of(ep.get("request"), USER["password"]))
            else:
                body = dict(body, username=USER["username"], password=USER["password"])
            body = with_role(body, "name")
        if kind == "create" and table and is_link_table(table):
            # POST /loans {book_id}: the record of the thing that was added before, by the other user
            for fk, target in (tables[table].get("links") or {}).items():
                rec = created.get(target)
                if rec and fk in body:
                    body[fk] = rec["id"]
                    shared = (tables.get(target) or {}).get("visibility") == "shared"
                    actor = "B" if (two_users and shared and rec["actor"] == "A") else rec["actor"]
        if kind == "search" and table and created.get(table) and created[table].get("main") and ep.get("request"):
            from urllib.parse import urlencode
            asked = next((f for f in ep["request"] if f.lower() in ("q", "query", "search", "keyword", "keywords", "term", "text")),
                         ep["request"][0])
            url = path + "?" + urlencode({asked: created[table]["main"][1]})
        before = snapshot(link_table if kind == "close_via" else table, actor, row_id if kind != "close_via"
                          else (created.get(link_table) or {}).get("id")) if kind in ("close", "close_via", "state") else None
        headers = headers_for(actor)
        error, note, ok, resp, detail = None, None, True, None, ""
        try:
            if method == "GET":
                resp = client.get(url, headers=headers)
            else:
                resp = client.request(method, url, json=body, headers=headers)
            code = resp.status_code
            detail = resp.text[:160]
        except Exception as exc:
            code = 500
            error = type(exc).__name__ + ": " + str(exc)[:160]
        data = body_json(resp) if resp is not None else None
        wrap = ep.get("wrap") or {}
        if code < 300 and wrap and method != "DELETE":  # {"success": true, "data": {...}}
            if isinstance(data, dict) and isinstance(data.get(wrap.get("key")), dict):
                data = data[wrap["key"]]
            elif r not in ("register", "login"):
                ok, error = False, 'yanıt belgedeki gibi {"' + str(wrap.get("key")) + '": {...}} içinde değil: ' + detail[:80]
        real_id = row_id is not None
        if code >= 500:
            ok = False
            error = error or ("sunucu hatası " + detail)
            if r == "register":
                flow["registered"] = False
            elif r == "login":
                flow["logged_in"] = False
        elif ep.get("page"):
            ctype = resp.headers.get("content-type", "") if resp is not None else ""
            if code != 200 or "html" not in ctype:
                ok, error = False, "sayfa sunulmuyor (GET / " + str(code) + ")"
        elif code in (404, 405) and not param:
            ok, error = False, "uç nokta yok"
        elif r == "register":
            flow["registered"] = code < 300 or code == 409
            if not flow["registered"]:
                ok, error = False, "kayıt olunamadı: " + detail
        elif r == "login":
            flow["logged_in"] = code < 300
            if code < 300:
                token = find_token(data)
                tokens["A"] = token
                signed_in_with = (path, dict(body))
                flow["token"] = bool(token)
                if not token:
                    ok, error = False, "giriş token dönmedi"
                else:  # the second user, for the shared / private checks
                    try:
                        sign_up = next((e for e in endpoints if role(str(e.get("path"))) == "register"), None)
                        if SPEC:  # the document's fields: another email / username, the rest as for the first user
                            def second_user(e):
                                asked = (e or {}).get("request") or []
                                return with_role(dict({f: "b" + str(v) for f, v in fit("users", {
                                    f: sample(f) for f in asked}).items()}, **secrets_of(asked, USER["password"])), "other")
                            client.post(SIGN_UP, json=second_user(sign_up))
                            second = client.post(path, json=second_user(ep))
                        else:
                            client.post(path.replace("login", "register") if "login" in path else "/register",
                                        json=dict(USER_B))
                            second = client.post(path, json=dict(USER_B))
                        tokens["B"] = find_token(body_json(second)) if second.status_code < 300 else None
                    except Exception:
                        tokens["B"] = None
                    two_users = bool(tokens["B"]) and tokens["B"] != tokens["A"]
                    result["second_user"] = two_users
                    if ROLES.get("assign") == "seed":  # the document's admin account does what only the admin may do
                        own = dict(body, **secrets_of(ep.get("request"), ROLES["seed"]["password"]))
                        for f in own:
                            if str(own[f]) == str(body.get(f)) and own[f] != ROLES["seed"]["password"]:
                                own[f] = ROLES["seed"]["identity"]
                        if not SPEC:
                            own = {"username": ROLES["seed"]["identity"], "password": ROLES["seed"]["password"]}
                        chief = client.post(path, json=own)
                        if find_token(body_json(chief)):
                            tokens["A"] = find_token(body_json(chief))
                        else:
                            ok, error = False, "belgedeki yönetici hesabıyla giriş yapılamadı: " + chief.text[:100]
            else:
                ok, error = False, "giriş yapılamadı: " + detail
        elif code in (401, 403) and tokens.get(actor):
            ok, error = False, ("giriş token'ı kabul edilmedi" if code == 401 or not real_id
                                else "kayıt sahibi / yetkili kullanıcı bu işlemi yapamadı (403)")
            if kind == "link" and actor == "B":
                error = "başka kullanıcının eklediği kayıt üzerinde işlem yapılamıyor (" + str(code) + ")"
        elif code == 422:
            if method in ("POST", "PUT", "PATCH"):
                ok, error = False, "sözleşmedeki alanlarla gönderilen istek reddedildi (422): " + detail
            else:
                note = "422 (zorunlu sorgu parametresi bekliyor olabilir)"
        elif code == 409 and kind == "delete" and any(g["kind"] == "in_use" and g["target"] == table
                                                      for g in contract.get("guards") or []):
            note = "kullanımdaki kayıt silinmedi (kural)"  # a free record is deleted in the rules' own check below
        elif real_id and code in (404, 409) and kind in ("link", "get", "update", "state", "bump", "toggle", "tally", "close", "close_via",
                                                          "nested", "delete", "unlink"):
            ok = False
            if kind == "link" and actor == "B":
                error = "başka kullanıcının eklediği kayıt üzerinde işlem yapılamıyor (" + str(code) + "): " + detail
            else:
                error = "gerçek kayıt id'siyle " + str(code) + " döndü: " + detail
        if SPEC and ok and code < 300 and not ep.get("page"):
            want = ep.get("status")
            env = ep.get("envelope")
            if isinstance(want, int) and method != "GET" and code != want:
                ok, error = False, "belge " + str(want) + " durum kodu istiyor, " + str(code) + " döndü"
            elif ep.get("shape") == "list" and method == "GET" and not isinstance(data, list):
                ok, error = False, "yanıt belgedeki gibi bir liste değil: " + detail[:80]
            elif kind == "random" and not (isinstance(data, dict) and "id" in data):
                ok, error = False, "tek bir rastgele kayıt bekleniyordu, gelen: " + detail[:80]
            elif kind == "create" and isinstance(data, dict) and any(
                    f in data and data[f] is None and re.search("total|toplam|tutar", f) for f in ep.get("example") or {}):
                ok, error = False, "hesaplanan toplam boş: " + detail[:80]
            elif ep.get("children") and (not isinstance(data, dict) or any(not isinstance(data.get(k), list) for k in ep["children"])):
                ok, error = False, "yanıtta alt kayıtlar yok (" + ", ".join(ep["children"]) + "): " + detail[:80]
            elif (isinstance(data, dict) and isinstance(ep.get("example"), dict) and "id" in ep["example"] and "id" in data
                    and any(k not in data for k in ep["example"])):
                ok, error = False, ("yanıtta belgedeki alan yok: " + ", ".join(k for k in ep["example"] if k not in data)
                                    + " (gelen: " + detail[:80] + ")")
            elif ep.get("groups"):
                if not isinstance(data, list) or any(not isinstance(x, dict) or not set(ep["stats"]) <= set(x) for x in data):
                    ok, error = False, "gruplu özet belgedeki gibi değil: " + detail[:80]
            elif ep.get("stats") and not (isinstance(data, dict) and all(
                    isinstance(data.get(k), (int, float, dict)) for k in ep["stats"])):
                ok, error = False, "özet sayıları eksik (" + ", ".join(ep["stats"]) + " bekleniyordu): " + detail[:80]
            elif env and method == "GET" and not (
                    isinstance(data, dict) and isinstance(data.get(env.get("list")), list)
                    and (not env.get("count") or isinstance(data.get(env["count"]), int))):
                ok = False
                error = ("yanıt belgedeki biçimde değil: {" + ('"' + env["count"] + '": n, ' if env.get("count") else "")
                         + '"' + str(env.get("list")) + '": [...]} bekleniyordu, gelen: ' + detail[:80])
            elif env and env.get("sums") and any(not isinstance(data.get(k), (int, float)) for k in env["sums"]):
                ok, error = False, "toplam yok (" + ", ".join(env["sums"]) + "): " + detail[:80]
        elif SPEC and code == 400 and not r and method in ("POST", "PUT", "PATCH") and not param:
            ok, error = False, "belgedeki alanlarla gönderilen geçerli istek 400 ile reddedildi: " + detail
        record(ep, code, ok, error, note)

        if SPEC and ok and code < 300 and kind == "create" and method == "POST" and not param:
            errs = ep.get("errors") or []
            main_field = (tables.get(table) or {}).get("main")
            if 409 in errs:  # the document: adding the same thing again is a conflict
                try:
                    dup = client.request(method, url, json=body, headers=headers)
                    if dup.status_code < 300:
                        record(ep, dup.status_code, False, "aynı kayıt ikinci kez eklenebiliyor (belge 409 istiyor)",
                               kind="behavior", routes=[[method, path]])
                    elif dup.status_code < 500 and message_problem(dup, said(ep, "duplicate")):
                        record(ep, dup.status_code, False, "aynı kayıt: " + message_problem(dup, said(ep, "duplicate")),
                               kind="behavior", routes=[[method, path]])
                    elif dup.status_code >= 500:
                        record(ep, dup.status_code, False, "aynı kaydı tekrar ekleme sunucu hatası verdi: "
                               + dup.text[:120], kind="behavior", routes=[[method, path]])
                except Exception:
                    pass
                if contract.get("ignore_case") and main_field and isinstance(body.get(main_field), str):
                    try:  # 15 Dec: the instructor's AC-3: "Clean Code" is saved, then "clean code" must be refused
                        title = "Case Check " + str(len(result["checks"]))
                        first = client.request(method, url, json=dict(body, **{main_field: title}), headers=headers)
                        other = client.request(method, url, json=dict(body, **{main_field: title.lower()}), headers=headers) if first.status_code < 300 else first
                        if other.status_code < 300:
                            record(ep, other.status_code, False, "aynı kayıt büyük/küçük harf farkıyla ikinci kez eklenebiliyor (belge 409 istiyor)",
                                   kind="behavior", routes=[[method, path]])
                        elif other.status_code >= 500:
                            record(ep, other.status_code, False, "büyük/küçük harf farklı aynı kayıt sunucu hatası verdi: " + other.text[:120],
                                   kind="behavior", routes=[[method, path]])
                    except Exception:
                        pass
            told = [m for m in ep.get("messages") or [] if m.get("status") in (400, 422)]
            asks_for_main = said(ep, "empty") or not told or any(
                c["table"] == table and c["field"] == main_field and c["kind"] == "required" for c in contract.get("checks") or [])
            if 400 in errs and main_field and main_field in body and asks_for_main:  # the document: an empty value is rejected
                try:
                    bad = client.request(method, url, json=dict(body, **{main_field: "   "}), headers=headers)
                    if bad.status_code < 300:
                        record(ep, bad.status_code, False, "boş " + main_field + " kabul edildi (belge 400 istiyor)",
                               kind="behavior", routes=[[method, path]])
                    elif bad.status_code < 500 and message_problem(bad, said(ep, "empty")):
                        record(ep, bad.status_code, False, "boş " + main_field + ": " + message_problem(bad, said(ep, "empty")),
                               kind="behavior", routes=[[method, path]])
                    elif bad.status_code >= 500:
                        record(ep, bad.status_code, False, "boş " + main_field + " sunucu hatası verdi: "
                               + bad.text[:120], kind="behavior", routes=[[method, path]])
                except Exception:
                    pass
            too_long = said(ep, "too_long")
            if too_long and too_long.get("limit") and main_field and main_field in body:  # "max 200 characters"
                try:
                    long = client.request(method, url, json=dict(body, **{main_field: "x" * (int(too_long["limit"]) + 1)}),
                                          headers=headers)
                    if long.status_code < 300 or long.status_code >= 500:
                        record(ep, long.status_code, False, f"{int(too_long['limit']) + 1} karakterlik {main_field} "
                               f"{'kabul edildi' if long.status_code < 300 else 'sunucu hatası verdi'} (belge "
                               f"{too_long.get('status', 400)} istiyor)", kind="behavior", routes=[[method, path]])
                    elif message_problem(long, too_long):
                        record(ep, long.status_code, False, "uzun " + main_field + ": " + message_problem(long, too_long),
                               kind="behavior", routes=[[method, path]])
                except Exception:
                    pass
        # 12 Dec: the document's sign-in errors: the same user twice, a wrong password, a call without a token
        if SPEC and ok and code < 300 and r in ("register", "login"):
            try:
                if r == "register":
                    bad, case = client.post(path, json=body), said(ep, "duplicate")
                    what, want_code = "aynı kullanıcı ikinci kez kaydolabiliyor", 409
                else:
                    bad = client.post(path, json=dict(body, **{PASSWORD: "smoke-wrong-pass"}))
                    case = next((m for m in ep.get("messages") or [] if m.get("status") == 401), None)
                    what, want_code = "yanlış parolayla giriş yapılabiliyor", 401
                want_code = (case or {}).get("status") or want_code
                if bad.status_code < 300 or (case and bad.status_code != want_code):
                    record(ep, bad.status_code, False, (what if bad.status_code < 300 else "hata durumu " + str(bad.status_code))
                           + " (" + str(want_code) + " bekleniyordu)", kind="behavior", routes=[[method, path]])
                elif message_problem(bad, case):
                    record(ep, bad.status_code, False, message_problem(bad, case), kind="behavior", routes=[[method, path]])
            except Exception:
                pass
        # 12 Dec: the document says who may call it: 401 without a token, or "no login needed"
        if SPEC and ok and code < 300 and not r and tokens.get("A") and not ep.get("page") and (
                ep.get("public") or 401 in (ep.get("errors") or [])):
            try:
                bare = client.request(method, url, json=body if method in ("POST", "PUT", "PATCH") else None)
                case = next((m for m in ep.get("messages") or [] if m.get("status") == 401), None)
                if ep.get("public") and bare.status_code >= 300:
                    record(ep, bare.status_code, False, "belgeye göre herkese açık ama girişsiz " + str(bare.status_code)
                           + " döndü", kind="behavior", routes=[[method, path]])
                elif not ep.get("public") and bare.status_code != 401:
                    record(ep, bare.status_code, False, "girişsiz istek reddedilmiyor (belge 401 istiyor, gelen "
                           + str(bare.status_code) + ")", kind="behavior", routes=[[method, path]])
                elif case and message_problem(bare, case):
                    record(ep, bare.status_code, False, "girişsiz: " + message_problem(bare, case), kind="behavior",
                           routes=[[method, path]])
            except Exception:
                pass
        if ok and code < 300 and (method, path) in ADMIN_PATHS and tokens.get("B") and method != "DELETE":
            try:  # "only admins can add books": another user's call is refused
                bad = client.request(method, url, json=body if method != "GET" else None, headers=headers_for("B"))
                if bad.status_code != ROLES["status"]:
                    record(ep, bad.status_code, False, "yalnızca " + ROLES["name"] + " yapabilmeli, başka kullanıcıya "
                           + str(bad.status_code) + " döndü (403 bekleniyordu)", kind="behavior", routes=[[method, path]])
            except Exception:
                pass
        # 12 Dec: every value rule is tried once: the broken value must be refused, with the document's message
        if SPEC and ok and code < 300 and kind == "link" and method == "POST":
            flow.setdefault("under", []).append([link_table, str(row_id)])
        if SPEC and ok and code < 300 and kind == "nested" and [link_table, str(row_id)] in flow.get("under", []) and (
                data == [] or (isinstance(data, dict) and data.get((ep.get("envelope") or {}).get("list")) == [])):
            record(ep, code, False, "az önce eklenen kayıt bu listede yok", kind="behavior", routes=[[method, path]])
        if SPEC and ok and code < 300 and kind == "tally" and real_id:
            counts = (data or {}).get(i.get("field")) if isinstance(data, dict) else None
            if not (isinstance(counts, list) and sum(x for x in counts if isinstance(x, int)) >= 1):
                record(ep, code, False, "seçim sayılmıyor: " + str(i.get("field")), kind="behavior", routes=[[method, path]])
            try:
                bad = client.request(method, url, json={i.get("by"): "__none__"}, headers=headers)
                if bad.status_code < 300:
                    record(ep, bad.status_code, False, "listede olmayan seçim kabul edildi", kind="behavior", routes=[[method, path]])
            except Exception:
                pass
        if SPEC and ok and code < 300 and kind == "bump" and isinstance(data, dict) and real_id:
            try:  # "adds one like": the number of the record really changes
                field, again = info(ep).get("field"), body_json(client.request(method, url, headers=headers))
                if not (isinstance(again, dict) and again.get(field) == (data.get(field) or 0) + info(ep).get("step", 1)):
                    record(ep, code, False, "sayaç artmıyor: " + str(field), kind="behavior", routes=[[method, path]])
            except Exception:
                pass
        if ok and code < 300 and ((kind in ("create", "link") and method == "POST") or (SPEC and kind == "update" and real_id)):
            for rule in RULES.get(target_table) or []:
                if rule["field"] not in body or (kind == "update" and rule["kind"] == "unique"):
                    continue
                wrong = broken(rule, body)
                if wrong is None:
                    continue
                trial = dict(body, **{rule["field"]: wrong})
                if rule["kind"] == "range" and isinstance(body.get(rule["field"]), int):
                    trial[rule["field"]] = int(wrong)
                main_name = (tables.get(target_table) or {}).get("main")
                if main_name in trial and main_name != rule["field"] and not (
                        rule["kind"] == "unique" and not isinstance(wrong, str)):
                    trial[main_name] = fit(target_table, {main_name: "rule " + str(len(result["checks"]))})[main_name]
                try:
                    bad = client.request(method, url, json=trial, headers=headers)
                except Exception as exc:
                    record(ep, 500, False, rule["message"] + " kuralı sunucu hatası verdi: " + str(exc)[:80],
                           kind="behavior", routes=[[method, path]])
                    continue
                text = "kural uygulanmıyor: " + rule["message"] + " (gönderilen " + rule["field"] + " = " + repr(wrong)[:40] + ")"
                if bad.status_code < 300 or bad.status_code >= 500:
                    record(ep, bad.status_code, False, text, kind="behavior", routes=[[method, path]])
                elif SPEC and bad.status_code != rule.get("status", 400):
                    record(ep, bad.status_code, False, text + ": " + str(rule.get("status", 400)) + " bekleniyordu",
                           kind="behavior", routes=[[method, path]])
                elif SPEC and message_problem(bad, rule) and any(m.get("message") == rule["message"] for m in ep.get("messages") or []):
                    record(ep, bad.status_code, False, message_problem(bad, rule), kind="behavior", routes=[[method, path]])
        if SPEC and ok and code < 300 and kind == "search" and table and created.get(table)                 and created[table].get("main") and contains(rows_of(data), created[table]) is False:
            record(ep, code, False, "eklenen kayıt aramada bulunmuyor", kind="behavior", routes=[[method, path]])

        if not ok or code >= 300 or not kind:
            continue
        # ---- what the call did (4 Dec)
        if kind in ("create", "link"):
            target = link_table if kind == "link" else table
            if isinstance(data, dict) and data.get("id") is not None and target:
                main_field = (tables.get(target) or {}).get("main")
                created[target] = {"id": data["id"], "actor": actor, "row": data,
                                   "main": (main_field, body.get(main_field)) if main_field in body else None}
            elif target and kind == "create":
                main_field = (tables.get(target) or {}).get("main")
                if main_field in body:
                    created[target] = {"id": None, "actor": actor, "main": (main_field, body[main_field])}
            if kind == "link" and row_id is not None and (tables.get(link_table) or {}).get("exclusive"):
                # 8 Dec: a book on loan must not be borrowed again by someone else (409 expected)
                other = "B" if actor == "A" else "A"
                if tokens.get(other):
                    try:
                        dup = client.request(method, url, json=body, headers=headers_for(other))
                        code3, text3 = dup.status_code, dup.text[:120]
                    except Exception as exc:
                        code3, text3 = 500, str(exc)[:120]
                    if code3 < 300:
                        record(ep, code3, False, "ödünçteki / alınmış kayıt başka kullanıcı tarafından yeniden "
                               "alınabiliyor (409 bekleniyordu)", kind="behavior", routes=[[method, path]])
                    elif code3 >= 500:
                        record(ep, code3, False, "alınmış kaydı tekrar alma denemesi sunucu hatası verdi: " + text3,
                               kind="behavior", routes=[[method, path]])
        elif kind in ("list", "mine") and table and not param and not ep.get("stats"):
            rows = rows_of(data)
            rec = created.get(table)
            routes = [[method, path]]
            create_ep = next((e for e in endpoints if info(e).get("table") == table
                              and info(e).get("role") in ("create", "link")), None)
            if create_ep is not None:
                routes.append([create_ep["method"], create_ep["path"]])
            if isinstance(rows, list) and rows and all(isinstance(x, dict) for x in rows) and not any("id" in x for x in rows):
                record(ep, code, False, "liste satırlarında id yok (sayfadaki işlem butonları çalışmaz)",
                       kind="behavior", routes=routes)
            if rec and actor == rec["actor"] and contains(rows, rec) is False:
                record(ep, code, False, "eklenen kayıt listede görünmüyor", kind="behavior", routes=routes)
            elif rec and two_users and contains(rows, rec) is not None:
                other = "B" if rec["actor"] == "A" else "A"
                try:
                    other_rows = rows_of(body_json(client.get(path, headers=headers_for(other))))
                except Exception:
                    other_rows = None
                seen = contains(other_rows, rec)
                visibility = (tables.get(table) or {}).get("visibility")
                if kind == "list" and visibility == "shared" and seen is False:
                    record(ep, code, False, "ikinci kullanıcı bu listedeki kayıtları göremiyor (herkese açık "
                           "kayıtlar kullanıcıya göre süzülmemeli)", kind="behavior", routes=[[method, path]])
                elif table in (ROLES.get("sees_all") or []):  # "the admin sees all orders"
                    if other == "A" and seen is False:
                        record(ep, code, False, ROLES["name"] + " bütün kayıtları göremiyor", kind="behavior", routes=[[method, path]])
                    elif other == "B" and seen is True:
                        record(ep, code, False, "kişiye özel kayıtlar başka kullanıcıya da görünüyor", kind="behavior", routes=routes)
                elif (kind == "mine" or visibility == "private") and seen is True:
                    record(ep, code, False, "kişiye özel kayıtlar başka kullanıcıya da görünüyor",
                           kind="behavior", routes=[[method, path]])
        elif kind in ("close", "close_via", "state"):
            tbl = link_table if kind == "close_via" else table
            rid = (created.get(link_table) or {}).get("id") if kind == "close_via" else row_id
            after = snapshot(tbl, actor, rid)
            if before is not None and after is not None and after == before:
                record(ep, code, False, "işlem kaydı değiştirmedi (iade / iptal / tamamlama durumu yazılmadı)",
                       kind="behavior", routes=[[method, path]])
            if kind in ("close", "close_via") and (tables.get(tbl) or {}).get("exclusive"):
                # a returned book can be borrowed again (the return and the borrow must agree on "active")
                links = (tables.get(tbl) or {}).get("links") or {}
                target_table = next(iter(links.values()), None)
                target_rec = created.get(target_table) if target_table else None
                again = next((e for e in endpoints if info(e).get("role") == "link" and info(e).get("link") == tbl
                              and info(e).get("table") == target_table), None)
                if again is not None and target_rec:
                    other = "B" if actor == "A" else "A"
                    who = other if tokens.get(other) else actor
                    try:
                        second = client.request(again["method"], fill(again["path"], target_rec["id"]),
                                                json={f: sample(f) for f in again.get("request") or []},
                                                headers=headers_for(who))
                        code2, text2 = second.status_code, second.text[:120]
                    except Exception as exc:
                        code2, text2 = 500, str(exc)[:120]
                    if code2 >= 300:
                        record(ep, code2, False, "iade / iptal edilen kayıt yeniden alınamıyor (" + str(code2) + "): "
                               + text2, kind="behavior", routes=[[method, path], [again["method"], again["path"]]])
    if signed_in_with and any(role(str(ep.get("path"))) == "logout" for ep in endpoints):
        try:  # the log-out endpoint ended the session: the checks below need a signed-in user again
            tokens["A"] = find_token(body_json(client.post(signed_in_with[0], json=signed_in_with[1]))) or tokens["A"]
        except Exception:
            pass
    # 12 Dec: "a member can borrow at most 3 books": the next one must be refused
    for cap in contract.get("limits") or []:
        take = next((e for e in endpoints if (info(e).get("role") == "link" and info(e).get("link") == cap["table"])
                     or (info(e).get("role") == "create" and info(e).get("table") == cap["table"])), None)
        if take is None or not tokens.get("A"):
            continue
        links = (tables.get(cap["table"]) or {}).get("links") or {}
        target = info(take).get("table") if info(take).get("role") == "link" else next(iter(links.values()), None)
        fk = next((k for k, v in links.items() if v == target), None)
        add = next((e for e in endpoints if info(e).get("table") == target and info(e).get("role") == "create"), None)
        own = info(take).get("role") == "create" and not links  # "a user can have at most 2 active appointments"
        if cap["max"] > 20 or (not own and (add is None or len(links) != 1)):
            continue
        taken, last = 0, None
        try:
            for n in range(cap["max"] + 1 if own else 0):
                main_name = (tables.get(cap["table"]) or {}).get("main")
                thing = fit(cap["table"], {f: sample(f) for f in take.get("request") or []})
                for f in thing:  # different records: another title, another day
                    if f == main_name and isinstance(thing[f], str):
                        thing[f] = fit(cap["table"], {f: "limit " + str(n)})[f]
                    elif re.fullmatch(r"\d{4}-\d\d-\d\d", str(thing[f])):
                        thing[f] = (date.today() + timedelta(days=30 + n)).isoformat()
                last = client.request(take["method"], take["path"], json=thing, headers=headers_for("A"))
                if last.status_code >= 300:
                    break
                taken += 1
            for n in range(0 if own else cap["max"] + 1):
                main_name = (tables.get(target) or {}).get("main")
                thing = fit(target, {f: sample(f) for f in add.get("request") or []})
                thing = dict(thing, **({main_name: "limit " + str(n)} if main_name in thing else {}))
                made = body_json(client.request(add["method"], add["path"], json=thing, headers=headers_for("A")))
                made = made if isinstance(made, dict) and "id" in made else next(
                    (v for v in (made or {}).values() if isinstance(v, dict)), {}) if isinstance(made, dict) else {}
                if made.get("id") is None:
                    break
                body = fit(cap["table"], {f: sample(f) for f in take.get("request") or []})
                if fk in body:
                    body[fk] = made["id"]
                url = fill(str(take["path"]), made["id"]) if has_param(str(take["path"])) else take["path"]
                last = client.request(take["method"], url, json=body, headers=headers_for("A"))
                if last.status_code >= 300:
                    break
                taken += 1
        except Exception:
            continue
        route = [[str(take["method"]).upper(), str(take["path"])]]
        if taken > cap["max"]:
            record(take, last.status_code, False, "sınır uygulanmıyor: " + cap["message"], kind="behavior", routes=route)
        elif last is not None and last.status_code >= 500:
            record(take, last.status_code, False, "sınır sunucu hatası verdi: " + last.text[:100], kind="behavior", routes=route)
    # 12 Dec: "403 You can only edit your own posts.": user B on a record of user A
    for ep in endpoints if SPEC and tokens.get("A") and tokens.get("B") else []:
        own = next((m for m in ep.get("messages") or [] if m.get("status") == 403), None)
        table = info(ep).get("table")
        add = next((e for e in endpoints if info(e).get("table") == table and info(e).get("role") == "create"), None)
        if own is None or add is None or info(ep).get("role") not in ("update", "delete") or (tables.get(table) or {}).get("links"):
            continue
        try:
            main_name = (tables.get(table) or {}).get("main")
            thing = fit(table, {f: sample(f) for f in add.get("request") or []})
            if isinstance(thing.get(main_name), str):
                thing[main_name] = fit(table, {main_name: "owner " + str(ep["method"])})[main_name]
            made = body_json(client.request(add["method"], add["path"], json=thing, headers=headers_for("A")))
            key = (add.get("wrap") or {}).get("key")
            made = made.get(key) if key and isinstance(made, dict) else made
            got = client.request(ep["method"], fill(str(ep["path"]), made["id"]), headers=headers_for("B"), json=None if str(
                ep["method"]).upper() == "DELETE" else fit(table, {f: sample(f) for f in ep.get("request") or []}))
            if got.status_code != 403:
                record(ep, got.status_code, False, "başkasının kaydında 403 bekleniyordu, " + str(got.status_code) + " döndü",
                       kind="behavior", routes=[[str(ep["method"]).upper(), str(ep["path"])]])
            elif message_problem(got, own):
                record(ep, got.status_code, False, message_problem(got, own), kind="behavior",
                       routes=[[str(ep["method"]).upper(), str(ep["path"])]])
        except Exception:
            continue
    # 12 Dec: rules between records: a full event, a product without stock, a borrowed book that is deleted
    for g in contract.get("guards") or []:
        take = next((e for e in endpoints if (info(e).get("role") == "link" and info(e).get("link") == g["table"])
                     or (info(e).get("role") == "create" and info(e).get("table") == g["table"])), None)
        add = next((e for e in endpoints if info(e).get("table") == g["target"] and info(e).get("role") == "create"), None)
        drop = next((e for e in endpoints if info(e).get("table") == g["target"] and info(e).get("role") == "delete"), None)
        links = (tables.get(g["table"]) or {}).get("links") or {}
        if g["kind"] == "room":  # "the car park has 20 spots": one more than that is refused
            if take is None or g["max"] > 60:
                continue
            try:
                main_name, bad = (tables.get(g["table"]) or {}).get("main"), None
                for n in range(g["max"] + 1):
                    thing = fit(g["table"], {f: sample(f) for f in take.get("request") or []})
                    for f in thing:
                        if isinstance(thing[f], str) and (f == main_name or any(r["field"] == f and r["kind"] == "unique" for r in RULES.get(g["table"]) or [])):
                            thing[f] = fit(g["table"], {f: "room " + str(n)})[f]
                    bad = client.request(take["method"], take["path"], json=thing, headers=headers_for("A"))
                    if bad.status_code >= 300:
                        break
                if bad.status_code < 300 or bad.status_code >= 500:
                    record(take, bad.status_code, False, "yer dolunca kayıt alınmaya devam ediyor (beklenen: " + str(g["status"]) + " "
                           + g["message"] + ")", kind="behavior", routes=[[str(take["method"]).upper(), str(take["path"])]])
            except Exception:
                pass
            continue
        if g["kind"] == "overlap":
            if take is None or add is None or {g["from"], g["to"], g["fk"]} - set(take.get("request") or []) - (
                    {g["fk"]} if has_param(str(take["path"])) else set()):
                continue
            try:
                made = body_json(client.request(add["method"], add["path"], headers=headers_for("A"), json=dict(
                    fit(g["target"], {f: sample(f) for f in add.get("request") or []}),
                    **{n: fit(g["target"], {n: "period"})[n] for n in [(tables.get(g["target"]) or {}).get("main")]
                       if n in (add.get("request") or []) and ((tables.get(g["target"]) or {}).get("fields") or {}).get(n) == "TEXT"})))
                key = (add.get("wrap") or {}).get("key")
                made = made.get(key) if key and isinstance(made, dict) else made
                hours = "time" in g["from"] or "saat" in g["from"]
                first = date.today() + timedelta(days=40)

                def period(a, b):
                    body = fit(g["table"], {f: sample(f) for f in take.get("request") or []})
                    if g["fk"] in body:
                        body[g["fk"]] = made["id"]
                    body[g["from"]], body[g["to"]] = (f"{9 + a:02d}:00", f"{9 + b:02d}:00") if hours else (
                        (first + timedelta(days=a)).isoformat(), (first + timedelta(days=b)).isoformat())
                    url = fill(str(take["path"]), made["id"]) if has_param(str(take["path"])) else take["path"]
                    return client.request(take["method"], url, json=body, headers=headers_for("A"))

                route = [[str(take["method"]).upper(), str(take["path"])]]
                one, inside, later = period(0, 3), period(1, 5), period(6, 8)
                if one.status_code < 300:
                    if inside.status_code < 300 or inside.status_code >= 500:
                        record(take, inside.status_code, False, "çakışan tarih / saat kabul edildi (beklenen: " + str(g["status"]) + " "
                               + g["message"] + ")", kind="behavior", routes=route)
                    elif SPEC and message_problem(inside, g):
                        record(take, inside.status_code, False, message_problem(inside, g), kind="behavior", routes=route)
                    if later.status_code >= 300:
                        record(take, later.status_code, False, "çakışmayan tarih / saat reddedildi: " + later.text[:80],
                               kind="behavior", routes=route)
            except Exception:
                pass
            continue
        if take is None or add is None or len(links) != 1 or (g["kind"] == "in_use" and drop is None):
            continue
        if g["kind"] != "in_use" and g["field"] not in (add.get("request") or []):
            continue

        def use(thing_id, actor, amount=1):
            body = fit(g["table"], {f: sample(f) for f in take.get("request") or []})
            if g["fk"] in body:
                body[g["fk"]] = thing_id
            if g.get("amount") in body:
                body[g["amount"]] = amount
            url = fill(str(take["path"]), thing_id) if has_param(str(take["path"])) else take["path"]
            return client.request(take["method"], url, json=body, headers=headers_for(actor))

        route = [[str(take["method"]).upper(), str(take["path"])]]
        try:
            main_name = (tables.get(g["target"]) or {}).get("main")
            thing = fit(g["target"], {f: sample(f) for f in add.get("request") or []})
            if isinstance(thing.get(main_name), str):
                thing[main_name] = fit(g["target"], {main_name: "guard " + g["kind"]})[main_name]
            if g["field"]:
                thing[g["field"]] = 1
            made = body_json(client.request(add["method"], add["path"], json=thing, headers=headers_for("A")))
            key = (add.get("wrap") or {}).get("key")
            made = made.get(key) if key and isinstance(made, dict) else made
            if not isinstance(made, dict) or made.get("id") is None:
                continue
            asks_amount = g.get("amount") in (take.get("request") or [])
            other = "B" if tokens.get("B") else "A"
            early = use(made["id"], "A", 2) if g["kind"] == "stock" and asks_amount else None
            first = use(made["id"], "A")
            if early is None and first.status_code >= 300:
                continue
            if g["kind"] == "in_use":
                route = [[str(drop["method"]).upper(), str(drop["path"])]]
                bad = client.request("DELETE", fill(str(drop["path"]), made["id"]), headers=headers_for("A"))
                take = drop
                if isinstance(thing.get(main_name), str):
                    thing[main_name] = fit(g["target"], {main_name: "guard free"})[main_name]
                free = body_json(client.request(add["method"], add["path"], json=thing, headers=headers_for("A")))
                free = free.get(key) if key and isinstance(free, dict) else free
                gone = client.request("DELETE", fill(str(drop["path"]), (free or {}).get("id")), headers=headers_for("A"))
                if isinstance(free, dict) and free.get("id") is not None and gone.status_code >= 300:
                    record(drop, gone.status_code, False, "kullanımda olmayan kayıt da silinemiyor: " + gone.text[:80],
                           kind="behavior", routes=route)
            else:
                bad = early or use(made["id"], other)
            what = {"capacity": "kontenjan dolunca kayıt alınmaya devam ediyor", "stock": "yetersiz stokla işlem kabul edildi",
                    "in_use": "kullanımdaki kayıt silinebiliyor"}[g["kind"]]
            if bad.status_code < 300:
                record(take, bad.status_code, False, what + " (beklenen: " + str(g["status"]) + " " + g["message"] + ")",
                       kind="behavior", routes=route)
            elif bad.status_code >= 500:
                record(take, bad.status_code, False, "kural sunucu hatası verdi: " + bad.text[:100], kind="behavior", routes=route)
            elif SPEC and (g["kind"] != "capacity" or other == "B" or not tokens.get("A")) and message_problem(bad, g):
                record(take, bad.status_code, False, message_problem(bad, g), kind="behavior", routes=route)
        except Exception:
            continue
    # 11 Dec: "the 3 most recently added", "sorted alphabetically": with more records than the limit, in mixed order
    for ep in endpoints if SPEC else []:
        table = info(ep).get("table")
        if str(ep.get("method")).upper() != "GET" or has_param(str(ep.get("path"))) or not (
                ep.get("limit") or ep.get("order") in ("main", "newest") or ep.get("rank")):
            continue
        main_field = (tables.get(table) or {}).get("main")
        add = next((e for e in endpoints if info(e).get("table") == table and info(e).get("role") == "create"), None)
        if add is None or not main_field or main_field not in (add.get("request") or []) or is_link_table(table):
            continue
        try:
            headers = headers_for("A")
            for n in range(int(ep.get("limit") or 1) + 2):
                # 17 Dec: each name once (a document that refuses the same name twice kept 6 of 12)
                word = ("mango", "apple", "Zebra", "Banana")[n % 4] + " " + chr(97 + n)
                client.request(add["method"], add["path"], json=dict(fit(table, {f: sample(f) for f in add["request"]}), **{main_field: word}), headers=headers)
            resp = client.get(ep["path"], headers=headers)
            rows = rows_of(body_json(resp))
        except Exception:
            continue
        if resp.status_code >= 300 or not isinstance(rows, list):
            continue
        route = [["GET", str(ep["path"])]]
        if ep.get("limit") and len(rows) != int(ep["limit"]):
            record(ep, resp.status_code, False, f"{len(rows)} kayıt döndü (belge {ep['limit']} istiyor)", kind="behavior", routes=route)
        names = [str(r.get(main_field) or "").casefold() for r in rows if isinstance(r, dict)]
        rank = ep.get("rank") or {}
        levels = [str(v).lower() for v in rank.get("values") or []]
        if rank and levels:  # 17 Dec: "by severity (critical, high, normal, trivial), then by name"
            keys = [(levels.index(str(r.get(rank["field"])).lower()) if str(r.get(rank["field"])).lower() in levels
                     else len(levels), str(r.get(main_field) or "").casefold()) for r in rows if isinstance(r, dict)]
            if keys != sorted(keys):
                record(ep, resp.status_code, False, "liste belgedeki sırada değil (önce " + rank["field"] + ": "
                       + ", ".join(levels) + ", sonra ada göre)", kind="behavior", routes=route)
        elif ep.get("order") == "main" and names != sorted(names):
            record(ep, resp.status_code, False, "liste alfabetik sıralı değil (belge istiyor)", kind="behavior", routes=route)
        if ep.get("order") == "newest" and names and names[0] != word.casefold():
            # 17 Dec: the "recent bugs" route sorted by severity; the last one added must come first
            record(ep, resp.status_code, False, "en son eklenen kayıt başta değil (belge en yeniyi önce istiyor)",
                   kind="behavior", routes=route)

    # 17 Dec (bug reporting run): two filters given together built "WHERE ... WHERE" (500) and a body without
    # one required field gave 500; the document asks for a combined search and a 400 with its message
    class _Crash:  # the app raised inside the test client: what a browser would get is a 500
        def __init__(self, exc):
            self.status_code, self.text = 500, type(exc).__name__ + ": " + str(exc)[:120]

        def json(self):
            return None

    def attempt(*args, **kwargs):
        try:
            return client.request(*args, **kwargs)
        except Exception as exc:
            return _Crash(exc)

    for ep in endpoints if SPEC else []:
        i = info(ep)
        table, main_field = i.get("table"), (tables.get(i.get("table")) or {}).get("main")
        method, path = str(ep.get("method")).upper(), str(ep.get("path"))
        if has_param(path) or not table or is_link_table(table):
            continue
        add = next((e for e in endpoints if info(e).get("table") == table and info(e).get("role") == "create"
                    and not has_param(str(e.get("path")))), None)
        if add is None:
            continue
        try:
            headers = headers_for("A")
            if method == "GET" and len(ep.get("request") or []) >= 2 and main_field in (add.get("request") or []):
                body = fit(table, {f: sample(f) for f in add["request"]})
                body[main_field] = "Combo Filter " + str(len(result["checks"]))
                made = client.request(add["method"], add["path"], json=body, headers=headers)
                if made.status_code >= 300:
                    continue
                ask = {}
                for q in ep["request"]:
                    if q in body and q != main_field:
                        ask[q] = body[q]
                    elif q in ("search", "q", "query", "keyword", "term", "text", "name", main_field):
                        ask[q] = "combo filter"
                if len(ask) < 2:
                    continue
                resp = attempt("GET", path, params=ask, headers=headers)
                found = [r for r in rows_of(body_json(resp)) or [] if isinstance(r, dict)]
                if resp.status_code >= 500:
                    record(ep, resp.status_code, False, "filtreler birlikte verilince sunucu hatası ("
                           + ", ".join(ask) + "): " + resp.text[:100], kind="behavior", routes=[["GET", path]])
                elif resp.status_code < 300 and not any(str(r.get(main_field)) == body[main_field] for r in found):
                    record(ep, resp.status_code, False, "filtreler birlikte verilince uyan kayıt gelmedi ("
                           + ", ".join(ask) + ")", kind="behavior", routes=[["GET", path]])
            if ep is add and method == "POST":
                needed = [c["field"] for c in RULES.get(table) or [] if c["kind"] in ("required", "one_of")]
                for field in dict.fromkeys(f for f in needed if f in (add.get("request") or []) and f != main_field):
                    body = fit(table, {f: sample(f) for f in add["request"]})
                    if main_field in body:
                        body[main_field] = "Missing " + field + " " + str(len(result["checks"]))
                    body.pop(field, None)
                    resp = attempt(method, path, json=body, headers=headers)
                    required = any(c["field"] == field and c["kind"] == "required" for c in RULES.get(table) or [])
                    if resp.status_code >= 500 or (resp.status_code < 300 and required):  # "one of" alone may be left out
                        record(ep, resp.status_code, False, field + " gönderilmeyince "
                               + ("sunucu hatası verdi" if resp.status_code >= 500 else "kayıt yapıldı") + " (belge 400 istiyor)",
                               kind="behavior", routes=[[method, path]])
        except Exception:
            continue
    result["flow"] = flow

    # Check whether the backend initialized app.db with the tables from the workspace's schema.sql
    if schema_arg and Path(schema_arg).is_file():
        expected = set()
        mem = sqlite3.connect(":memory:")
        try:
            mem.executescript(Path(schema_arg).read_text(encoding="utf-8", errors="replace"))
            expected = {r[0].lower() for r in mem.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )}
        except Exception:
            expected = set()
        finally:
            mem.close()
        if expected:
            work_dir = Path(sys.argv[1]).parent
            db_candidates = [work_dir / "app.db"] + [p for p in sorted(work_dir.glob("*.db")) if p.name != "app.db"]
            db_file = next((p for p in db_candidates if p.is_file()), None)
            actual = set()
            if db_file is not None:
                con = sqlite3.connect(str(db_file))
                try:
                    actual = {r[0].lower() for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )}
                finally:
                    con.close()
            missing_tables = sorted(expected - actual)
            result["schema_applied"] = not missing_tables
            result["schema_tables_missing"] = missing_tables
except Exception as exc:
    result["error"] = type(exc).__name__ + ": " + str(exc)[:300]
print("SMOKE_RESULT " + json.dumps(result))
'''


def is_enabled() -> bool:
    return os.environ.get("MASTER_SMOKE_TEST", "false").strip().lower() in ("1", "true", "yes", "on")


def find_backend(workspace: Path) -> Optional[Path]:
    """The generated Python file that defines the FastAPI app (tests are skipped)."""
    for path in sorted(workspace.rglob("*.py")):
        if path.name.startswith("test"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "FastAPI(" in text:
            return path
    return None


def find_schema(workspace: Path) -> Optional[Path]:
    """The first generated SQLite schema file (.sql) inside the workspace."""
    for path in sorted(workspace.rglob("*.sql")):
        if path.is_file():
            return path
    return None


def failing_routes(result: Optional[Dict[str, Any]]) -> Set[Tuple[str, str]]:
    """Route keys (app_model.route_key) of the endpoints a failed smoke test blames, related ones included."""
    out: Set[Tuple[str, str]] = set()
    for check in (result or {}).get("checks") or []:
        if check.get("ok"):
            continue
        for method, path in check.get("routes") or [[check.get("method"), check.get("path")]]:
            if path and path not in ("/", "/health") and not str(path).rstrip("/").endswith(("/register", "/login")):
                out.add(route_key(method, path))
    return out


def run_smoke_test(workspace_path: Any, contract: Optional[Dict[str, Any]],
                   timeout: float = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    """PASSED when the app imports, every contract route exists and none answers 5xx; FAILED otherwise; SKIPPED without a backend."""
    workspace = Path(str(workspace_path or ""))
    if not workspace_path or not workspace.is_dir():
        return {"status": "SKIPPED", "reason": "çalışma alanı yok", "checks": []}
    backend = find_backend(workspace)
    if backend is None:
        return {"status": "SKIPPED", "reason": "FastAPI backend dosyası bulunamadı", "checks": []}

    schema = find_schema(workspace)
    schema_rel = schema.relative_to(workspace).as_posix() if schema is not None else None
    has_page = any(p.is_file() for p in workspace.rglob("*.htm*"))
    try:
        app_json = json.dumps(build_app_model(contract or {}).to_dict()) if isinstance(contract, dict) else ""
    except Exception:  # the extra checks must never stop the basic smoke test
        app_json = ""
    with tempfile.TemporaryDirectory(prefix="smoke-") as tmp:
        copy = Path(tmp) / "app"
        shutil.copytree(workspace, copy)  # the app may create app.db; keep the real workspace clean
        for db_file in copy.rglob("*.db"):  # start from an empty database, like a fresh download of the app
            try:
                db_file.unlink()
            except OSError:
                pass
        target = copy / backend.relative_to(workspace)
        schema_copy = str(copy / schema.relative_to(workspace)) if schema is not None else ""
        # 11 Dec: the runner, the contract and the app model go through files: on the command line a long
        # contract went over Windows' 32k limit (WinError 206). exec keeps the -c behaviour (sys.path[0] = cwd).
        runner_file, contract_file, app_file = Path(tmp) / "runner.py", Path(tmp) / "contract.json", Path(tmp) / "app.json"
        runner_file.write_text(_RUNNER, encoding="utf-8")
        contract_file.write_text(json.dumps(contract or {}), encoding="utf-8")
        app_file.write_text(app_json, encoding="utf-8")
        try:
            loader = f"exec(compile(open({str(runner_file)!r}, encoding='utf-8').read(), '<smoke>', 'exec'))"
            proc = subprocess.run([sys.executable, "-c", loader, str(target), "@" + str(contract_file), schema_copy,
                                   "1" if has_page else "0", ("@" + str(app_file)) if app_json else ""],
                                  cwd=str(target.parent), capture_output=True, text=True,
                                  timeout=timeout, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return {"status": "FAILED", "reason": f"{timeout:.0f} sn içinde bitmedi", "checks": [],
                    "backend_file": backend.name}

    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("SMOKE_RESULT ")), None)
    if line is None:
        return {"status": "FAILED", "reason": (proc.stderr or "çıktı yok").strip()[-300:], "checks": [],
                "backend_file": backend.name}
    data = json.loads(line[len("SMOKE_RESULT "):])
    checks = data.get("checks") or []
    if data.get("error"):
        return {"status": "FAILED", "reason": f"uygulama başlamadı: {data['error']}", "checks": checks,
                "backend_file": backend.name}
    passed = sum(1 for c in checks if c["ok"])
    status = "PASSED" if checks and passed == len(checks) else "FAILED"
    behavior = [c for c in checks if c.get("kind") == "behavior"]
    reason = f"{passed}/{len(checks)} kontrol geçti"
    if behavior:
        reason += f" ({len(behavior)} davranış hatası)"
    report: Dict[str, Any] = {
        "status": status,
        "reason": reason,
        "checks": checks,
        "backend_file": backend.name,
        "flow": data.get("flow"),
    }
    if schema_rel is not None:
        report["schema_file"] = schema_rel
        report["schema_applied"] = data.get("schema_applied")
        if data.get("schema_tables_missing"):
            report["schema_tables_missing"] = data["schema_tables_missing"]
    return report

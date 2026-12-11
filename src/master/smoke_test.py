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
import importlib.util, json, sqlite3, sys
from pathlib import Path


def _arg_text(value):
    """An argument passed as @file (11 Dec: a long contract went over Windows' command-line limit)."""
    return Path(value[1:]).read_text(encoding="utf-8") if value.startswith("@") else value


result = {"checks": [], "error": None, "schema_applied": None, "schema_tables_missing": []}
try:
    from fastapi.testclient import TestClient
    spec = importlib.util.spec_from_file_location("generated_backend", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)
    contract = json.loads(_arg_text(sys.argv[2]))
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
        return next((m for m in ep.get("messages") or [] if isinstance(m, dict) and m.get("kind") == kind), None)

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

    def sample(field):
        name = field.lower()
        kind = types.get(name, "")
        if name in USER:
            return USER[name]
        if "email" in name:
            return "smoke@example.com"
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
        if kind == "date" or "date" in name:
            return "2026-12-01"
        if kind in ("text", "varchar", "string", "str", "char"):
            return "smoke " + name  # a known text field is never guessed as a list ('species', 'notes')
        if kind in ("list", "array", "json") or (not kind and name.endswith("s") and name not in (
                "address", "status", "password", "username", "notes", "species", "class", "series")):
            return [1]
        return "smoke " + name

    def role(path):
        last = path.rstrip("/").rsplit("/", 1)[-1].lower()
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
        if kind:
            link_side = is_link_table(table)
            return {"create": 4 if link_side else 2, "list": 6 if link_side else 3, "search": 3, "get": 4,
                    "update": 4, "link": 5, "mine": 6, "nested": 6, "by_user": 6, "me": 3, "summary": 3,
                    "state": 7, "close": 7, "close_via": 7, "delete": 9, "unlink": 8}.get(kind, 7)
        if method == "DELETE":
            return 9
        if has_param(path):
            return 7 if method != "GET" else 8
        return 2 if method in ("POST", "PUT", "PATCH") else 3

    plan = [{"method": "GET", "path": "/health"}] + sorted(endpoints, key=order)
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
    for ep in plan:
        method, path = str(ep.get("method") or "GET").upper(), str(ep.get("path") or "/")
        r = role(path)
        param = has_param(path)
        i = info(ep)
        kind, table = i.get("role"), i.get("table")
        actor, row_id, link_table = "A", None, i.get("link")
        target_rec = created.get(table) if table else None
        # which record the call is about and who does it
        if kind in ("get", "update", "delete", "state", "nested") and target_rec:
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
        url = fill(path, row_id) if param else path
        body = {f: sample(f) for f in ep.get("request") or []}
        if r in ("register", "login"):
            body = dict(body, username=USER["username"], password=USER["password"])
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
            url = path + "?" + urlencode({ep["request"][0]: created[table]["main"][1]})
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
                token = None
                if isinstance(data, dict):
                    token = str(data.get("token") or data.get("access_token") or "") or None
                tokens["A"] = token
                flow["token"] = bool(token)
                if not token:
                    ok, error = False, "giriş token dönmedi"
                else:  # the second user, for the shared / private checks
                    try:
                        client.post(path.replace("login", "register") if "login" in path else "/register",
                                    json=dict(USER_B))
                        second = client.post(path, json=dict(USER_B))
                        second_data = body_json(second) if second.status_code < 300 else None
                        if isinstance(second_data, dict):
                            tokens["B"] = str(second_data.get("token") or second_data.get("access_token") or "") or None
                    except Exception:
                        tokens["B"] = None
                    two_users = bool(tokens["B"]) and tokens["B"] != tokens["A"]
                    result["second_user"] = two_users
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
        elif real_id and code in (404, 409) and kind in ("link", "get", "update", "state", "close", "close_via",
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
            elif env and method == "GET" and not (
                    isinstance(data, dict) and isinstance(data.get(env.get("list")), list)
                    and (not env.get("count") or isinstance(data.get(env["count"]), int))):
                ok = False
                error = ("yanıt belgedeki biçimde değil: {" + ('"' + env["count"] + '": n, ' if env.get("count") else "")
                         + '"' + str(env.get("list")) + '": [...]} bekleniyordu, gelen: ' + detail[:80])
        elif SPEC and code == 400 and method in ("POST", "PUT", "PATCH") and not param:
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
            if 400 in errs and main_field and main_field in body:  # the document: an empty value is rejected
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
        if SPEC and ok and code < 300 and kind == "search" and table and created.get(table)                 and created[table].get("main") and contains(rows_of(data), created[table]) is False:
            record(ep, code, False, "eklenen kayıt aramada bulunmuyor", kind="behavior", routes=[[method, path]])

        if not ok or code >= 300 or not kind:
            continue
        # ---- what the call did (4 Dec)
        if kind in ("create", "link"):
            target = link_table if kind == "link" else table
            if isinstance(data, dict) and data.get("id") is not None and target:
                main_field = (tables.get(target) or {}).get("main")
                created[target] = {"id": data["id"], "actor": actor,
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
        elif kind in ("list", "mine") and table and not param:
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
    # 11 Dec: "the 3 most recently added", "sorted alphabetically": with more records than the limit, in mixed order
    for ep in endpoints if SPEC else []:
        table = info(ep).get("table")
        if str(ep.get("method")).upper() != "GET" or has_param(str(ep.get("path"))) or not (ep.get("limit") or ep.get("order") == "main"):
            continue
        main_field = (tables.get(table) or {}).get("main")
        add = next((e for e in endpoints if info(e).get("table") == table and info(e).get("role") == "create"), None)
        if add is None or not main_field or main_field not in (add.get("request") or []) or is_link_table(table):
            continue
        try:
            headers = headers_for("A")
            for n in range(int(ep.get("limit") or 1) + 2):
                word = ("mango", "Apple", "zebra", "banana")[n % 4] + " " + str(len(result["checks"])) + str(n)
                client.request(add["method"], add["path"], json=dict({f: sample(f) for f in add["request"]}, **{main_field: word}), headers=headers)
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
        if ep.get("order") == "main" and names != sorted(names):
            record(ep, resp.status_code, False, "liste alfabetik sıralı değil (belge istiyor)", kind="behavior", routes=route)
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

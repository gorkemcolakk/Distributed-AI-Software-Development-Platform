"""
S5 (Eren Görkem Çolak, 30 Nov): backend skeleton built by the Master from the shared contract.

Three distributed tests showed the same pattern: the Backend model wrote the business logic well but
broke a different piece of plumbing every run (login reading a form, no tokens table, a missing
CORSMiddleware import, SQLAlchemy for a multi-statement schema...). The Frontend agent solved the same
problem for styling with a fixed stylesheet; this does it for the backend.

The skeleton is complete, importable plumbing: imports, CORS, the SQLite connection, schema.sql
(Database agent) plus CREATE TABLE IF NOT EXISTS for every contract table, register / login / token
lookup, and GET / serving the page. Each non-auth endpoint of the contract is a stub the model fills
with its own logic, using three small helpers (insert, query, current_user). Deterministic, no model
call; the model still writes everything that is specific to the requirement.

S5 (4 Dec): the Master also has its own complete implementation of the contract (complete_backend), built
from the application model (app_model: shared vs private tables, borrow / return, join / cancel...). It is
the safety net when the model's backend still fails the smoke test after its repair round: only the failing
endpoints are replaced (swap_endpoints), or the whole file when the model's file cannot be used. The stub of
each endpoint also gets a one-line hint from the same model ("shared table: do NOT filter by user_id").
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from src.master.app_model import (ACTIVE_STATE, CLOSE_VERBS, INACTIVE_STATES, IRREGULAR_SINGULARS, password_field, repeats_password, safe_field, VERB_FIELD_STEMS, AppModel,
                                  auth_paths, build_app_model, close_label, route_key, singular, state_label, PUBLIC_LINK_TABLES)
from src.master.spec_rules import _field_pattern, check_source, describe

AUTH_PATHS = ("/register", "/login")
TYPE_MAP = {"integer": "INTEGER", "int": "INTEGER", "real": "REAL", "float": "REAL", "decimal": "REAL",
            "numeric": "REAL", "number": "REAL", "boolean": "INTEGER", "bool": "INTEGER"}
PY_TYPES = {"INTEGER": "int", "REAL": "float"}
AUTH_TABLES = ("users", "user", "accounts")


def _ident(name: Any) -> str:
    return re.sub(r"[^a-z0-9_]", "_", str(name or "").strip().lower()).strip("_") or "field"


def _func_name(method: str, path: str) -> str:
    parts = [p.strip("{}:") for p in path.strip("/").split("/") if p]
    return _ident(method.lower() + "_" + "_".join(parts or ["root"]))


def _table_sql(entity: Dict[str, Any]) -> str:
    table = _ident(entity.get("table") or entity.get("name"))
    cols = ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
    for field in entity.get("fields") or []:
        name = _ident(field.get("name") if isinstance(field, dict) else field)
        if name == "id":
            continue
        kind = TYPE_MAP.get(str(field.get("type") if isinstance(field, dict) else "").lower(), "TEXT")
        cols.append(f"{name} {kind}")
    return f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(cols)})"


def _contract_columns(contract: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """
    2 Dec: the Database agent's schema.sql runs first, so CREATE TABLE IF NOT EXISTS does not touch a table it
    already made; a contract field it left out (recipes and events without user_id) made every query on it fail
    with 500. Every contract column, plus user_id on every domain table (current_user gives the endpoints a user
    id to store), is added with ALTER TABLE when it is missing.
    4 Dec: also the state column of link tables (loans.durum: aktif / iade edildi) and the tables the endpoints
    imply (POST /books/{id}/borrow without a loans entity).
    """
    columns: Dict[str, Dict[str, str]] = {}
    for entity in contract.get("entities") or []:
        table = _ident(entity.get("table") or entity.get("name"))
        cols = columns.setdefault(table, {})
        for field in entity.get("fields") or []:
            name = _ident(field.get("name") if isinstance(field, dict) else field)
            if name != "id":
                kind = str(field.get("type") if isinstance(field, dict) else "").lower()
                cols.setdefault(name, TYPE_MAP.get(kind, "TEXT"))
    model = build_app_model(contract)
    owners = model.auth or not contract.get("spec")  # 11 Dec: a specification without login: its columns only
    for entity in contract.get("entities") or []:
        table = _ident(entity.get("table") or entity.get("name"))
        if owners and table not in AUTH_TABLES:
            columns.setdefault(table, {}).setdefault("user_id", "INTEGER")
    for table, info in model.tables.items():
        cols = columns.setdefault(table, {})
        if info["implied"] or info.get("state_field"):
            for name, kind in info["fields"].items():
                if info["implied"] or name == info.get("state_field") or name in info["links"]:
                    cols.setdefault(name, kind)
    return columns


def _field_types(contract: Dict[str, Any]) -> Dict[str, str]:
    types: Dict[str, str] = {}
    for entity in contract.get("entities") or []:
        for field in entity.get("fields") or []:
            if isinstance(field, dict):
                if contract.get("spec") and str(field.get("type") or "").lower() in ("boolean", "bool"):
                    types.setdefault(_ident(field.get("name")), "bool")  # 12 Dec: the document shows true / false
                elif contract.get("spec") and str(field.get("type") or "").lower() == "list":
                    types.setdefault(_ident(field.get("name")), "list")  # ["hot", "easy"]
                types.setdefault(_ident(field.get("name")),
                                 PY_TYPES.get(TYPE_MAP.get(str(field.get("type") or "").lower(), "TEXT"), "str"))
    return types


def _model(name: str, fields: List[str], types: Dict[str, str], names: Optional[Dict[str, str]] = None) -> str:
    """`names`: the document's own spelling ({"due_date": "dueDate"}); the client may send either."""
    lines = [f"class {name}(BaseModel):"]
    own = {_ident(f): names[_ident(f)] for f in fields if _ident(f) in (names or {})}
    if own:
        lines.append('    model_config = {"populate_by_name": True}')
    for f in fields:
        default = f'Field(None, alias={own[_ident(f)]!r})' if _ident(f) in own else "None"
        lines.append(f"    {_ident(f)}: Optional[{types.get(_ident(f), 'str')}] = {default}")
    return "\n".join(lines if len(lines) > 1 else lines + ["    pass"])


def _endpoint_parts(contract: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Per contract endpoint (auth and GET / excluded): route, function name, signature, body model."""
    types = _field_types(contract)
    signing = AUTH_PATHS if not contract.get("spec") else (auth_paths(contract) or AUTH_PATHS)
    parts = []
    for ep in contract.get("endpoints") or []:
        if not isinstance(ep, dict):
            continue
        method, path = str(ep.get("method") or "GET").upper(), str(ep.get("path") or "/")
        if path == "/" or (path.rstrip("/") in signing and method == "POST"):
            continue
        func = _func_name(method, path)
        params = [safe_field(p.strip("{}:")) for p in path.split("/") if p.startswith(("{", ":"))]
        args = [f"{_ident(p)}: int" for p in params]
        # {bookId} gets the name of its argument, else FastAPI looks for it in the query (422)
        fastapi_path = "/".join("{" + safe_field(p.strip("{}:")) + "}" if p.startswith((":", "{")) else p for p in path.split("/"))
        request = [f for f in ep.get("request") or [] if _ident(f) not in [_ident(p) for p in params]]
        model_name, model_src, query_args = None, None, []
        if method in ("POST", "PUT", "PATCH") and request:
            model_name = "Body_" + func
            model_src = _model(model_name, request, types, contract.get("names"))
            args.append(f"body: {model_name}")
        elif method == "GET" and request:
            query_args = [_ident(f) for f in request]
            own = contract.get("names") or {}
            args += [f"{_ident(f)}: Optional[{types.get(_ident(f), 'str')}] = "
                     + (f"Query(None, alias={own[_ident(f)]!r})" if _ident(f) in own else "None") for f in request]
        args.append("authorization: Optional[str] = Header(None)")
        parts.append({"ep": ep, "method": method, "path": path, "fastapi_path": fastapi_path, "func": func,
                      "params": [_ident(p) for p in params], "args": args, "model_name": model_name,
                      "model_src": model_src, "query_args": query_args})
    return parts


def backend_skeleton(contract: Optional[Dict[str, Any]]) -> str:
    """Runnable FastAPI skeleton for the contract (the stubs answer 501 until the model fills them)."""
    contract = contract or {}
    model = build_app_model(contract)
    tables = "\n".join(f'    db.execute("{_table_sql(e)}")' for e in contract.get("entities") or []) or "    pass"
    columns = repr(_contract_columns(contract))
    models, stubs = [], []
    for part in _endpoint_parts(contract):
        ep = part["ep"]
        if part["model_src"]:
            models.append(part["model_src"])
        info = model.endpoint(part["method"], part["path"]) or {}
        hint = model.hint(info) if info else ""
        if ep.get("envelope"):  # 11 Dec: the document's list shape, e.g. {"count": 2, "books": [...]}
            env = ep["envelope"]
            hint = (f'return {{"{env["count"]}": <number of rows>, "{env["list"]}": [rows]}}' if env.get("count")
                    else f'return {{"{env["list"]}": [rows]}}') + " (the document's response shape)"
            if env.get("sums"):
                hint += "; " + ", ".join(f'"{k}" = the sum of {v}' for k, v in env["sums"].items())
        if ep.get("wrap"):
            hint += f' (wrapped: {{"{ep["wrap"]["key"]}": <the record>, ...}} as the document shows)'
        if ep.get("groups"):
            hint = (f"one row per {ep['groups']['by']} (GROUP BY): " + ", ".join(
                f"{k} = {v}" for k, v in ep["groups"]["numbers"].items()) + ", as the document shows")
        elif ep.get("stats"):
            hint = "return the numbers " + ", ".join(ep["stats"]) + " computed from the tables"
        if ep.get("public") and model.auth:
            hint += "; public: works without a token (do not call current_user)"
        spec = "".join(f"# SPEC: {line}\n" for line in _wrap(ep.get("spec") or ""))
        stubs.append(
            spec + (f"# Master: {hint}\n" if hint else "")
            + f'@app.{part["method"].lower()}("{part["fastapi_path"]}"{_status_arg(ep)})\n'
            f"def {part['func']}({', '.join(part['args'])}):\n"
            f"    # TODO: {ep.get('description') or part['method'] + ' ' + part['path']}"
            f"{' -> ' + str(ep['response']) if ep.get('response') else ''}\n"
            f"    raise HTTPException(501, \"not implemented\")\n")
    rules = describe(contract.get("checks") or [], contract.get("limits") or [], contract.get("guards") or [])
    rules += [f"{table}.{field}: {value!r} when the request leaves it out"
              for table, values in (contract.get("defaults") or {}).items() for field, value in values.items()]
    if contract.get("roles"):
        rules.append("Only the " + contract["roles"]["name"] + " may call " + ", ".join(
            f"{x['method']} {x['path']}" for x in contract["roles"]["only"])
            + ": the plumbing already answers 403 to everybody else, do not check it again")
    if rules and stubs:
        stubs.insert(0, "# VALUE RULES of the requirement (check them in every add / edit endpoint):\n"
                     + "\n".join(f"# - {line}" for line in rules) + "\n")
    code = _TEMPLATE.format(tables=tables, columns=columns, models="\n\n\n".join(models) or "# (no request bodies)",
                            stubs="\n\n".join(stubs) or "# (no endpoints besides sign up / log in)")
    # 11 Dec: an app without sign-in gets no users table, /register, /login or current_user either
    if contract.get("spec"):
        code = _with_list_fields(code, contract)
        code = _with_own_names(code, contract.get("names") or {})
    code = _for_spec(code, contract, model) if contract.get("spec") or not model.auth else code
    from src.master.roles import with_roles
    return with_roles(code, contract)  # 12 Dec: "only admins can add books"


# ---------------------------------------------------------------- written specifications (11 Dec)
SPEC_ERROR_BLOCK = '''

@app.exception_handler(StarletteHTTPException)
async def _error_body(request, exc):  # the requirement document's error format
    return JSONResponse({<flags>ERROR_KEY: exc.detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def _invalid_body(request, exc):  # a body that is not the document's JSON shape
    names = [str(e["loc"][-1]) for e in exc.errors() if len(e.get("loc") or ()) > 1 and isinstance(e["loc"][-1], str)]
    text = <invalid>.format(names[0].replace("_", " ")) if names else <unreadable>
    return await _error_body(request, StarletteHTTPException(<status>, text))
'''
SPEC_IMPORTS = ("from fastapi.exceptions import RequestValidationError\n"
                "from fastapi.responses import JSONResponse\n"
                "from starlette.exceptions import HTTPException as StarletteHTTPException\n")
AUTH_PLUMBING_DEFS = ("current_user", "Credentials", "_new_token", "register", "login")
AUTH_TABLE_LINES = (
    '    db.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE)")\n'
    '    for column in ("username", "password_hash", "token"):  # schema.sql may have made users without them\n'
    '        if column not in _columns("users"):\n'
    '            db.execute(f"ALTER TABLE users ADD COLUMN {column} TEXT")\n')


def _wrap(text: str, width: int = 110) -> List[str]:
    words, lines, line = str(text or "").split(), [], ""
    for word in words:
        if line and len(line) + 1 + len(word) > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    return lines + ([line] if line else [])


def _status_arg(ep: Dict[str, Any]) -> str:
    status = ep.get("status")
    return f", status_code={int(status)}" if isinstance(status, int) and status in (201, 202, 204) else ""


def _invalid_status(contract: Dict[str, Any]) -> int:
    errors = {e for ep in contract.get("endpoints") or [] if isinstance(ep, dict) for e in ep.get("errors") or []}
    return 400 if 400 in errors or 422 not in errors else 422


def _drop_def(code: str, name: str) -> str:
    """Removes the top-level def / class `name` with its decorators and the blank lines after it."""
    lines = code.split("\n")
    for i, line in enumerate(lines):
        if re.match(rf"(?:async\s+)?(?:def|class)\s+{re.escape(name)}\b", line):
            start = i
            while start > 0 and lines[start - 1].startswith("@"):
                start -= 1
            end = i + 1
            while end < len(lines) and (not lines[end].strip() or lines[end].startswith((" ", "\t"))):
                end += 1
            return "\n".join(lines[:start] + lines[end:])
    return code


_LIST_PLUMBING = '''LIST_FIELDS = <fields>  # kept as JSON text in the table


def _to_db(value: Any) -> Any:
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value


def _from_db(row: Dict[str, Any]) -> Dict[str, Any]:
    for field in LIST_FIELDS:
        if isinstance(row.get(field), str):
            try:
                row[field] = json.loads(row[field])
            except ValueError:
                pass
    return row


'''


def _with_list_fields(code: str, contract: Dict[str, Any]) -> str:
    """12 Dec: fields that hold several values ("tags": ["hot", "easy"]) go in and out of SQLite as JSON text."""
    fields = tuple(sorted({_ident(x.get("name")) for e in contract.get("entities") or [] for x in e.get("fields") or []
                           if isinstance(x, dict) and str(x.get("type") or "").lower() == "list"}))
    if not fields:
        return code
    code = code.replace("import hashlib\n", "import hashlib\nimport json\n", 1)
    code = code.replace("def insert(", _LIST_PLUMBING.replace("<fields>", repr(fields)) + "def insert(", 1)
    code = code.replace("[data[c] for c in cols])", "[_to_db(data[c]) for c in cols])", 1)
    code = re.sub(r"return dict\((db\.execute\(f\"SELECT \* FROM \{table\} WHERE id = \?\".*?\.fetchone\(\))\)",
                  r"return _from_db(dict(\1))", code, count=1)
    return code.replace("return [dict(r) for r in db.execute(sql, params).fetchall()]",
                        "return [_from_db(dict(r)) for r in db.execute(sql, params).fetchall()]", 1)


_NAMES_BLOCK = '''OWN_NAMES = <names>  # this file uses due_date, the document (and so the client) "dueDate"


def _own_names(value: Any) -> Any:
    if isinstance(value, dict):
        return {OWN_NAMES.get(k, k): _own_names(v) for k, v in value.items()}
    return [_own_names(v) for v in value] if isinstance(value, list) else value


class OwnNamesResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return super().render(_own_names(content))


app.router.default_response_class = OwnNamesResponse
'''


def _with_own_names(code: str, names: Dict[str, str]) -> str:
    """12 Dec: every answer carries the document's spelling of its fields, whoever wrote the endpoint."""
    if not names:
        return code
    line = "from fastapi.responses import FileResponse, HTMLResponse\n"
    code = code.replace(line, "from fastapi.responses import FileResponse, HTMLResponse, JSONResponse\n", 1)
    code = code.replace("from fastapi import FastAPI, Header, HTTPException\n", "from fastapi import FastAPI, Header, HTTPException, Query\n", 1)
    code = code.replace("from pydantic import BaseModel\n", "from pydantic import BaseModel, Field\n", 1)
    cors = 'app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])\n'
    return code.replace(cors, cors + _NAMES_BLOCK.replace("<names>", repr(names)) + "\n\n", 1)


def _for_spec(code: str, contract: Dict[str, Any], model: AppModel) -> str:
    """The skeleton for a written specification: its error body format ({"error": "..."}) for every error, and
    no sign-up / log-in / users table when the document has no login."""
    key = contract.get("error_key")
    if key:
        code = re.sub(r"(from pydantic import BaseModel(?:, Field)?\n)", lambda m: m.group(1) + SPEC_IMPORTS, code, count=1)
        cors = 'app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])\n'
        english = contract.get("lang") == "en"
        flags = "".join(f"{k!r}: {'exc.status_code' if v == '$status' else repr(v)}, "
                        for k, v in (contract.get("error_flags") or {}).items() if k != key)
        block = (SPEC_ERROR_BLOCK.replace("<status>", str(_invalid_status(contract))).replace("<flags>", flags)
                 .replace("<invalid>", repr("Invalid value for {}." if english else "Geçersiz değer: {}."))
                 .replace("<unreadable>", repr("Invalid request." if english else "Geçersiz istek.")))
        code = code.replace(cors, cors + f"ERROR_KEY = {key!r}\n" + block.rstrip("\n") + "\n\n\n", 1)
    if not model.auth:
        code = code.replace(AUTH_TABLE_LINES, "", 1)
        for name in AUTH_PLUMBING_DEFS:
            code = _drop_def(code, name)
        code = re.sub(r"\n{4,}", "\n\n\n", code)
    elif contract.get("spec"):
        code = _with_spec_auth(code, contract, model)
    return code


def _with_spec_auth(code: str, contract: Dict[str, Any], model: AppModel) -> str:
    """
    12 Dec: the document's own sign-in instead of /register and /login with a username: its addresses, the
    fields it asks for (email, password, name), its answers, statuses and messages. The users table keeps the
    sign-in name in "username" too, so current_user and the Master helpers work unchanged.
    """
    register, login = model.auth_paths
    auth = contract.get("auth") or {}
    raw = {str(ep.get("path") or "").rstrip("/"): ep for ep in contract.get("endpoints") or []
           if isinstance(ep, dict) and str(ep.get("method") or "").upper() == "POST"}
    sign_up, sign_in = raw.get(register) or {}, raw.get(login) or {}
    fields = [_ident(f) for f in auth.get("fields") or sign_up.get("request") or ["username", "password"]]
    secret = _ident(auth.get("password") or password_field(fields))
    repeats = [f for f in fields if repeats_password(f)]
    fields = [f for f in fields if f not in repeats]
    identity = _ident(auth.get("identity") or next((f for f in fields if f != secret), "username"))
    english = contract.get("lang") == "en"

    def message(ep, test, status, text):
        found = next((m for m in ep.get("messages") or [] if test(m)), None)
        return [found["status"], found["message"]] if found else [status, text]

    refused = next((m["message"] for ep in contract.get("endpoints") or [] if isinstance(ep, dict)
                    and str(ep.get("path") or "").rstrip("/") not in (register, login)
                    for m in ep.get("messages") or [] if m.get("status") == 401),
                   "Please log in first." if english else "Giriş gerekli.")
    settings = {
        "identity": identity,
        "fields": [f for f in fields if f != secret],
        "repeats": repeats,
        "unlike": message(sign_up, lambda m: re.search(r"(?i)match|same|uyu[şs]|ayn[ıi]", str(m.get("message"))),
                          _invalid_status(contract), "Passwords do not match." if english else "Parolalar aynı değil."),
        "unique": [f for f in dict.fromkeys(fields + [identity]) if f in ("username", "email", "eposta", identity)],
        "rules": [{k: v for k, v in r.items() if k != "table"} for r in contract.get("checks") or []
                  if r.get("table") == "users"],
        "empty": message(sign_up, lambda m: m.get("kind") == "empty", _invalid_status(contract),
                         f"{identity.capitalize()} and {secret} are required." if english else "Tüm alanlar gerekli."),
        "taken": message(sign_up, lambda m: m.get("kind") == "duplicate", 409,
                         f"This {identity} is already registered." if english else "Bu kullanıcı zaten kayıtlı."),
        "wrong": message(sign_in, lambda m: m.get("status") == 401 or re.search(
                             r"(?i)invalid|wrong|incorrect|hatal|yanl", str(m.get("message"))), 401,
                         f"Invalid {identity} or password." if english else "Bilgiler hatalı."),
        "register": _example_shape(sign_up, None), "login": _example_shape(sign_in, "token"),
    }
    for name in ("Credentials", "register", "login"):
        code = _drop_def(code, name)
    body = "\n".join(_model("_", list(dict.fromkeys(fields + [secret] + repeats)), {}, contract.get("names")).split("\n")[1:])
    source = (_SPEC_AUTH.replace("<check>", check_source("_breaks")).replace("<settings>", repr(settings))
              .replace("<body>", body).replace("<secret>", secret).replace("<register>", register).replace("<login>", login)
              .replace("<created>", str(sign_up.get("status") or 201))
              .replace("<signed_in>", str(sign_in.get("status") or 200)))
    page = '@app.get("/", response_class=HTMLResponse)\ndef page():'
    code = code.replace(page, source.strip("\n") + "\n\n\n" + page, 1)
    columns = tuple(dict.fromkeys(["username", "password_hash", "token"] + [f for f in fields if f != secret]))
    code = code.replace('("username", "password_hash", "token"):', repr(columns) + ":", 1)
    code = code.replace('raise HTTPException(401, "giriş gerekli")', f"raise HTTPException(401, {refused!r})", 1)
    return re.sub(r"\n{4,}", "\n\n\n", code)


MESSAGE_WORDS = ("message", "msg", "detail", "status", "success", "ok", "result", "mesaj", "durum", "sonuc")


def _example_shape(ep: Dict[str, Any], token_key: Optional[str]) -> Optional[Dict[str, Any]]:
    """The document's answer with its sample values replaced by what they stand for ("$token", "$id", "$email")."""
    example = ep.get("example") or ep.get("done_body")
    if ep.get("wrap") and isinstance(example, dict):
        example = dict(ep["wrap"].get("extra") or {}, **{ep["wrap"]["key"]: example})

    def stands_for(key, value):
        if isinstance(value, dict):
            return {k: stands_for(k, v) for k, v in value.items()}
        name = _ident(key)
        if ("token" in name and "type" not in name) or name == "jwt":
            return "$token"
        if name in ("id", "user_id", "userid"):
            return "$id"
        if name in MESSAGE_WORDS or not isinstance(value, str) or name in ("token_type", "type"):
            return value
        return "$" + name

    if not isinstance(example, dict):
        return None
    shape = {k: stands_for(k, v) for k, v in example.items()}
    if token_key and "$token" not in json.dumps(shape):
        shape[token_key] = "$token"
    return shape


_SPEC_AUTH = '''
AUTH = <settings>


<check>

class Credentials(BaseModel):
<body>


def _auth_answer(shape: Any, user: Dict[str, Any], token: str) -> Any:
    """The document's answer: "$token", "$id" and "$email" are filled in, everything else stays as written."""
    if isinstance(shape, dict):
        return {k: _auth_answer(v, user, token) for k, v in shape.items()}
    if isinstance(shape, str) and shape.startswith("$"):
        return token if shape == "$token" else user.get(shape[1:])
    return shape


@app.post("<register>", status_code=<created>)
def register(c: Credentials):
    data = {k: str(v).strip() for k, v in c.__dict__.items() if v is not None and k != "<secret>" and k not in AUTH["repeats"]}
    sent = dict(data, <secret>=c.<secret> or "")
    if not data.get(AUTH["identity"]) or not sent["<secret>"].strip():
        rule = next((r for r in AUTH["rules"] if r["kind"] == "required" and _breaks(r, sent)), None)
        raise HTTPException(*((rule["status"], rule["message"]) if rule else AUTH["empty"]))
    for rule in AUTH["rules"]:
        if _breaks(rule, sent):
            raise HTTPException(rule["status"], rule["message"])
    if any(getattr(c, k) not in (None, c.<secret>) for k in AUTH["repeats"]):
        raise HTTPException(*AUTH["unlike"])
    for field in AUTH["unique"]:
        if data.get(field) and query(f"SELECT id FROM users WHERE lower({field}) = lower(?)", (data[field],)):
            raise HTTPException(*AUTH["taken"])
    hashed = hashlib.sha256(c.<secret>.encode()).hexdigest()
    data.setdefault("username", data[AUTH["identity"]])
    row = insert("users", dict(data, password_hash=hashed, password=hashed))
    token = _new_token(row["id"])
    if AUTH["register"]:
        return _auth_answer(AUTH["register"], row, token)
    return dict({"id": row["id"]}, **{f: row.get(f) for f in AUTH["fields"]}, token=token)


@app.post("<login>", status_code=<signed_in>)
def login(c: Credentials):
    name = str(getattr(c, AUTH["identity"], None) or "").strip()
    rows = query(f"SELECT * FROM users WHERE lower({AUTH['identity']}) = lower(?)", (name,)) if name else []
    if not rows or rows[0].get("password_hash") != hashlib.sha256((c.<secret> or "").encode()).hexdigest():
        raise HTTPException(*AUTH["wrong"])
    token = _new_token(rows[0]["id"])
    return _auth_answer(AUTH["login"] or {"token": "$token"}, rows[0], token)
'''


_TEMPLATE = '''import hashlib
import secrets
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

# ---- plumbing from the Master (keep it as it is) ----
app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
BASE = Path(__file__).parent
db = sqlite3.connect(str(BASE / "app.db"), check_same_thread=False)
db.row_factory = sqlite3.Row
DB_LOCK = threading.RLock()  # FastAPI runs requests in threads; one SQLite connection is shared
CONTRACT_COLUMNS = {columns}


def _init_db():
    schema = next(BASE.rglob("*.sql"), None)  # written by the Database agent
    if schema is not None:
        try:
            db.executescript(schema.read_text(encoding="utf-8"))
        except sqlite3.Error:
            pass  # the tables below still exist
{tables}
    for table, columns in CONTRACT_COLUMNS.items():  # contract fields schema.sql left out
        existing = _columns(table)
        if not existing:
            db.execute(f"CREATE TABLE IF NOT EXISTS {{table}} (id INTEGER PRIMARY KEY AUTOINCREMENT)")
            existing = _columns(table)
        for column, kind in columns.items():
            if existing and column not in existing:
                try:
                    db.execute(f"ALTER TABLE {{table}} ADD COLUMN {{column}} {{kind}}")
                except sqlite3.Error:
                    pass
    db.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE)")
    for column in ("username", "password_hash", "token"):  # schema.sql may have made users without them
        if column not in _columns("users"):
            db.execute(f"ALTER TABLE users ADD COLUMN {{column}} TEXT")
    db.commit()


def _columns(table: str) -> List[str]:
    return [r["name"] for r in db.execute(f"PRAGMA table_info({{table}})")]


def _filler(name: str, kind: str, data: Dict[str, Any]) -> Any:
    """A harmless value for a NOT NULL column nobody filled (schema.sql's users.email, loans.return_date...)."""
    if "INT" in kind or "BOOL" in kind:
        return 0
    if any(t in kind for t in ("REAL", "FLOA", "DOUB", "NUM", "DEC")):
        return 0.0
    if "DATE" in kind or "TIME" in kind or name.endswith(("_at", "_date")) or name in ("date", "created", "updated"):
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
    who = str(data.get("username") or secrets.token_hex(4))
    if "mail" in name:
        return who + "@example.com"
    return who if "name" in name else ""


def insert(table: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts the keys that are columns of the table and returns the stored row as a dict."""
    with DB_LOCK:
        data = dict(data)
        for col in db.execute(f"PRAGMA table_info({{table}})").fetchall():
            name, kind, notnull, default, pk = col[1], str(col[2] or "").upper(), col[3], col[4], col[5]
            if notnull and not pk and default is None and data.get(name) is None:
                data[name] = _filler(name, kind, data)
        cols = [k for k in data if k in _columns(table) and k != "id"]
        if not cols:
            cols, data = ["id"], {{"id": None}}  # a record without any value yet
        cur = db.execute(f"INSERT INTO {{table}} ({{', '.join(cols)}}) VALUES ({{', '.join('?' for _ in cols)}})",
                         [data[c] for c in cols])
        db.commit()
        return dict(db.execute(f"SELECT * FROM {{table}} WHERE id = ?", (cur.lastrowid,)).fetchone())


def query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """SELECT helper: list of rows as dicts."""
    with DB_LOCK:
        return [dict(r) for r in db.execute(sql, params).fetchall()]


def current_user(authorization: Optional[str]) -> Dict[str, Any]:
    """The logged-in user from 'Authorization: Bearer <token>', or 401."""
    token = (authorization or "").replace("Bearer ", "").strip()
    rows = query("SELECT * FROM users WHERE token = ? AND token IS NOT NULL", (token,)) if token else []
    if not rows:
        raise HTTPException(401, "giriş gerekli")
    user = rows[0]
    user.pop("password_hash", None)
    user.pop("token", None)
    user.pop("password", None)
    return user


class Credentials(BaseModel):
    username: str
    password: str
    email: Optional[str] = None


_init_db()


@app.get("/health")
def health():
    return {{"status": "HEALTHY"}}


def _new_token(user_id: int) -> str:
    token = secrets.token_hex(16)
    with DB_LOCK:
        db.execute("UPDATE users SET token = ? WHERE id = ?", (token, user_id))
        db.commit()
    return token


@app.post("/register", status_code=201)
def register(c: Credentials):
    if not c.username.strip() or not c.password:
        raise HTTPException(422, "kullanıcı adı ve parola gerekli")
    if query("SELECT id FROM users WHERE username = ?", (c.username,)):
        raise HTTPException(409, "kullanıcı adı alınmış")
    hashed = hashlib.sha256(c.password.encode()).hexdigest()
    row = insert("users", {{"username": c.username, "email": c.email, "password_hash": hashed, "password": hashed}})
    token = _new_token(row["id"])  # signed up = logged in
    return {{"id": row["id"], "username": c.username, "token": token, "access_token": token}}


@app.post("/login")
def login(c: Credentials):
    rows = query("SELECT * FROM users WHERE username = ?", (c.username,))
    if not rows or rows[0].get("password_hash") != hashlib.sha256(c.password.encode()).hexdigest():
        raise HTTPException(401, "kullanıcı adı ya da parola yanlış")
    token = _new_token(rows[0]["id"])
    return {{"token": token, "access_token": token, "token_type": "bearer", "user_id": rows[0]["id"]}}


@app.get("/", response_class=HTMLResponse)
def page():
    html = BASE / "index.html" if (BASE / "index.html").exists() else next(BASE.glob("*.htm*"), None)
    return FileResponse(str(html)) if html else HTMLResponse("<h1>API çalışıyor</h1>")


# ---- request bodies (contract fields) ----
{models}


# ---- endpoints: replace each TODO body with the real logic; use insert / query / current_user ----
{stubs}
'''


MAIN_BLOCK = """

if __name__ == "__main__":  # added by the Master: `python <this file>` starts the app
    import os
    import uvicorn
    port = int(os.environ.get("PORT", "8000"))
    print(f"Uygulama açılıyor: http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port)
"""


def ensure_main_block(code: str) -> str:
    """
    3 Dec: the delivered zip had no way to start the app with `python backend.py` (the file only defined
    `app`, so it exited silently and the team thought it was broken). The Master appends a __main__ block.
    """
    if "__main__" in code or "FastAPI(" not in code:
        return code
    return code.rstrip("\n") + "\n" + MAIN_BLOCK


PLUMBING_START = "# ---- plumbing from the Master"
PLUMBING_END = "# ---- request bodies"
ENDPOINTS_MARK = "# ---- endpoints"
HELPERS_MARK = "# ---- Master helpers"


def _top_level_defs(code: str) -> Dict[str, str]:
    """Source of each top-level function / class in a code segment (empty when it does not parse)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {}
    lines = code.split("\n")
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([d.lineno for d in node.decorator_list] + [node.lineno]) - 1
            out[node.name] = "\n".join(lines[start:node.end_lineno])
    return out


# 4 Dec: the Backend agent's answer is limited to 2048 tokens (qwen2.5-coder:7b, num_predict) and it echoes the
# whole file. The full plumbing is ~1200 of those tokens, so a contract with 10+ endpoints was cut off and the
# file thrown away. The model gets this short stand-in; restore_plumbing writes the full plumbing back.
COMPACT_PLUMBING = '''# ---- plumbing from the Master (shortened here; the Master writes the full version back) ----
app = FastAPI()  # CORS, the SQLite file app.db and every contract table are already set up
db = sqlite3.connect("app.db", check_same_thread=False)


def insert(table: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """INSERT the keys that are columns of the table; returns the stored row as a dict (with its id)."""
    ...


def query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """SELECT helper: the rows as a list of dicts."""
    ...


def current_user(authorization: Optional[str]) -> Dict[str, Any]:
    """The logged-in user {"id", "username"} from 'Authorization: Bearer <token>'; HTTP 401 otherwise."""
    ...


# Already written by the Master: GET /health, POST /register, POST /login (answers {"token": ...}), GET / (page)


'''


COMPACT_NO_AUTH = (COMPACT_PLUMBING.split("\n\n\ndef current_user")[0] + "\n\n\n"
                   "# Already written by the Master: GET /health, GET / (page). There is no login.\n\n\n")


def compact_plumbing(code: str) -> str:
    """The file with its Master plumbing replaced by COMPACT_PLUMBING (unchanged when the markers are missing)."""
    text = code.replace("\r\n", "\n")
    start, end = text.find(PLUMBING_START), text.find(PLUMBING_END)
    if start < 0 or end < start:
        return code
    plumbing = text[start:end]
    signs = re.findall(r'@app\.post\("([^"]+)"[^\n]*\)\ndef (?:register|login)\(', plumbing)
    compact = COMPACT_PLUMBING if "def register(" in plumbing or "def current_user(" in plumbing else COMPACT_NO_AUTH
    if len(signs) == 2:  # 12 Dec: a document's own sign-in addresses
        compact = compact.replace("POST /register, POST /login", f"POST {signs[0]}, POST {signs[1]}")
    if "_error_body" in plumbing:  # 11 Dec: tell the model how errors look
        compact = compact.replace("# Already written", "# Every HTTPException(status, \"message\") answers {ERROR_KEY: \"message\"} "
                                  f"(ERROR_KEY = {_error_key_of(plumbing)!r}).\n# Already written", 1)
    return text[:start] + compact + text[end:]


def _error_key_of(plumbing: str) -> str:
    m = re.search(r"ERROR_KEY = ['\"](\w+)['\"]", plumbing)
    return m.group(1) if m else "error"


def model_skeleton(contract: Optional[Dict[str, Any]]) -> str:
    """What the Backend agent is asked to complete: the skeleton with the short plumbing."""
    return compact_plumbing(backend_skeleton(contract))


def _plumbing_span(text: str) -> Optional[Tuple[int, int]]:
    """Where the model's plumbing section is. A model answering the short skeleton sometimes drops a marker
    line; then the section runs from the end of the imports to the request bodies / first endpoint."""
    start, end = text.find(PLUMBING_START), text.find(PLUMBING_END)
    if start >= 0 and end > start:
        return start, end
    if "def _init_db" in text:  # a full file without markers: nothing can be replaced safely
        return None
    # Only a file that was written from the skeleton (it keeps one marker, or calls the skeleton's helpers).
    # A backend the model wrote from scratch has its own tables and sign-in; swapping its top would mix two
    # designs, so it is left to the smoke test and the safety net.
    from_skeleton = start >= 0 or end >= 0 or ENDPOINTS_MARK in text or (
        "current_user(" in text and ("insert(" in text or "query(" in text))
    if not from_skeleton:
        return None
    ends = [i for i in (end, text.find("\nclass Body_"), text.find(ENDPOINTS_MARK), text.find("\n@app."))
            if i >= 0]
    if not ends:
        return None
    end = min(ends)
    if start < 0 or start > end:
        start = 0
        for line in text[:end].split("\n"):
            if line.startswith(("import ", "from ")) or not line.strip():
                start += len(line) + 1
                continue
            break
    return start, end


def restore_plumbing(code: str, skeleton: str) -> Optional[str]:
    """
    2 Dec: the model kept the skeleton but edited its plumbing (it dropped "password": hashed from /register while
    the Database agent's users.password was NOT NULL, so sign up answered 500). When the model's file still has
    the skeleton's section markers and the plumbing between them changed, the Master's plumbing is written back.
    Imports the model added and helpers it defined in that section are kept, skeleton imports it removed come back.
    Returns the corrected file, or None when nothing changed or it cannot be done safely (markers missing, the
    result does not parse).
    """
    text, skel = code.replace("\r\n", "\n"), skeleton.replace("\r\n", "\n")
    try:
        s0, s1 = skel.index(PLUMBING_START), skel.index(PLUMBING_END)
    except ValueError:
        return None
    span = _plumbing_span(text)
    if span is None:
        return None
    c0, c1 = span
    skel_plumbing, model_plumbing = skel[s0:s1], text[c0:c1]
    if c1 < c0 or skel_plumbing.strip() == model_plumbing.strip():
        return None
    header = [line for line in text[:c0].split("\n") if line.strip()]
    have = {line.strip() for line in header}
    header += [line for line in skel[:s0].split("\n") if line.strip() and line.strip() not in have]
    have = {line.strip() for line in header} | {line.strip() for line in skel_plumbing.split("\n")}
    header += [line for line in model_plumbing.split("\n")
               if line.startswith(("import ", "from ")) and line.strip() not in have]
    skel_defs = _top_level_defs(skel_plumbing)
    extra = [src for name, src in _top_level_defs(model_plumbing).items() if name not in skel_defs]
    restored = "\n".join(header) + "\n\n" + skel_plumbing.rstrip("\n") + "\n\n\n"
    if extra:
        restored += "\n\n\n".join(extra) + "\n\n\n"
    restored += text[c1:]
    try:
        ast.parse(restored)
    except SyntaxError:
        return None
    return restored


# ====================================================================== Master implementation (4 Dec)

_HELPERS = r'''
# ---- Master helpers: a complete implementation of the shared contract (shared vs private records,
# borrow / return, join / cancel...). The endpoints below that call m_* functions were written by the Master.
import sqlite3
import json as _m_json
import time
import threading as _m_threading
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

_M_LOCK = _m_threading.RLock()
if "DB_LOCK" not in globals():  # a file written before the Master's plumbing had the lock
    DB_LOCK = _m_threading.RLock()


M_PUBLIC = object()  # not a text a client could send as its token


def m_viewer(authorization: Optional[str]) -> Optional[Dict[str, Any]]:
    """The logged-in user (401 without a valid token); None when the app has no sign-in."""
    if authorization is M_PUBLIC:  # the document lets anybody read this list
        return None
    return current_user(authorization) if MASTER_APP["auth"] else None


def _m_t(tr: str, en: str) -> str:
    """The message in the app's language (11 Dec: an English app answers in English)."""
    return en if MASTER_APP.get("lang") == "en" else tr


def m_data(body: Any) -> Dict[str, Any]:
    if body is None:
        return {}
    data = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    return {k: v for k, v in data.items() if v is not None}


def _m_info(table: str) -> Dict[str, Any]:
    return MASTER_APP["tables"][table]


def _m_row(table: str, row_id: Any) -> Optional[Dict[str, Any]]:
    rows = query(f"SELECT * FROM {table} WHERE id = ?", (row_id,))
    return rows[0] if rows else None


def _m_name(table: str) -> str:
    return str(_m_info(table).get("label") or table)


def _m_singular(word: str) -> str:
    w = str(word)
    if w.lower() in MASTER_ONE:  # movies -> movie, people -> person
        one = MASTER_ONE[w.lower()]
        return one.capitalize() if w[:1].isupper() else one
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("sses", "xes", "ches", "shes")):
        return w[:-2]
    return w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 3 else w


def _m_active(table: str, row: Dict[str, Any]) -> bool:
    state = _m_info(table).get("state")
    return not state or row.get(state) not in MASTER_INACTIVE


def _m_admin(user: Optional[Dict[str, Any]], table: str = "") -> bool:
    """The admin changes records others added, and sees the private ones the requirement says."""
    roles = MASTER_APP.get("roles") or {}
    return bool(roles) and user is not None and str(user.get("role") or "").lower() == roles["name"].lower() and (
        not table or table in roles["sees_all"])


def _m_visible(table: str, row: Dict[str, Any], user: Optional[Dict[str, Any]]) -> bool:
    if user is None or _m_info(table)["visibility"] != "private" or _m_admin(user, table):
        return True
    return row.get("user_id") in (None, user["id"])


def _m_refuse(table: str, act: str):
    """"You can only edit your own posts.": the document's answer to somebody else's record."""
    said = (((MASTER_APP.get("spec") or {}).get("messages") or {}).get(table) or {}).get("forbidden") or {}
    if act in said:
        raise HTTPException(*said[act])


def _m_get(table: str, row_id: Any, user: Optional[Dict[str, Any]], act: str = "") -> Dict[str, Any]:
    row = _m_row(table, row_id)
    if row is not None and not _m_visible(table, row, user):
        _m_refuse(table, act)
    if row is None or not _m_visible(table, row, user):
        said = ((MASTER_APP.get("spec") or {}).get("messages") or {}).get(table) or {}
        name = _m_name(table)
        if MASTER_APP.get("spec") is not None and name.endswith(("lar", "ler")):  # "Araç bulunamadı", not "Araçlar"
            name = name[:-3]
        raise HTTPException(404, said.get("not_found") or _m_t(f"{name} bulunamadı", f"{_m_singular(_m_name(table))} not found"))
    return row


def _m_own(row: Dict[str, Any], user: Optional[Dict[str, Any]], table: str = "", act: str = ""):
    if user is not None and row.get("user_id") not in (None, user["id"]) and not _m_admin(user):
        _m_refuse(table, act)
        raise HTTPException(403, _m_t("Bu kayıt size ait değil", "This record is not yours"))


def _m_now(field: str) -> str:
    if field.endswith("_at") or "time" in field:
        return datetime.now().isoformat(timespec="seconds")
    return date.today().isoformat()


def _m_is_date(field: str, kind: str) -> bool:
    return kind == "TEXT" and ("date" in field or field.endswith("_at") or "tarih" in field or "time" in field
                               or field in ("due", "deadline", "until"))


class _Rows(list):
    """A page of a list that still knows how many rows there are."""
    total = None


def _m_number(value: Any) -> Any:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _m_check(table: str, data: Dict[str, Any], given: Optional[Dict[str, Any]] = None):
    """The requirement's value rules ("Rating must be between 1 and 5"); on an edit only for the sent fields."""
    for rule in (MASTER_APP.get("checks") or {}).get(table) or []:
        if (given is None or rule["field"] in given or rule.get("than") in given) and _m_breaks(rule, data):
            raise HTTPException(rule["status"], rule["message"])


def _m_present(table: str, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rows for the page: the linked thing's name first (loan -> book: "Sefiller"), held / free state on
    things that can be borrowed, who added a shared record; never passwords or tokens."""
    info = _m_info(table)
    holders = [(link, fk) for link, li in MASTER_APP["tables"].items() if li["exclusive"]
               for fk, target in li["links"].items() if target == table]
    names: Dict[Any, Any] = {}
    out = []
    for row in rows:
        row = {k: v for k, v in dict(row).items() if k not in ("password", "password_hash", "token")}
        view: Dict[str, Any] = {"id": row.get("id")}
        for fk, target in info["links"].items():
            key = _m_singular(target)
            main = _m_info(target).get("main")
            if row.get(fk) is not None and main and key not in row:
                if (target, row[fk]) not in names:
                    found = _m_row(target, row[fk])
                    names[(target, row[fk])] = found.get(main) if found else None
                if names[(target, row[fk])] is not None:
                    view[key] = names[(target, row[fk])]
        view.update(row)
        for field in info.get("bools") or ():
            if view.get(field) is not None:
                view[field] = bool(view[field])
        if MASTER_APP.get("spec") is not None:  # the document's answer shape: nothing it does not show
            out.append({k: v for k, v in view.items() if k in row and (k != "user_id" or "user_id" in info["shown"])
                        and k != info.get("quiet")})
            continue
        if holders and not info.get("state"):
            held = None
            for link, fk in holders:
                active = [r for r in query(f"SELECT * FROM {link} WHERE {fk} = ?", (row.get("id"),))
                          if _m_active(link, r)]
                if active:
                    held = _m_info(link).get("held") or "kullanımda"
            view["durum"] = held or "müsait"
        if MASTER_APP["auth"] and info["visibility"] == "shared" and row.get("user_id") is not None:
            if ("user", row["user_id"]) not in names:
                found = query("SELECT username FROM users WHERE id = ?", (row["user_id"],))
                names[("user", row["user_id"])] = found[0]["username"] if found else None
            if names[("user", row["user_id"])]:
                view["ekleyen"] = names[("user", row["user_id"])]
        out.append(view)
    return out


def m_list(table: str, authorization: Optional[str], filters: Optional[Dict[str, Any]] = None,
           search: Any = None, mine: bool = False, where: Optional[Dict[str, Any]] = None,
           all_users: bool = False, order: Optional[str] = None, limit: Optional[int] = None,
           rank: Optional[Dict[str, Any]] = None, search_on: Optional[str] = None,
           filter_error: Optional[str] = None) -> List[Dict[str, Any]]:
    """Shared tables: every row for every user. Private tables (and "mine"): the user's own rows."""
    user = m_viewer(authorization)
    info = _m_info(table)
    cols = _columns(table)
    if filter_error:  # 17 Dec: "?severity=urgent -> 400 Severity must be one of: ..." (the document's words)
        for rule in (MASTER_APP.get("checks") or {}).get(table) or []:
            value = (filters or {}).get(rule["field"])
            if rule["kind"] == "one_of" and value not in (None, "") and str(value).strip().lower() not in [
                    str(v).lower() for v in rule.get("values") or []]:
                raise HTTPException(400, filter_error)
    sql, args = [], []
    if user is not None and not all_users and (mine or info["visibility"] == "private") and not _m_admin(user, table):
        sql.append("user_id = ?")
        args.append(user["id"])
    for key, value in (where or {}).items():
        if value is not None and key in cols:
            sql.append(f"{key} = ?")
            args.append(value)
    ask = {k: v for k, v in (filters or {}).items() if v not in (None, "")}
    for key, value in ask.items():
        if key not in cols:
            for word, sign in (("min_", ">="), ("max_", "<="), ("_min", ">="), ("_max", "<="), ("_from", ">="), ("_to", "<=")):
                field = key.replace(word, "", 1)
                if word in key and field in cols:  # ?min_price=10
                    sql.append(f"{field} {sign} ?")
                    args.append(value if _m_number(value) is None else _m_number(value))
            continue
        if info["fields"].get(key, "TEXT") == "TEXT":
            sql.append(f"{key} LIKE ?")
            args.append(f"%{value}%")
        else:
            sql.append(f"{key} = ?")
            args.append(value)
    if isinstance(search, str):
        search = search.strip()  # 17 Dec: "it is trimmed"
    if search not in (None, ""):
        text = [c for c, kind in info["fields"].items() if kind == "TEXT" and c in cols and c != info.get("state")
                and not _m_is_date(c, kind)]
        if search_on == "main" and info.get("main") in cols:  # "matched ... on the bug name", not the description
            text = [info["main"]]
        if text:
            sql.append("(" + " OR ".join(f"{c} LIKE ?" for c in text) + ")")
            args += [f"%{search}%"] * len(text)
    rows = query(f"SELECT * FROM {table}" + (" WHERE " + " AND ".join(sql) if sql else "") + " ORDER BY id DESC",
                 tuple(args))
    if order == "main" and info.get("main"):  # 11 Dec: the order and the length the document asks for
        rows.sort(key=lambda r: str(r.get(info["main"]) or "").casefold())
    if rank and rank.get("field") in cols:  # 17 Dec: "by severity (critical, high, normal, trivial), then by name"
        levels = [str(v).lower() for v in rank.get("values") or []]
        rows.sort(key=lambda r: levels.index(str(r.get(rank["field"])).lower())
                  if str(r.get(rank["field"])).lower() in levels else len(levels))
    by = str(ask.get("sort") or ask.get("sort_by") or ask.get("order_by") or "")
    down = by.startswith("-") or str(ask.get("order") or ask.get("sort_order") or ask.get("direction") or "").lower() == "desc"
    by = by.lstrip("-")
    by = by if by in cols else (MASTER_APP.get("columns") or {}).get(by, by)  # ?sort=dueDate
    if by in cols:  # ?sort=price&order=desc
        rows.sort(key=lambda r: (r.get(by) is not None, _m_number(r.get(by)) or 0.0, str(r.get(by) or "").casefold()),
                  reverse=down)
    total = len(rows)
    size = next((int(_m_number(ask[k]) or 0) for k in ("limit", "page_size", "per_page", "size")
                 if k in ask and k not in cols), 0)
    page = max(int(_m_number(ask.get("page")) or 1), 1) if "page" not in cols else 1
    skip = max(int(_m_number(ask.get("offset")) or 0), 0) if "offset" not in cols else 0
    if size <= 0 and "page" in ask and "page" not in cols:
        size = 10
    if size > 0:
        skip = skip or (page - 1) * size
        rows = rows[skip:skip + size]
    out = _Rows(_m_present(table, rows[:limit] if limit else rows))
    out.total = len(out) if limit else total
    return out


def m_total(rows: List[Dict[str, Any]]) -> int:
    total = getattr(rows, "total", None)
    return len(rows) if total is None else total


def m_sum(rows: List[Dict[str, Any]], field: str) -> Any:
    total = round(sum(_m_number(r.get(field)) or 0 for r in rows), 2)
    return int(total) if total == int(total) else total


def _m_amount(info: Dict[str, Any]) -> str:
    """The number of a record a sum is about: its amount / price, else its first number."""
    numbers = [f for f, kind in info["fields"].items() if kind in ("INTEGER", "REAL") and f not in (info.get("bools") or ())
               and f not in info["links"] and f not in ("id", "user_id")]
    return next((f for w in ("amount", "tutar", "total", "toplam", "price", "fiyat", "cost", "ucret") for f in numbers if w in f),
                next(iter(numbers), ""))


def m_groups(table: Optional[str], by: str, numbers: Dict[str, str], authorization: Optional[str]) -> List[Dict[str, Any]]:
    """One row per category: [{"category": "food", "total": 250.5, "count": 3}]."""
    user = m_viewer(authorization)
    if table is None or by not in _m_info(table)["fields"]:
        table = next((t for t, i in MASTER_APP["tables"].items() if by in i["fields"]), table)
    info = _m_info(table)
    mine = user is not None and info["visibility"] == "private"
    rows = query(f"SELECT * FROM {table}" + (" WHERE user_id = ?" if mine else ""), (user["id"],) if mine else ())
    out = []
    for value in sorted({str(r.get(by) or "") for r in rows}):
        part, line = [r for r in rows if str(r.get(by) or "") == value], {by: value}
        for key, how in numbers.items():
            field = key if key in info["fields"] else _m_amount(info)
            total = m_sum(part, field) if field else 0
            line[key] = len(part) if how == "count" or not field else total if how == "sum" else round(total / len(part), 2)
        out.append(line)
    return out


def m_stats(table: Optional[str], keys: List[str], authorization: Optional[str], parent: Any = None,
            sums: Any = ()) -> Dict[str, Any]:
    """The document's summary numbers ({"total": 3, "done": 1, "average_rating": 4.5}) from the records; with
    a parent id (GET /students/{id}/average) from the records that belong to it."""
    user = m_viewer(authorization)
    child, fk = None, None
    if parent is not None:
        _m_get(table, parent, user)
        child, fk = next(((t, k) for t, i in MASTER_APP["tables"].items() for k, v in i["links"].items() if v == table),
                         (None, None))

    def rows_of(name):
        if parent is not None:
            return query(f"SELECT * FROM {name} WHERE {fk if name == child else 'id'} = ?", (parent,))
        mine = user is not None and _m_info(name)["visibility"] == "private"
        return query(f"SELECT * FROM {name}" + (" WHERE user_id = ?" if mine else ""), (user["id"],) if mine else ())

    fill_words = ("total", "count", "number", "num", "sum", "average", "avg", "mean", "ortalama", "toplam", "of", "all",
                  "adet", "sayi", "sayisi", "kayit", "max", "min", "highest", "lowest", "maximum", "minimum", "largest", "en", "yuksek", "dusuk")
    out: Dict[str, Any] = {}
    for key in keys:
        word = "".join("_" + c.lower() if c.isupper() else c for c in key).strip("_").lower()
        named = next((t for t in sorted(MASTER_APP["tables"], key=len, reverse=True)
                      if t in word or _m_singular(t) in word.split("_")), None)
        base = (child or table) if parent is not None else named or table or next(iter(MASTER_APP["tables"]), None)
        if base is None:
            out[key] = 0
            continue
        info, rows = _m_info(base), rows_of(base)
        parts = [p for p in word.replace(base, "").split("_") if p and p != _m_singular(base)]
        average = any(p in ("average", "avg", "mean", "ortalama") for p in parts)
        edge = max if {"max", "highest", "maximum", "largest", "yuksek"} & set(parts) else min if (
            {"min", "lowest", "minimum", "dusuk"} & set(parts)) else None
        counts = any(p in ("count", "adet", "sayi", "sayisi", "number", "num") for p in parts)
        group = next((f for f in info["fields"] if word in (f"by_{f}", f"per_{f}", f"{f}s", f[:-1] + "ies", f"{f}ler", f"{f}lar",
                                                             f"{f}_totals", f"{f}ye_gore", f"{f}ya_gore")), None)
        if group:  # {"by_category": {"food": 100.0}}
            out[key] = {line[group]: line["n"] for line in m_groups(base, group, {"n": "sum" if key in sums else "count"}, authorization)}
            continue
        rest = "_".join(p for p in parts if p not in fill_words)
        flags = list(info.get("bools") or ())
        if not rest and (edge or (key in sums and not counts)):
            rest = _m_amount(info)
        if not rest and (average or (parent is not None and any(p in ("total", "sum", "toplam") for p in parts))):
            rest = next((f for f, kind in info["fields"].items() if kind in ("INTEGER", "REAL") and f not in flags
                         and f not in info["links"] and f not in ("id", "user_id")), "")
        if rest in info["fields"] and info["fields"][rest] in ("INTEGER", "REAL") and rest not in flags:
            numbers = [_m_number(r.get(rest)) for r in rows if _m_number(r.get(rest)) is not None]
            value = round((edge(numbers) if numbers else 0) if edge else sum(numbers) / len(numbers) if average and numbers
                          else sum(numbers), 2)
            out[key] = int(value) if value == int(value) else value
            continue
        if not rest:
            out[key] = len(rows)
            continue
        spoken = rest.replace("_", " ")
        texts = [f for f, kind in info["fields"].items() if kind == "TEXT"]
        match = [r for r in rows if any(str(r.get(f) or "").casefold().replace("_", " ").replace("-", " ") == spoken
                                        for f in texts)]
        if not match and flags:
            flag = next((f for f in flags if f.replace("is_", "") == rest), None)
            if flag or rest in ("done", "completed", "finished", "closed"):
                match = [r for r in rows if r.get(flag or flags[0])]
            elif rest in ("pending", "open", "active", "remaining", "incomplete", "todo", "unfinished"):
                match = [r for r in rows if not r.get(flags[0])]
        elif not match and rest == "today":
            match = [r for r in rows if any(str(r.get(f) or "").startswith(date.today().isoformat()) for f in texts)]
        out[key] = len(match)
    return out


def m_logout(authorization: Optional[str], answer: Any) -> Any:
    user = m_viewer(authorization)
    if user is not None:
        with DB_LOCK:
            db.execute("UPDATE users SET token = NULL WHERE id = ?", (user["id"],))
            db.commit()
    return answer


def m_get(table: str, row_id: Any, authorization: Optional[str]) -> Dict[str, Any]:
    user = m_viewer(authorization)
    return _m_present(table, [_m_get(table, row_id, user)])[0]


def _m_check_link(table: str, data: Dict[str, Any], user: Optional[Dict[str, Any]]):
    info = _m_info(table)
    for fk, target in info["links"].items():
        if data.get(fk) in (None, ""):
            raise HTTPException((MASTER_APP.get("spec") or {}).get("invalid", 422),
                                _m_t(f"{fk} gerekli", f"{fk} is required"))
        _m_get(target, data[fk], user)  # the thing exists (and the user may see it)
        active = [r for r in query(f"SELECT * FROM {table} WHERE {fk} = ?", (data[fk],)) if _m_active(table, r)]
        mine = user is not None and any(r.get("user_id") == user["id"] for r in active)
        if any(g["kind"] == "overlap" and g["table"] == table for g in MASTER_APP.get("guards") or []):
            continue  # a room is booked for a period, not until it is given back
        taken = (((MASTER_APP.get("spec") or {}).get("messages") or {}).get(table) or {}).get("taken")
        if taken and ((info["exclusive"] and active) or (info["membership"] and mine)):
            raise HTTPException(*taken)
        if info["exclusive"] and active:
            raise HTTPException(409, _m_t("Bu kayıt zaten sizde", "You already have this record") if mine else
                                _m_t(f"Bu kayıt şu an {info.get('held') or 'kullanımda'}", "This record is not available now"))
        if info["membership"] and mine:
            raise HTTPException(409, _m_t("Bu işlemi bu kayıt için zaten yaptınız", "You already did this for this record"))


def _m_totals(table: str, data: Dict[str, Any], old: Optional[Dict[str, Any]] = None):
    """total_price = price x quantity when the document shows it but nobody sends it (an order of a menu item)."""
    info, whole = _m_info(table), dict(old or {}, **data)
    if old is not None and not any(k in data for k in list(info["links"]) + ["quantity", "adet", "count", "price", "fiyat"]):
        return
    field = next((f for f, kind in info["fields"].items() if kind in ("INTEGER", "REAL") and f not in data
                  and any(w in f for w in ("total", "toplam", "tutar", "subtotal"))), None)
    amount = next((_m_number(whole.get(f)) for f in ("quantity", "qty", "adet", "miktar", "count", "seats", "nights")
                   if _m_number(whole.get(f)) is not None), None)
    if field is None or amount is None or field not in _columns(table):
        return
    sources = [whole] + [_m_row(target, whole[fk]) or {} for fk, target in info["links"].items() if whole.get(fk)]
    price = next((_m_number(s[f]) for s in sources for f in s if f != field and _m_number(s.get(f)) is not None
                  and any(w in f for w in ("price", "fiyat", "ucret", "cost", "fee"))), None)
    if price is not None:
        total = round(price * amount, 2)
        data[field] = int(total) if info["fields"][field] == "INTEGER" else total


def m_bump(table: str, row_id: Any, field: str, step: int, authorization: Optional[str]) -> Dict[str, Any]:
    """POST /quotes/{id}/like: the counter of the record goes up (or down) by one."""
    _m_get(table, row_id, m_viewer(authorization))
    with DB_LOCK:
        db.execute(f"UPDATE {table} SET {field} = MAX(COALESCE({field}, 0) + ?, 0) WHERE id = ?", (step, row_id))
        db.commit()
    return m_get(table, row_id, authorization)


def m_random(table: str, authorization: Optional[str]) -> Dict[str, Any]:
    rows = m_list(table, authorization)
    if not rows:
        said = ((MASTER_APP.get("spec") or {}).get("messages") or {}).get(table) or {}
        raise HTTPException(404, said.get("not_found") or _m_t("Henüz kayıt yok", "Nothing here yet"))
    return rows[int(time.time() * 1000) % len(rows)]


def _m_check_unique(table: str, data: Dict[str, Any], own_id: Any = None):
    """ "isbn: unique" in the document: no second record with the same value."""
    for rule in (MASTER_APP.get("checks") or {}).get(table) or []:
        value = data.get(rule["field"])
        if rule["kind"] != "unique" or value is None or str(value).strip() == "" or rule["field"] not in _columns(table):
            continue
        rows = query(f"SELECT id FROM {table} WHERE lower({rule['field']}) = lower(?)", (str(value).strip(),))
        if any(str(r["id"]) != str(own_id) for r in rows):
            raise HTTPException(rule["status"], rule["message"])


def m_create(table: str, data: Dict[str, Any], authorization: Optional[str]) -> Dict[str, Any]:
    user = m_viewer(authorization)
    info = _m_info(table)
    data = {k: v for k, v in (data or {}).items() if k not in ("id", "user_id")}
    main = info.get("main")
    spec = MASTER_APP.get("spec") or {}
    said = (spec.get("messages") or {}).get(table) or {}  # 11 Dec: the document's own error messages
    if (not info["links"] or said.get("empty")) and main and main in info["fields"]             and str(data.get(main) or "").strip() == "":
        raise HTTPException(spec.get("invalid", 422), said.get("empty") or next((
            r["message"] for r in (MASTER_APP.get("checks") or {}).get(table) or [] if r["field"] == main and r["kind"] == "required"),
            _m_t(f"{main} boş olamaz", f"{main} cannot be empty")))
    if spec:  # 17 Dec: "spaces are removed from the bug name and from the description" (every text value)
        data = {k: v.strip() if isinstance(v, str) else v for k, v in data.items()}
    _m_check(table, data)
    limit = said.get("too_long")
    if limit and main and len(str(data.get(main) or "")) > limit[0]:
        raise HTTPException(spec.get("invalid", 400), limit[1])
    with _M_LOCK:
        if info["links"]:
            _m_check_link(table, data, user)
        _m_check_unique(table, data)
        _m_totals(table, data)
        spent = _m_guards(table, data)
        same = [f for f in (spec.get("unique") or {}).get(table) or [] if f in _columns(table)]
        if same and any(_m_active(table, r) for r in query(
                f"SELECT * FROM {table} WHERE " + " AND ".join(f"lower({f}) = lower(?)" for f in same),
                tuple(str(data.get(f) if data.get(f) is not None else "") for f in same))):
            raise HTTPException(said.get("duplicate_status") or 409,
                                said.get("duplicate") or _m_t("Bu kayıt zaten var.", "This record already exists."))
        cap = (MASTER_APP.get("limits") or {}).get(table)
        if cap and user is not None and sum(1 for r in query(f"SELECT * FROM {table} WHERE user_id = ?", (user["id"],))
                                            if _m_active(table, r)) >= cap["max"]:
            raise HTTPException(cap["status"], cap["message"])
        if user is not None:
            data["user_id"] = user["id"]
            if said.get("owner") and not data.get(said["owner"][0]):  # {"author": "ali"}
                data[said["owner"][0]] = user.get(said["owner"][1]) or user.get("username")
        if info.get("state") and not data.get(info["state"]):
            data[info["state"]] = said.get("active") or MASTER_ACTIVE
        for field, choices in (said.get("tally") or {}).items():  # a new poll starts with no votes
            if isinstance(data.get(choices), list) and data.get(field) is None:
                data[field] = [0] * len(data[choices])
        for field, value in (said.get("defaults") or {}).items():
            if data.get(field) is None:
                data[field] = value
        for field, kind in info["fields"].items():
            if field in data or not _m_is_date(field, kind):
                continue
            if any(w in field for w in ("return", "iade", "cancel", "iptal", "end", "complet", "finish", "done")):
                continue  # written when the loan is returned / the booking is cancelled
            if info.get("lends") and any(w in field for w in ("due", "until", "deadline", "son")):
                data[field] = (date.today() + timedelta(days=14)).isoformat()
            elif any(w in field for w in ("created", "added", "borrow", "loan", "start", "join", "order", "book", "_at")):
                data[field] = _m_now(field)
        _m_fill_required(table, data)
        row = insert(table, data)
        for target, field, amount, target_id in spent:  # an order takes its products out of the stock
            with DB_LOCK:
                db.execute(f"UPDATE {target} SET {field} = {field} - ? WHERE id = ?", (amount, target_id))
                db.commit()
    return _m_present(table, [row])[0]


def _m_guards(table: str, data: Dict[str, Any], own_id: Any = None) -> List[Any]:
    """"This event is full", "Not enough stock": refuses the new row; returns what it takes from the stock."""
    spent = []
    for g in MASTER_APP.get("guards") or []:
        if g["table"] != table or g["kind"] == "in_use":
            continue
        if g["kind"] == "overlap":
            begin, end = str(data.get(g["from"]) or ""), str(data.get(g["to"]) or "")
            for r in query(f"SELECT * FROM {table} WHERE {g['fk']} = ?", (data.get(g["fk"]),)):
                if r.get("id") == own_id or not _m_active(table, r) or (g.get("day") and r.get(g["day"]) != data.get(g["day"])):
                    continue
                if begin and end and begin < str(r.get(g["to"]) or "") and end > str(r.get(g["from"]) or ""):
                    raise HTTPException(g["status"], g["message"])
            continue
        if own_id is not None:
            continue
        if g["kind"] == "room":  # "the car park has 20 spots"
            if sum(1 for r in query(f"SELECT * FROM {table}") if _m_active(table, r)) >= g["max"]:
                raise HTTPException(g["status"], g["message"])
            continue
        thing = _m_row(g["target"], data.get(g["fk"])) or {}
        room = _m_number(thing.get(g["field"]))
        if room is None:
            continue
        amount = (_m_number(data.get(g["amount"])) if g.get("amount") else None) or 1
        if g["kind"] == "capacity":
            room -= sum((_m_number(r.get(g["amount"])) if g.get("amount") else None) or 1 for r in query(
                f"SELECT * FROM {table} WHERE {g['fk']} = ?", (thing["id"],)) if _m_active(table, r))
        else:
            spent.append((g["target"], g["field"], amount, thing["id"]))
        if amount > room:
            raise HTTPException(g["status"], g["message"])
    return spent


def _m_stock_moves(table: str, row: Dict[str, Any], sign: int, amounts: Optional[Dict[str, float]] = None):
    """12 Dec: a cancelled / deleted order puts its products back (+1), a changed quantity moves the difference."""
    for g in MASTER_APP.get("guards") or []:
        if g["table"] != table or g["kind"] != "stock" or row.get(g["fk"]) is None:
            continue
        amount = (amounts or {}).get(g["amount"]) if amounts is not None else (
            (_m_number(row.get(g["amount"])) if g.get("amount") else None) or 1)
        if amount:
            with DB_LOCK:
                db.execute(f"UPDATE {g['target']} SET {g['field']} = {g['field']} + ? WHERE id = ?", (sign * amount, row[g["fk"]]))
                db.commit()


def _m_gives_back(word: Any) -> bool:
    """"cancel" / "iade" undo an order; "complete" / "delivered" do not."""
    return any(w in str(word or "").lower() for w in ("cancel", "iptal", "iade", "return", "refund", "reject", "redd"))


def _m_fill_required(table: str, data: Dict[str, Any]):
    """4 Dec: the Database agent's schema.sql can make a column NOT NULL that the user does not fill (loans.
    return_date NOT NULL in the library run: every borrow answered 500). Such columns get a sensible value."""
    with DB_LOCK:
        columns = db.execute(f"PRAGMA table_info({table})").fetchall()
    exclusive = _m_info(table).get("lends")
    for col in columns:
        name, kind, notnull, default, pk = col[1], str(col[2] or "").upper(), col[3], col[4], col[5]
        if not notnull or pk or default is not None or data.get(name) is not None:
            continue
        if "INT" in kind or "BOOL" in kind:
            data[name] = 0
        elif any(t in kind for t in ("REAL", "FLOA", "DOUB", "NUM", "DEC")):
            data[name] = 0.0
        elif _m_is_date(name, "TEXT") or "DATE" in kind or "TIME" in kind:
            due = exclusive and any(w in name for w in ("due", "return", "iade", "until", "son"))
            data[name] = (date.today() + timedelta(days=14)).isoformat() if due else _m_now(name)
        else:
            data[name] = ""


def m_update(table: str, row_id: Any, data: Dict[str, Any], authorization: Optional[str]) -> Dict[str, Any]:
    user = m_viewer(authorization)
    row = _m_get(table, row_id, user, "update")
    _m_own(row, user, table, "update")
    cols = _columns(table)
    data = {k: v for k, v in (data or {}).items() if k in cols and k not in ("id", "user_id") and v is not None}
    main, spec = _m_info(table).get("main"), MASTER_APP.get("spec") or {}
    if spec and main in data and str(data[main]).strip() == "":
        said = (spec.get("messages") or {}).get(table) or {}
        raise HTTPException(spec.get("invalid", 422),
                            said.get("empty") or next((
            r["message"] for r in (MASTER_APP.get("checks") or {}).get(table) or [] if r["field"] == main and r["kind"] == "required"),
            _m_t(f"{main} boş olamaz", f"{main} cannot be empty")))
    _m_check(table, dict(row, **data), data)
    _m_check_unique(table, data, row_id)
    _m_guards(table, dict(row, **data), row["id"])
    changed = {}
    for g in MASTER_APP.get("guards") or []:
        new = _m_number(data.get(g.get("amount") or ""))
        if g["table"] == table and g["kind"] == "stock" and new is not None:  # 2 pens become 5: three more from the stock
            changed[g["amount"]] = new - (_m_number(row.get(g["amount"])) or 0)
            room = _m_number((_m_row(g["target"], row.get(g["fk"])) or {}).get(g["field"]))
            if room is not None and changed[g["amount"]] > room:
                raise HTTPException(g["status"], g["message"])
    state = _m_info(table).get("state")
    _m_totals(table, data, row)
    if data:
        with DB_LOCK:
            db.execute(f"UPDATE {table} SET {', '.join(k + ' = ?' for k in data)} WHERE id = ?",
                       [_m_json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v
                        for v in data.values()] + [row_id])
            db.commit()
        if changed:
            _m_stock_moves(table, row, -1, changed)
        if state and _m_gives_back(data.get(state)) and not _m_gives_back(row.get(state)):  # PUT {"status": "cancelled"}
            _m_stock_moves(table, dict(row, **data), 1)
    return m_get(table, row_id, authorization)


def m_delete(table: str, row_id: Any, authorization: Optional[str]) -> Dict[str, Any]:
    user = m_viewer(authorization)
    row = _m_get(table, row_id, user, "delete")
    _m_own(row, user, table, "delete")
    for g in MASTER_APP.get("guards") or []:
        if g["kind"] == "in_use" and g["target"] == table and any(  # "A borrowed book cannot be deleted."
                _m_active(g["table"], r) for r in query(f"SELECT * FROM {g['table']} WHERE {g['fk']} = ?", (row_id,))):
            raise HTTPException(g["status"], g["message"])
    with DB_LOCK:
        if MASTER_APP.get("spec") is not None:  # a post's comments go with the post
            for child, info in MASTER_APP["tables"].items():
                for fk in [k for k, target in info["links"].items() if target == table and child != table
                           and k in info.get("owned", info["links"])]:
                    db.execute(f"DELETE FROM {child} WHERE {fk} = ?", (row_id,))
        db.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
        db.commit()
    if _m_active(table, row):
        _m_stock_moves(table, row, 1)
    said = ((MASTER_APP.get("spec") or {}).get("messages") or {}).get(table) or {}
    return dict(said["deleted"]) if said.get("deleted") else {"deleted": row_id}


def m_link(table: str, fk: str, target_id: Any, data: Dict[str, Any], authorization: Optional[str]) -> Dict[str, Any]:
    """Borrow / join / rate a thing: a new row in the link table (loans: book_id = the path id)."""
    return m_create(table, dict(data or {}, **{fk: target_id}), authorization)


def _m_set_state(table: str, row: Dict[str, Any], verb: str, label: str, sets: Optional[List[str]] = None) -> Dict[str, Any]:
    info = _m_info(table)
    changes: Dict[str, Any] = {f: 1 for f in sets or ()}  # the document's answer shows them as true
    if info.get("state"):
        changes[info["state"]] = label
    stems = MASTER_STEMS.get(verb) or (verb[:5],)
    for field, kind in info["fields"].items():
        if field in changes or field == "user_id" or field in info["links"]:
            continue
        if any(s in field for s in stems):
            if _m_is_date(field, kind):
                changes[field] = _m_now(field)
            elif kind == "INTEGER":
                changes[field] = 1
    cols = _columns(table)
    changes = {k: v for k, v in changes.items() if k in cols}
    if changes:
        with DB_LOCK:
            db.execute(f"UPDATE {table} SET {', '.join(k + ' = ?' for k in changes)} WHERE id = ?",
                       list(changes.values()) + [row["id"]])
            db.commit()
        if _m_gives_back(verb) and not _m_gives_back(row.get(info.get("state") or "")):
            _m_stock_moves(table, row, 1)
    return _m_present(table, [_m_row(table, row["id"])])[0]


def m_close(table: str, row_id: Any, verb: str, label: str, authorization: Optional[str]) -> Dict[str, Any]:
    """Return a loan / cancel a booking: the same row gets its state and date, no new row."""
    user = m_viewer(authorization)
    with _M_LOCK:
        row = _m_get(table, row_id, user)
        _m_own(row, user)
        if not _m_active(table, row):
            said = ((MASTER_APP.get("spec") or {}).get("messages") or {}).get(table) or {}
            if said.get("closed"):
                raise HTTPException(*said["closed"])
            raise HTTPException(409, _m_t(f"Bu kayıt zaten {row.get(_m_info(table).get('state'))}", "This record is already closed"))
        return _m_set_state(table, row, verb, label)


def m_close_via(table: str, fk: str, target_id: Any, verb: str, label: str,
                authorization: Optional[str]) -> Dict[str, Any]:
    """POST /books/{id}/return: the user's active loan of that book is closed."""
    user = m_viewer(authorization)
    with _M_LOCK:
        rows = [r for r in query(f"SELECT * FROM {table} WHERE {fk} = ? ORDER BY id DESC", (target_id,))
                if _m_active(table, r) and (user is None or r.get("user_id") in (None, user["id"]))]
        if not rows:
            raise HTTPException(404, _m_t("Bu kayıt için açık bir işleminiz yok", "You have no open action for this record"))
        return _m_set_state(table, rows[0], verb, label)


def m_state(table: str, row_id: Any, verb: str, label: str, authorization: Optional[str],
            sets: Optional[List[str]] = None) -> Dict[str, Any]:
    """Complete a task / approve an order: the row's state (and its done / date field) changes."""
    user = m_viewer(authorization)
    row = _m_get(table, row_id, user)
    _m_own(row, user)
    said = ((MASTER_APP.get("spec") or {}).get("messages") or {}).get(table) or {}
    if said.get("closed") and row.get(_m_info(table).get("state")) == label:  # "Ticket is already closed."
        raise HTTPException(*said["closed"])
    if said.get("closed") and sets and all(row.get(f) for f in sets):  # "Task is already completed."
        raise HTTPException(*said["closed"])
    return _m_set_state(table, row, verb, label, sets)


def m_toggle(table: str, row_id: Any, authorization: Optional[str]) -> Dict[str, Any]:
    """PATCH /tasks/{id}/toggle: done becomes not done and the other way round."""
    user = m_viewer(authorization)
    row = _m_get(table, row_id, user)
    _m_own(row, user)
    flags = [f for f in _m_info(table).get("bools") or () if f in _columns(table)]
    if flags:
        with DB_LOCK:
            db.execute(f"UPDATE {table} SET {flags[0]} = ? WHERE id = ?", (0 if row.get(flags[0]) else 1, row_id))
            db.commit()
    return m_get(table, row_id, authorization)


def m_tally(table: str, row_id: Any, field: str, choices: str, value: Any, wrong: Optional[str],
            authorization: Optional[str]) -> Dict[str, Any]:
    """POST /polls/{id}/vote {"option": "Tea"}: one more vote at the option's place."""
    row = _m_get(table, row_id, m_viewer(authorization))
    options = row.get(choices) if isinstance(row.get(choices), list) else []
    at = options.index(value) if value in options else value if type(value) is int and 0 <= value < len(options) else None
    if at is None:
        raise HTTPException((MASTER_APP.get("spec") or {}).get("invalid", 400),
                            wrong or _m_t("Geçersiz seçim.", "Unknown choice."))
    counts = row.get(field) if isinstance(row.get(field), list) else []
    counts = (counts + [0] * len(options))[:len(options)]
    counts[at] += 1
    with DB_LOCK:
        db.execute(f"UPDATE {table} SET {field} = ? WHERE id = ?", (_m_json.dumps(counts), row_id))
        db.commit()
    return m_get(table, row_id, authorization)


def m_unlink(table: str, fk: str, target_id: Any, authorization: Optional[str]) -> Dict[str, Any]:
    user = m_viewer(authorization)
    rows = [r for r in query(f"SELECT * FROM {table} WHERE {fk} = ?", (target_id,))
            if user is None or r.get("user_id") in (None, user["id"])]
    if not rows:
        raise HTTPException(404, _m_t("Bu kayıt için bir işleminiz yok", "You have no action for this record"))
    with DB_LOCK:
        db.execute(f"DELETE FROM {table} WHERE id IN ({', '.join('?' for _ in rows)})", [r["id"] for r in rows])
        db.commit()
    for r in rows:
        if _m_active(table, r):
            _m_stock_moves(table, r, 1)
    return {"deleted": [r["id"] for r in rows]}


def m_me(authorization: Optional[str]) -> Dict[str, Any]:
    user = m_viewer(authorization) or {}
    shown = (MASTER_APP.get("spec") or {}).get("me")
    return {k: user.get(k) for k in shown} if shown else user


def m_summary(authorization: Optional[str]) -> Dict[str, Any]:
    m_viewer(authorization)
    return {table: query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"] for table in MASTER_APP["tables"]}


def _m_ensure_columns():
    """The columns these helpers use (user_id, link fields, the state column) exist even when the file's own
    setup or the Database agent's schema left them out."""
    with DB_LOCK:
        for table, info in MASTER_APP["tables"].items():
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY AUTOINCREMENT)")
            have = {r[1] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
            for column, kind in info["fields"].items():
                if column not in have:
                    try:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                    except sqlite3.Error:
                        pass
        db.commit()
'''


def _raw_errors(contract: Dict[str, Any], ep: Dict[str, Any]) -> List[int]:
    key = route_key(ep.get("method"), ep.get("path"))
    for raw in contract.get("endpoints") or []:
        if isinstance(raw, dict) and route_key(raw.get("method"), raw.get("path")) == key:
            return list(raw.get("errors") or [])
    return []


def _raw_endpoint(contract: Dict[str, Any], ep: Dict[str, Any]) -> Dict[str, Any]:
    key = route_key(ep.get("method"), ep.get("path"))
    return next((r for r in contract.get("endpoints") or [] if isinstance(r, dict)
                 and route_key(r.get("method"), r.get("path")) == key), {})


def _spec_state(model: AppModel, ep: Dict[str, Any]) -> Optional[str]:
    """The state value the document's response example of this endpoint shows ("open" after add, "closed")."""
    table = model.tables.get(ep.get("link") or ep.get("table")) or {}
    state = table.get("state_field")
    value = (_raw_endpoint(model.contract, ep).get("example") or {}).get(state) if state else None
    return value if isinstance(value, str) and value.strip() else None


def _spec_closed_states(model: AppModel) -> List[str]:
    return [v for v in (_spec_state(model, ep) for ep in model.endpoints if ep.get("role") in ("close", "close_via")) if v]


def _about_other_field(info: Dict[str, Any], text: str) -> bool:
    """The message names a field of the table, but not the main one."""
    named = [x for x in info["fields"] if _field_pattern(x).search(text.lower())]
    return bool(named) and info.get("main") not in named


def _unique_fields(model: AppModel) -> Dict[str, List[str]]:
    """What may not repeat per table: the fields the document's "already ..." case names ("Same doctor at the
    same time" -> doctor_id, date, time), else the main field."""
    out: Dict[str, List[str]] = {}
    for ep in model.endpoints:
        if ep.get("role") != "create" or not ep.get("table"):
            continue
        if any(g["kind"] == "overlap" and g["table"] == ep["table"] for g in model.contract.get("guards") or []):
            continue  # "already booked for these dates" is about the period
        raw = _raw_endpoint(model.contract, ep)
        info = model.tables[ep["table"]]
        case = next((m for m in raw.get("messages") or [] if m.get("kind") == "duplicate"), None)
        if case is None and 409 not in (raw.get("errors") or []):
            continue
        words = f"{(case or {}).get('case', '')} {(case or {}).get('message', '')}".lower()
        sent = [_ident(x) for x in raw.get("request") or []]
        named = [x for x in info["fields"] if x in sent and _field_pattern(x).search(words)]
        if any("time" in x or "saat" in x for x in named):
            named += [x for x in sent if x not in named and ("date" in x or "tarih" in x) and x in info["fields"]]
        if any("email" in x or "code" in x for x in named):
            named = [x for x in named if "email" in x or "code" in x]
        if not named and info["links"]:
            named = [x for x in sent if x in info["links"] or "date" in x or "time" in x]
        out[ep["table"]] = named or ([info["main"]] if info.get("main") else [])
    return out


OWNER_NAMES = ("author", "username", "owner", "user", "created_by", "posted_by", "user_name", "author_name", "added_by", "yazar",
               "kullanici", "kullanici_adi", "ekleyen", "olusturan", "sahip", "sahibi")


def _spec_messages(model: AppModel) -> Dict[str, Dict[str, Any]]:
    """table -> {"empty": msg, "duplicate": msg, "too_long": [limit, msg]} from the create endpoint's document
    error cases (spec_reader.error_messages)."""
    out: Dict[str, Dict[str, Any]] = {}
    for ep in model.endpoints:
        if not ep.get("table"):
            continue
        raw = _raw_endpoint(model.contract, ep)
        said = out.get(ep["table"], {})
        if ep.get("role") == "create" and _spec_state(model, ep):
            said["active"] = _spec_state(model, ep)
        if str(raw.get("method") or "").upper() == "DELETE" and isinstance(raw.get("done_body"), dict):
            said["deleted"] = raw["done_body"]
        info = model.tables[ep["table"]]
        if ep.get("role") == "tally":
            out.setdefault(ep["table"], {}).setdefault("tally", {})[ep["field"]] = ep["choices"]
            for item in raw.get("messages") or []:
                if item.get("kind") == "not_found":
                    out[ep["table"]].setdefault("not_found", str(item.get("message") or ""))
            continue
        if ep.get("role") in ("create", "list", "get") and model.auth:  # {"author": "ali"}: the user's own name
            sent = {_ident(x) for e in model.contract.get("endpoints") or [] if str(e.get("method") or "").upper() in ("POST", "PUT")
                    for x in e.get("request") or [] if isinstance(x, str)}
            account = [_ident(x) for x in (model.contract.get("auth") or {}).get("fields") or []]
            shown_by = next((_ident(k) for k, v in (raw.get("example") or {}).items() if isinstance(v, str) and _ident(k) not in sent
                             and _ident(k) in info["fields"] and _ident(k) in OWNER_NAMES), None)
            if shown_by and "owner" not in said:
                sign_up = next((e.get("example") or {} for e in model.contract.get("endpoints") or []
                                if str(e.get("path") or "").rstrip("/") == (model.auth_paths or ("",))[0]), {})
                value = (raw.get("example") or {}).get(shown_by)
                said["owner"] = [shown_by, next((_ident(k) for k, v in sign_up.items() if v == value and _ident(k) in account),
                                                next((x for x in account if x in ("username", "name", "full_name", "kullanici_adi", "ad")), "username"))]
        if ep.get("role") == "create":  # {"done": false, "votes": 0} in the answer but not in the request
            sent = {_ident(x) for x in raw.get("request") or []}
            defaults = {_ident(k): int(v) for k, v in (raw.get("example") or {}).items()
                        if isinstance(v, (bool, int)) and _ident(k) not in sent and _ident(k) in info["fields"]
                        and not _ident(k).endswith("id") and (isinstance(v, bool) or v == 0)}
            if defaults:
                said["defaults"] = defaults
            stated = (model.contract.get("defaults") or {}).get(ep["table"])
            if stated:  # 12 Dec: "priority (default medium)"
                said["defaults"] = dict(said.get("defaults") or {}, **{k: v for k, v in stated.items() if k in info["fields"]})
        for item in raw.get("messages") or []:
            if not isinstance(item, dict):
                continue
            kind, text = item.get("kind"), str(item.get("message") or "")
            if item.get("status") == 403 and text and ep.get("role") in ("update", "delete", "close", "state", "get", "toggle"):
                said.setdefault("forbidden", {}).setdefault(ep["role"], [403, text])
                continue
            if kind == "too_long" and _about_other_field(info, text):
                continue  # "Comment must be at most 500 characters.": contract["checks"] has it
            if ep.get("role") == "link" and ep.get("link"):  # "This book is already borrowed."
                if kind == "duplicate" and not re.search(r"(?i)more than|at most|maximum|limit|en fazla|en çok", text):
                    out.setdefault(ep["link"], {}).setdefault("taken", [int(item["status"]), text])
                elif kind == "not_found":
                    said.setdefault("not_found", text)
                continue
            if (ep.get("role") in ("close", "close_via", "state") and kind != "not_found"
                    and item.get("status") in (400, 409, 422)):
                said.setdefault("closed", [int(item["status"]), text])
                continue
            if kind == "not_found":
                # "Doctor not found." when adding an appointment is about the doctor, not the appointment
                about = (next((t for t in info["links"].values() if singular(t).replace("_", " ") in text.lower()), None)
                         if ep.get("role") == "create" else None)
                if about:
                    out.setdefault(about, {}).setdefault("not_found", text)
                elif ep.get("role") != "create" or not info["links"]:
                    said.setdefault("not_found", text)
            elif kind == "empty" and _about_other_field(info, text):
                continue  # "Author is required.": its own rule answers that (contract["checks"])
            elif kind == "duplicate" and ep.get("role") == "create":
                said.setdefault("duplicate", text)
                said["duplicate_status"] = int(item.get("status") or 409)
            elif ep.get("role") != "create":
                continue
            elif kind == "too_long" and item.get("limit"):
                said.setdefault("too_long", [int(item["limit"]), str(item.get("message") or "")])
            elif kind in ("empty", "duplicate"):
                said.setdefault(kind, str(item.get("message") or ""))
        if said:
            out[ep["table"]] = said
    return out


def _helpers(model: AppModel) -> str:
    stems = {k: list(v) for k, v in VERB_FIELD_STEMS.items()}
    runtime = model.runtime()
    runtime["lang"] = "en" if model.contract.get("lang") == "en" and model.contract.get("kind") != "tool" else "tr"
    checks: Dict[str, List[Dict[str, Any]]] = {}
    for rule in model.contract.get("checks") or []:
        checks.setdefault(rule["table"], []).append({k: v for k, v in rule.items() if k != "table"})
    runtime["checks"] = checks
    runtime["columns"] = {str(v): k for k, v in (model.contract.get("names") or {}).items()}
    runtime["limits"] = {x["table"]: x for x in model.contract.get("limits") or []}
    if model.contract.get("roles"):
        runtime["roles"] = {k: model.contract["roles"][k] for k in ("name", "sees_all")}
    runtime["guards"] = list(model.contract.get("guards") or [])
    shown = sorted({_ident(k) for ep in model.contract.get("endpoints") or [] if isinstance(ep, dict)
                    for k in (ep.get("example") or {})})
    for entity in model.contract.get("entities") or []:
        table = runtime["tables"].get(_ident(entity.get("table") or entity.get("name")))
        if table is not None and model.contract.get("spec"):
            table["bools"] = [_ident(x["name"]) for x in entity.get("fields") or [] if isinstance(x, dict)
                              and str(x.get("type") or "").lower() in ("boolean", "bool")]
    said = " ".join(str(ep.get("spec") or "") for ep in model.contract.get("endpoints") or [] if isinstance(ep, dict))
    for name, table in runtime["tables"].items():
        table["shown"] = [x for x in shown if x in table["fields"]]
        state = table.get("state")
        if model.contract.get("spec") and state and table["shown"] and not re.search(rf"\b{re.escape(state)}\b", said) and not any(
                ep.get("role") in ("state", "close", "close_via") and name in (ep.get("table"), ep.get("link")) for ep in model.endpoints):
            table["quiet"] = state  # 12 Dec: the Master's own column: the document's answers do not have it
        # whose rows go with this record: a post's comments, a book's loans; not a teacher's courses
        table["owned"] = sorted({fk for ep in model.endpoints if ep.get("role") == "link" and ep.get("link") == name
                                 for fk in [ep.get("fk")] if fk} | {fk for fk, target in table["links"].items() if name in PUBLIC_LINK_TABLES
                                 or table["exclusive"] or table["membership"] or any(
                                     t == name for ep in model.endpoints for _k, t, _f in ep.get("children") or [])
                                 or not [x for x, kind in table["fields"].items() if x not in table["links"] and x not in (
                                     "user_id", state) and not re.search(r"_at$|date|tarih|quantity|adet", x)]})
    if model.contract.get("spec"):  # 11 Dec: the safety net answers bad input like the document does
        runtime["spec"] = {"invalid": _invalid_status(model.contract), "lang": model.contract.get("lang") or "tr",
                           # tables whose add endpoint refuses a repeated record in the document, and by what
                           "unique": _unique_fields(model),
                           "me": next((list(_raw_endpoint(model.contract, ep).get("example") or {})
                                       for ep in model.endpoints if ep.get("role") == "me"), []),
                           "messages": _spec_messages(model)}
    return (HELPERS_MARK + _HELPERS.split(HELPERS_MARK, 1)[1].rstrip() + "\n\n\n"
            + check_source("_m_breaks") + "\n\n"
            f"MASTER_APP = {runtime!r}\n"
            f"MASTER_STEMS = {stems!r}\n"
            f"MASTER_ONE = {IRREGULAR_SINGULARS!r}\n"
            f"MASTER_ACTIVE = {model.say(ACTIVE_STATE)!r}\n"
            f"MASTER_INACTIVE = {tuple(dict.fromkeys([*INACTIVE_STATES, *(model.say(s) for s in INACTIVE_STATES), *_spec_closed_states(model)]))!r}\n"
            "_m_ensure_columns()\n")


def _call(part: Dict[str, Any], info: Dict[str, Any]) -> str:
    """The body of the Master's implementation of one endpoint."""
    role, table = info.get("role"), info.get("table")
    pid = part["params"][0] if part["params"] else None
    body = "m_data(body)" if part["model_name"] else "{}"
    verb = info.get("verb") or ""
    qargs = part["query_args"]
    search_arg = next((a for a in qargs if a in ("q", "query", "search", "keyword", "keywords", "term", "text")), None)
    filters = "{" + ", ".join(f"{a!r}: {a}" for a in qargs if a != search_arg) + "}"
    if part["ep"].get("groups"):
        return f"return m_groups({table!r}, {_ident(part['ep']['groups']['by'])!r}, {part['ep']['groups']['numbers']!r}, authorization)"
    if part["ep"].get("stats"):
        sums = f", sums={part['ep']['sums']!r}" if part["ep"].get("sums") else ""
        return f"return m_stats({table!r}, {list(part['ep']['stats'])!r}, authorization" + (f", {pid}" if pid and table else "") + sums + ")"
    if role == "toggle" and table and pid:
        return f"return m_toggle({table!r}, {pid}, authorization)"
    if role == "tally" and table and pid:
        wrong = next((m["message"] for m in part["ep"].get("messages") or [] if m.get("status") in (400, 422)), None)
        return (f"return m_tally({table!r}, {pid}, {info['field']!r}, {info['choices']!r}, {body}.get({info['by']!r}), "
                f"{wrong!r}, authorization)")
    if role == "bump" and table and pid:
        return f"return m_bump({table!r}, {pid}, {info['field']!r}, {info.get('step', 1)}, authorization)"
    if role == "random" and table:
        return f"return m_random({table!r}, authorization)"
    if role == "logout":
        return f"return m_logout(authorization, {part['ep'].get('done_body') or {'message': 'Logged out.'}!r})"
    if role == "list" and table:
        return f"return m_list({table!r}, authorization, filters={filters}" + (f", search={search_arg})" if search_arg else ")")
    if role == "search" and table:
        main_arg = search_arg or (qargs[0] if qargs else "None")
        rest = "{" + ", ".join(f"{a!r}: {a}" for a in qargs if a != main_arg) + "}"
        return f"return m_list({table!r}, authorization, filters={rest}, search={main_arg})"
    if role == "mine" and table:
        return f"return m_list({table!r}, authorization, filters={filters}, mine=True)"
    if role == "by_user" and table and pid:
        return f"return m_list({table!r}, authorization, where={{'user_id': {pid}}}, all_users=True)"
    if role == "create" and table:
        return f"return m_create({table!r}, {body}, authorization)"
    if role == "get" and table and pid and info.get("children"):
        inside = ", ".join(f"{key!r}: m_list({t!r}, authorization, where={{{fk!r}: {pid}}}, all_users=True)"
                           for key, t, fk in info["children"])
        return f"return dict(m_get({table!r}, {pid}, authorization), **{{{inside}}})"
    if role == "get" and table and pid:
        return f"return m_get({table!r}, {pid}, authorization)"
    if role == "update" and table and pid:
        return f"return m_update({table!r}, {pid}, {body}, authorization)"
    if role == "delete" and table and pid:
        return f"return m_delete({table!r}, {pid}, authorization)"
    if role == "link" and info.get("link") and pid:
        return f"return m_link({info['link']!r}, {info['fk']!r}, {pid}, {body}, authorization)"
    if role == "close" and table and pid:
        return f"return m_close({table!r}, {pid}, {verb!r}, {info.get('state_value') or close_label(verb) or 'kapandı'!r}, authorization)"
    if role == "close_via" and info.get("link") and pid:
        return (f"return m_close_via({info['link']!r}, {info['fk']!r}, {pid}, {verb!r}, "
                f"{info.get('state_value') or close_label(verb)!r}, authorization)")
    if role == "state" and table and pid:
        return f"return m_state({table!r}, {pid}, {verb!r}, {info.get('state_value') or state_label(verb)!r}, authorization" + (
            f", sets={info['sets']!r})" if info.get("sets") else ")")
    if role == "nested" and info.get("link") and pid:
        return f"return m_list({info['link']!r}, authorization, where={{{info['fk']!r}: {pid}}}, all_users=True)"
    if role == "unlink" and info.get("link") and pid:
        return f"return m_unlink({info['link']!r}, {info['fk']!r}, {pid}, authorization)"
    if role == "me":
        return "return m_me(authorization)"
    if part["method"] == "GET":
        return "return m_summary(authorization)"
    return 'm_viewer(authorization)\n    return {"durum": "tamam"}'


def _master_function(part: Dict[str, Any], info: Dict[str, Any]) -> str:
    created = info.get("role") in ("create", "link") and part["method"] == "POST"
    status = _status_arg(part["ep"]) or (", status_code=201" if created else "")
    call = _call(part, info)
    extra = "".join(f", {k}={part['ep'][k]!r}" for k in ("order", "limit", "rank", "search_on") if part["ep"].get(k))
    bad_filter = next((m.get("message") for m in part["ep"].get("messages") or []
                       if m.get("status") == 400 and m.get("message")), None) if part["method"] == "GET" else None
    if bad_filter and "filters={" in call and "filters={}" not in call:
        extra += f", filter_error={bad_filter!r}"
    if extra and call.startswith("return m_list("):
        call = call[:-1] + extra + ")"
    if part["ep"].get("public"):
        call = call.replace("authorization", "authorization or M_PUBLIC", 1)
    env = part["ep"].get("envelope")
    if env and call.startswith("return m_list("):  # 11 Dec: the document's list shape
        count = "".join(f"{k!r}: {v!r}, " for k, v in (env.get("extra") or {}).items())
        count += f'"{env["count"]}": m_total(rows), ' if env.get("count") else ""
        count += "".join(f"{k!r}: m_sum(rows, {v!r}), " for k, v in (env.get("sums") or {}).items())
        count += "".join(f"{k!r}: int(_m_number({_ident(k)}) or {1 if k == 'page' else 10}), "
                         for k in env.get("echo") or [] if _ident(k) in part["query_args"])
        call = f'rows = {call[len("return "):]}\n    return {{{count}"{env["list"]}": rows}}'
    wrap = part["ep"].get("wrap")
    if wrap and call.startswith("return ") and "\n" not in call:  # 12 Dec: {"success": true, "data": {...}}
        extra = "".join(f"{k!r}: {v!r}, " for k, v in (wrap.get("extra") or {}).items())
        call = f'return {{{extra}{wrap["key"]!r}: {call[len("return "):]}}}'
    return (f'@app.{part["method"].lower()}("{part["fastapi_path"]}"{status})\n'
            f"def {part['func']}({', '.join(part['args'])}):\n"
            f"    # Master: {info.get('role') or 'other'}\n"
            f"    {call}\n")


def master_functions(contract: Optional[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, str]]:
    """{route key: {"func": source, "model_name": ..., "model_src": ...}} of the Master's implementation."""
    contract = contract or {}
    model = build_app_model(contract)
    out = {}
    for part in _endpoint_parts(contract):
        info = model.endpoint(part["method"], part["path"]) or {"role": "other"}
        if contract.get("spec") and info.get("role") in ("close", "close_via", "state") and _spec_state(model, info):
            info = dict(info, state_value=_spec_state(model, info))
        elif contract.get("spec") and info.get("role") in ("close", "close_via", "state"):
            said = state_label(info.get("verb") or "") if info["role"] == "state" else close_label(info.get("verb") or "")
            info = dict(info, state_value=model.say(said or "kapatıldı"))
        out[route_key(part["method"], part["path"])] = {"func": _master_function(part, info),
                                                        "name": part["func"],
                                                        "model_name": part["model_name"],
                                                        "model_src": part["model_src"]}
    return out


def complete_backend(contract: Optional[Dict[str, Any]]) -> str:
    """The skeleton with every stub implemented by the Master (runs on its own, passes the smoke test)."""
    contract = contract or {}
    model = build_app_model(contract)
    code = backend_skeleton(contract)
    head, _ = code.split(ENDPOINTS_MARK, 1)
    functions = "\n\n".join(f["func"] for f in master_functions(contract).values())
    code = (head.rstrip("\n") + "\n\n\n" + _helpers(model) + "\n\n" + ENDPOINTS_MARK
            + " (implemented by the Master) ----\n" + (functions or "# (no endpoints besides sign up / log in)\n"))
    return ensure_main_block(code)


def _route_of(node: ast.AST) -> Optional[Tuple[str, str]]:
    for deco in getattr(node, "decorator_list", []):
        if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                and deco.func.attr in ("get", "post", "put", "patch", "delete") and deco.args
                and isinstance(deco.args[0], ast.Constant) and isinstance(deco.args[0].value, str)):
            return route_key(deco.func.attr.upper(), deco.args[0].value)
    return None


def _strip_main(code: str) -> Tuple[str, str]:
    idx = code.find('\nif __name__ == "__main__"')
    if idx < 0:
        idx = code.find("\nif __name__ == '__main__'")
    return (code, "") if idx < 0 else (code[:idx].rstrip("\n") + "\n", code[idx:])


def swap_endpoints(code: str, contract: Optional[Dict[str, Any]], routes: Set[Tuple[str, str]]) -> Optional[str]:
    """
    4 Dec: the model's file with the given routes (route_key) replaced by the Master's implementation; the
    rest of the model's work stays. The Master helpers are added once. None when it cannot be done safely
    (the file does not parse, nothing to swap, or the result does not parse).
    """
    contract = contract or {}
    text = code.replace("\r\n", "\n")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    masters = master_functions(contract)
    wanted = {r for r in routes if r in masters}
    if not wanted:
        return None
    body, main = _strip_main(text)
    lines = body.split("\n")
    defined = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef))}
    replaced: Set[Tuple[str, str]] = set()
    spans = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        key = _route_of(node)
        if key in wanted and key not in replaced and node.end_lineno <= len(lines):
            start = min([d.lineno for d in node.decorator_list] + [node.lineno]) - 1
            spans.append((start, node.end_lineno, key))
            replaced.add(key)
    for start, end, key in sorted(spans, reverse=True):
        master = masters[key]
        source = master["func"].rstrip("\n").split("\n")
        if master["model_name"] and master["model_name"] not in defined:
            source = master["model_src"].split("\n") + ["", ""] + source
        lines[start:end] = source
    appended = []
    for key in sorted(wanted - replaced):
        master = masters[key]
        if master["model_name"] and master["model_name"] not in defined:
            appended.append(master["model_src"])
        appended.append(master["func"].rstrip("\n"))
    body = "\n".join(lines)
    if appended:
        body = body.rstrip("\n") + "\n\n\n" + "\n\n\n".join(appended) + "\n"
    if HELPERS_MARK not in body:
        # Before the endpoints when the skeleton's marker is there, otherwise at the end (the helpers are only
        # called while a request runs, so their place in the module does not matter)
        helpers = _helpers(build_app_model(contract))
        mark = body.find(ENDPOINTS_MARK)
        if mark < 0:
            body = body.rstrip("\n") + "\n\n\n" + helpers
        else:
            body = body[:mark] + helpers + "\n\n" + body[mark:]
    result = body.rstrip("\n") + "\n" + main if main else body
    try:
        ast.parse(result)
    except SyntaxError:
        return None
    return result

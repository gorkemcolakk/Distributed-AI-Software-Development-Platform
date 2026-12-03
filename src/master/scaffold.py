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
"""

from __future__ import annotations

import ast
import re
from typing import Any, Dict, List, Optional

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
        if table not in AUTH_TABLES:
            cols.setdefault("user_id", "INTEGER")
    return columns


def _field_types(contract: Dict[str, Any]) -> Dict[str, str]:
    types: Dict[str, str] = {}
    for entity in contract.get("entities") or []:
        for field in entity.get("fields") or []:
            if isinstance(field, dict):
                types.setdefault(_ident(field.get("name")),
                                 PY_TYPES.get(TYPE_MAP.get(str(field.get("type") or "").lower(), "TEXT"), "str"))
    return types


def _model(name: str, fields: List[str], types: Dict[str, str]) -> str:
    lines = [f"class {name}(BaseModel):"]
    for f in fields:
        lines.append(f"    {_ident(f)}: Optional[{types.get(_ident(f), 'str')}] = None")
    return "\n".join(lines if len(lines) > 1 else lines + ["    pass"])


def backend_skeleton(contract: Optional[Dict[str, Any]]) -> str:
    """Runnable FastAPI skeleton for the contract (the stubs answer 501 until the model fills them)."""
    contract = contract or {}
    types = _field_types(contract)
    tables = "\n".join(f'    db.execute("{_table_sql(e)}")' for e in contract.get("entities") or []) or "    pass"
    columns = repr(_contract_columns(contract))
    models, stubs = [], []
    for ep in contract.get("endpoints") or []:
        method, path = str(ep.get("method") or "GET").upper(), str(ep.get("path") or "/")
        if path.rstrip("/") in AUTH_PATHS or path == "/":
            continue
        func = _func_name(method, path)
        params = [p.strip("{}:") for p in path.split("/") if p.startswith(("{", ":"))]
        args = [f"{_ident(p)}: int" for p in params]
        fastapi_path = "/".join("{" + p[1:] + "}" if p.startswith(":") else p for p in path.split("/"))
        request = [f for f in ep.get("request") or [] if _ident(f) not in [_ident(p) for p in params]]
        if method in ("POST", "PUT", "PATCH") and request:
            model = "Body_" + func
            models.append(_model(model, request, types))
            args.append(f"body: {model}")
        elif method == "GET" and request:
            args += [f"{_ident(f)}: Optional[{types.get(_ident(f), 'str')}] = None" for f in request]
        args.append("authorization: Optional[str] = Header(None)")
        stubs.append(
            f'@app.{method.lower()}("{fastapi_path}")\n'
            f"def {func}({', '.join(args)}):\n"
            f"    # TODO: {ep.get('description') or method + ' ' + path}"
            f"{' -> ' + str(ep['response']) if ep.get('response') else ''}\n"
            f"    raise HTTPException(501, \"not implemented\")\n")
    return _TEMPLATE.format(tables=tables, columns=columns, models="\n\n\n".join(models) or "# (no request bodies)",
                            stubs="\n\n".join(stubs) or "# (no endpoints besides sign up / log in)")


_TEMPLATE = '''import hashlib
import secrets
import sqlite3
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
        for column, kind in columns.items():
            if existing and column not in existing:
                try:
                    db.execute(f"ALTER TABLE {{table}} ADD COLUMN {{column}} {{kind}}")
                except sqlite3.Error:
                    pass
    db.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE)")
    for column in ("password_hash", "token"):
        if column not in _columns("users"):
            db.execute(f"ALTER TABLE users ADD COLUMN {{column}} TEXT")
    db.commit()


def _columns(table: str) -> List[str]:
    return [r["name"] for r in db.execute(f"PRAGMA table_info({{table}})")]


def insert(table: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """Inserts the keys that are columns of the table and returns the stored row as a dict."""
    cols = [k for k in data if k in _columns(table) and k != "id"]
    cur = db.execute(f"INSERT INTO {{table}} ({{', '.join(cols)}}) VALUES ({{', '.join('?' for _ in cols)}})",
                     [data[c] for c in cols])
    db.commit()
    return dict(db.execute(f"SELECT * FROM {{table}} WHERE id = ?", (cur.lastrowid,)).fetchone())


def query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """SELECT helper: list of rows as dicts."""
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
    return user


class Credentials(BaseModel):
    username: str
    password: str
    email: Optional[str] = None


_init_db()


@app.get("/health")
def health():
    return {{"status": "HEALTHY"}}


@app.post("/register", status_code=201)
def register(c: Credentials):
    if query("SELECT id FROM users WHERE username = ?", (c.username,)):
        raise HTTPException(409, "kullanıcı adı alınmış")
    hashed = hashlib.sha256(c.password.encode()).hexdigest()
    row = insert("users", {{"username": c.username, "email": c.email, "password_hash": hashed, "password": hashed}})
    return {{"id": row["id"], "username": c.username}}


@app.post("/login")
def login(c: Credentials):
    rows = query("SELECT * FROM users WHERE username = ?", (c.username,))
    if not rows or rows[0].get("password_hash") != hashlib.sha256(c.password.encode()).hexdigest():
        raise HTTPException(401, "kullanıcı adı ya da parola yanlış")
    token = secrets.token_hex(16)
    db.execute("UPDATE users SET token = ? WHERE id = ?", (token, rows[0]["id"]))
    db.commit()
    return {{"token": token, "user_id": rows[0]["id"]}}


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
        c0, c1 = text.index(PLUMBING_START), text.index(PLUMBING_END)
    except ValueError:
        return None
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

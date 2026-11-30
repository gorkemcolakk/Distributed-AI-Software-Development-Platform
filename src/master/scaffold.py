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

import re
from typing import Any, Dict, List, Optional

AUTH_PATHS = ("/register", "/login")
TYPE_MAP = {"integer": "INTEGER", "int": "INTEGER", "real": "REAL", "float": "REAL", "decimal": "REAL",
            "numeric": "REAL", "number": "REAL", "boolean": "INTEGER", "bool": "INTEGER"}
PY_TYPES = {"INTEGER": "int", "REAL": "float"}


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
    return _TEMPLATE.format(tables=tables, models="\n\n\n".join(models) or "# (no request bodies)",
                            stubs="\n\n".join(stubs) or "# (no endpoints besides sign up / log in)")


_TEMPLATE = '''import hashlib
import secrets
import sqlite3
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


def _init_db():
    schema = next(BASE.rglob("*.sql"), None)  # written by the Database agent
    if schema is not None:
        try:
            db.executescript(schema.read_text(encoding="utf-8"))
        except sqlite3.Error:
            pass  # the tables below still exist
{tables}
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
    html = next(BASE.glob("*.htm*"), None)
    return FileResponse(str(html)) if html else HTMLResponse("<h1>API çalışıyor</h1>")


# ---- request bodies (contract fields) ----
{models}


# ---- endpoints: replace each TODO body with the real logic; use insert / query / current_user ----
{stubs}
'''

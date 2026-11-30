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
from typing import Any, Dict, List, Optional

DEFAULT_TIMEOUT = 40.0

# Runs inside the child process: imports the backend, calls the endpoints, prints one JSON line.
_RUNNER = r'''
import importlib.util, json, sqlite3, sys
from pathlib import Path
result = {"checks": [], "error": None, "schema_applied": None, "schema_tables_missing": []}
try:
    from fastapi.testclient import TestClient
    spec = importlib.util.spec_from_file_location("generated_backend", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)
    contract = json.loads(sys.argv[2])
    if isinstance(contract, list):  # older callers passed only the endpoint list
        contract = {"endpoints": contract}
    endpoints = [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)]
    schema_arg = sys.argv[3] if len(sys.argv) > 3 else ""
    has_page = len(sys.argv) > 4 and sys.argv[4] == "1"
    token = None
    flow = {"registered": None, "logged_in": None, "token": False}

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

    # Real user flow: register, log in (token), create, list, then routes with ids, deletes last
    def order(ep):
        method, path = str(ep.get("method") or "").upper(), str(ep.get("path") or "")
        r = role(path)
        if r == "register":
            return 0
        if r == "login":
            return 1
        if method == "DELETE":
            return 6
        if has_param(path):
            return 4 if method != "GET" else 5
        return 2 if method in ("POST", "PUT", "PATCH") else 3

    plan = [{"method": "GET", "path": "/health"}] + sorted(endpoints, key=order)
    if has_page:
        plan.append({"method": "GET", "path": "/", "page": True})

    for ep in plan:
        method, path = str(ep.get("method") or "GET").upper(), str(ep.get("path") or "/")
        r = role(path)
        param = has_param(path)
        url = "/".join("1" if part.startswith(("{", ":")) else part for part in path.split("/"))
        body = {f: sample(f) for f in ep.get("request") or []}
        if r in ("register", "login"):
            body = dict(body, username=USER["username"], password=USER["password"])
        headers = {"Authorization": "Bearer " + token} if token else {}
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
                try:
                    data = resp.json()
                    token = str(data.get("token") or data.get("access_token") or "") or None
                except Exception:
                    token = None
                flow["token"] = bool(token)
                if not token:
                    ok, error = False, "giriş token dönmedi"
            else:
                ok, error = False, "giriş yapılamadı: " + detail
        elif code in (401, 403) and token:
            ok, error = False, "giriş token'ı kabul edilmedi"
        elif code == 422:
            if method in ("POST", "PUT", "PATCH"):
                ok, error = False, "sözleşmedeki alanlarla gönderilen istek reddedildi (422): " + detail
            else:
                note = "422 (zorunlu sorgu parametresi bekliyor olabilir)"
        result["checks"].append({"method": method, "path": path, "status_code": code, "ok": ok,
                                 "error": error, "note": note})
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
    with tempfile.TemporaryDirectory(prefix="smoke-") as tmp:
        copy = Path(tmp) / "app"
        shutil.copytree(workspace, copy)  # the app may create app.db; keep the real workspace clean
        target = copy / backend.relative_to(workspace)
        schema_copy = str(copy / schema.relative_to(workspace)) if schema is not None else ""
        try:
            proc = subprocess.run([sys.executable, "-c", _RUNNER, str(target), json.dumps(contract or {}), schema_copy,
                                   "1" if has_page else "0"],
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
    report: Dict[str, Any] = {
        "status": status,
        "reason": f"{passed}/{len(checks)} uç nokta çalıştı",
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

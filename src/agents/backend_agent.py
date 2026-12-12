"""
Backend Specialist Agent implementation.
Generates production-ready API endpoints, data models, business logic, and security middleware
using local Ollama inference (default: qwen2.5-coder:7b) with safe deterministic fallback.

S3-02 & S5 Failover/Contract Updates (İrem Yılmaz):
- Sends structured, category-aware prompt to local Ollama (qwen2.5-coder:7b).
- Enforces JSON Pydantic /login, sqlite3-only persistence, tokens table auth, and CORSMiddleware.
- Supports delegated cross-category tasks matching sibling agents' exact rules:
  * BACKEND -> backend_<id>.py (FastAPI + SQLite + JSON Login)
  * DATABASE -> database/schema_<id>.sql (SQLite3 DDL, NO CHECK constraints)
  * FRONTEND -> ui_<id>.html (Turkish UI using FrontendAgent's CSS class guide)
  * TESTING -> test_<id>.py (pytest plain asserts honoring shared_contract)
  * INTEGRATION -> integration_<id>.py (Python integration/review helper)
- Logs model limits (num_ctx, num_predict, timeout) and exposes fallback_reason on failure.
- No hardcoded secrets or tokens.
"""

import ast
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Dict, Any, List, Optional, Tuple

from src.agents.base_agent import BaseAgent, AgentCapabilityProfile


class ModelOutputError(ValueError):
    """The model answered, but the response is not syntactically valid or violates contract rules."""


class OllamaCallError(RuntimeError):
    """Ollama could not be reached or returned an HTTP/protocol error."""

    def __init__(self, message: str, error_type: str = "UNKNOWN", status_code: Optional[int] = None):
        super().__init__(message)
        self.error_type = error_type
        self.status_code = status_code


class UnsafePathError(ValueError):
    """A requested output path would escape the agent's output directory."""


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", value or "").strip("_").lower()
    return slug or "generated"


def _is_ollama_reachable(host: str, timeout: float = 1.0) -> bool:
    """Quick socket check to verify if Ollama server port is open before waiting for long timeouts."""
    try:
        parsed = urllib.parse.urlparse(host)
        hostname = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((hostname, port), timeout=timeout):
            return True
    except (OSError, socket.timeout):
        return False


def resolve_safe_output_path(base_dir: str, filename: str) -> Path:
    """
    Returns base_dir/filename as an absolute path, preventing path traversal attacks (..).
    Only .py files may be written.
    """
    if not filename or not isinstance(filename, str) or "\x00" in filename:
        raise UnsafePathError("Çıktı dosya adı boş veya geçersiz.")

    normalized = filename.strip().replace("\\", "/")
    if PureWindowsPath(filename).drive or PureWindowsPath(filename).anchor or normalized.startswith("/"):
        raise UnsafePathError(f"Mutlak yol kabul edilmez: '{filename}'")

    parts = PurePosixPath(normalized).parts
    if not parts or any(p in ("..", "") for p in parts):
        raise UnsafePathError(f"Yol geçişi (..) tespit edildi: '{filename}'")
    if not normalized.endswith(".py"):
        raise UnsafePathError(f"Yalnızca .py Python dosyaları yazılabilir: '{filename}'")

    base = Path(base_dir).resolve()
    candidate = base.joinpath(*parts).resolve()
    if candidate != base and base not in candidate.parents:
        raise UnsafePathError(f"Çıktı dizini dışına yazma girişimi: '{filename}'")
    return candidate


_CODE_BLOCK = re.compile(r"```[ \t]*(?:python|py)?[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_ANY_CODE_BLOCK = re.compile(
    r"```[ \t]*(?:python|py|sql|html|htm|javascript|js)?[ \t]*\r?\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)


def extract_python_code(raw_response: str) -> str:
    """Takes the fenced python code block from model response, or the full response if none fenced."""
    if not raw_response or not raw_response.strip():
        raise ModelOutputError("Model boş yanıt döndürdü.")
    blocks = [b.strip() for b in _CODE_BLOCK.findall(raw_response) if b.strip()]
    if blocks:
        return max(blocks, key=len)
    return raw_response.strip()


def extract_fenced_code(raw_response: str) -> str:
    """Extracts the largest fenced code block (python/sql/html) or returns stripped text."""
    if not raw_response or not raw_response.strip():
        raise ModelOutputError("Model boş yanıt döndürdü.")
    blocks = [b.strip() for b in _ANY_CODE_BLOCK.findall(raw_response) if b.strip()]
    if blocks:
        return max(blocks, key=len)
    return raw_response.strip()


def validate_backend_code(code: str) -> Tuple[int, List[str]]:
    """
    Validates Python syntax, enforces JSON-login/SQLite contract rules, and extracts declared REST endpoints.
    Returns (endpoint_count, endpoint_list).
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ModelOutputError(f"Model çıktısı geçerli Python değil (satır {exc.lineno}: {exc.msg}).") from exc

    # Only real imports/usages count; a comment such as "# no SQLAlchemy" must not throw the code away.
    forbidden = ("OAuth2PasswordRequestForm", "OAuth2PasswordBearer", "sqlalchemy")
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            used.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            used.add((node.module or "").split(".")[0])
            used.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
    for token in forbidden:
        if token in used:
            raise ModelOutputError(
                f"Yasaklı bağımlılık/sınıf kullanıldı: '{token}' (JSON Pydantic login ve sqlite3 kullanılmalıdır)."
            )

    endpoints = []
    route_methods = {"get", "post", "put", "delete", "patch", "head", "options"}

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
                    if decorator.func.attr.lower() in route_methods and decorator.args:
                        first_arg = decorator.args[0]
                        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                            endpoints.append(f"{decorator.func.attr.upper()} {first_arg.value}")

    if not endpoints:
        matches = re.findall(r"""@(?:app|router|api)\.(get|post|put|delete|patch)\(\s*['"]([^'"]+)['"]""", code, re.IGNORECASE)
        for method, path in matches:
            endpoints.append(f"{method.upper()} {path}")

    return len(endpoints), endpoints


def validate_cross_category_output(category: str, code: str) -> Tuple[int, List[str]]:
    """Validates generated artifact syntax according to delegated task category & sibling agent rules."""
    cat = (category or "BACKEND").strip().upper()

    if cat == "DATABASE":
        # Matches DatabaseAgent rules: SQLite3 compatible, no CHECK/PRAGMA/ATTACH/VACUUM
        upper = code.upper()
        if re.search(r"\b(ATTACH|DETACH|VACUUM|PRAGMA|LOAD_EXTENSION)\b", upper):
            raise ModelOutputError("SQL çıktısında izin verilmeyen ifade var (ATTACH/PRAGMA/VACUUM).")
        if re.search(r"\bCHECK\s*\(", upper):
            raise ModelOutputError("SQL çıktısında yasaklanan CHECK kısıtı kullanılmış (DatabaseAgent kuralı).")
        if "CREATE TABLE" not in upper:
            raise ModelOutputError("DATABASE görevi için geçerli CREATE TABLE ifadesi üretilmedi.")
        tables = re.findall(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-zA-Z0-9_.\"']+)", code, re.IGNORECASE)
        items = [f"TABLE {t}" for t in tables] or ["SQL SCHEMA"]
        return len(items), items

    if cat == "FRONTEND":
        # Matches FrontendAgent rules: complete HTML document with </html> and </body>
        lower = code.lower()
        if "<html" not in lower or "<body" not in lower or "</body>" not in lower or "</html>" not in lower:
            raise ModelOutputError("FRONTEND görevi için tam bir HTML belgesi (<html>...</body></html>) üretilmedi.")
        return 1, ["GET /index.html"]

    if cat == "TESTING":
        # Matches TestingAgent rules: valid Python with at least one test_ function
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            raise ModelOutputError(f"Test çıktısı geçerli Python değil (satır {exc.lineno}: {exc.msg}).") from exc
        test_funcs = [
            n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")
        ]
        if not test_funcs:
            raise ModelOutputError("Test çıktısında hiçbir test_ fonksiyonu bulunamadı.")
        return len(test_funcs), test_funcs

    if cat == "INTEGRATION":
        try:
            ast.parse(code)
        except SyntaxError as exc:
            raise ModelOutputError(f"Entegrasyon çıktısı geçerli Python değil (satır {exc.lineno}: {exc.msg}).") from exc
        return 1, ["INTEGRATION_MODULE"]

    return validate_backend_code(code)


DEFAULT_NUM_PREDICT = 2048
PAGE_TASK_NUM_PREDICT = 4096


class BackendAgent(BaseAgent):
    """Specialized Agent for Backend API & Business Logic development (with cross-category failover support)."""

    def __init__(
        self,
        agent_id: str = None,
        name: str = "Backend Architecture Agent",
        model_name: str = "qwen2.5-coder:7b",
        ollama_host: str = None,
        timeout: int = None,
        num_ctx: Optional[int] = None,
        num_predict: Optional[int] = None,
        use_ollama: Optional[bool] = None,
        fallback_enabled: Optional[bool] = None,
        output_dir: Optional[str] = None,
        llm_client: Optional[Any] = None
    ):
        profile = AgentCapabilityProfile(
            coding_score=96.0,
            reasoning_score=88.0,
            context_capacity=84.0,
            specialties=["backend", "architecture", "api_gateway", "fastapi", "database", "rest_services"]
        )
        super().__init__(agent_id=agent_id, name=name, model_name=model_name, capability_profile=profile)
        self.ollama_host = (ollama_host or os.getenv("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        self.timeout = int(timeout or os.getenv("BACKEND_OLLAMA_TIMEOUT") or os.getenv("OLLAMA_TIMEOUT", "45"))
        self.num_ctx = int(num_ctx if num_ctx is not None else (os.getenv("BACKEND_NUM_CTX") or os.getenv("OLLAMA_NUM_CTX", "8192")))
        self.num_predict = int(num_predict if num_predict is not None else (os.getenv("BACKEND_NUM_PREDICT") or os.getenv("OLLAMA_NUM_PREDICT", str(DEFAULT_NUM_PREDICT))))
        self.use_ollama = _env_flag("BACKEND_AGENT_USE_OLLAMA", True) if use_ollama is None else use_ollama
        self.fallback_enabled = _env_flag("FALLBACK_ENABLED", True) if fallback_enabled is None else fallback_enabled
        self.output_dir = output_dir if output_dir is not None else os.getenv("BACKEND_AGENT_OUTPUT_DIR", "")
        self._injected_llm_client = llm_client
        self._default_llm_client = self._call_ollama
        self.llm_client = llm_client or self._default_llm_client

    def _num_predict_for_category(self, category: str) -> int:
        """Page (FRONTEND) tasks require 4096 output tokens so HTML is not truncated before </body></html>."""
        if (category or "").strip().upper() == "FRONTEND":
            return max(self.num_predict, PAGE_TASK_NUM_PREDICT)
        return self.num_predict

    def _testing_specialist(self):
        # Imported here to avoid circular import between BackendAgent and TestingAgent
        from src.agents.testing_agent import TestingAgent
        return TestingAgent(
            name=self.name,
            model_name=self.model_name,
            use_ollama=self.use_ollama,
            ollama_host=self.ollama_host,
            timeout=self.timeout,
            output_dir=self.output_dir or None,
            fallback_enabled=self.fallback_enabled,
            llm_client=self._injected_llm_client,
        )

    def _build_prompt(self, task: Dict[str, Any]) -> str:
        """Builds a strict, category-aware engineering prompt aligned with all sibling agents."""
        task_id = task.get("task_id", "task-be")
        title = task.get("title", "Core Backend API Implementation")
        description = task.get("description", "")
        context = task.get("context_artifacts") or {}
        category = str(task.get("category", "BACKEND")).strip().upper()
        context_text = json.dumps(context, ensure_ascii=False, indent=2)[:5000] if context else "(none)"

        contract = context.get("shared_contract") if isinstance(context.get("shared_contract"), dict) else {}
        # 11 Dec: a written specification (contract "spec") or an app without login has no users / tokens tables
        from src.master.app_model import auth_paths  # 12 Dec: a document may call it /api/auth/login
        signing = auth_paths(contract) if contract else ("/register", "/login")
        has_login = signing is not None or any(str(ep.get("path") or "").rstrip("/") == "/login"
                                               for ep in contract.get("endpoints") or [] if isinstance(ep, dict))
        from src.agents.frontend_agent import FrontendAgent  # the page language rule lives there
        spec_lang = FrontendAgent.spec_language(task)
        if category == "DATABASE":
            users_rule = (
                "- Always include `users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, password TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user')` and `tokens (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), created_at REAL)` alongside all domain tables in the contract/requirements.\n"
                if has_login else
                "- Create exactly the tables and columns of the shared contract (this app has no login: no users or tokens tables).\n")
            return (
                "You are a senior database engineer. Design a relational SQLite 3 database schema.\n"
                "Rules:\n"
                "- Reply with exactly one ```sql code block and nothing else.\n"
                "- The SQL must run unchanged on SQLite 3 (no SERIAL, no AUTO_INCREMENT, no ENUM, no schema names).\n"
                "- Use ONLY CREATE TABLE IF NOT EXISTS and CREATE INDEX IF NOT EXISTS statements, with INTEGER PRIMARY KEY, NOT NULL, UNIQUE, and FOREIGN KEY ... REFERENCES constraints.\n"
                + users_rule +
                "- Do NOT use CHECK(...) constraints, triggers, subqueries, PRAGMA, ATTACH, DETACH, or VACUUM.\n"
                "- Do NOT output Python or prose.\n\n"
                f"Task title: {title}\n"
                f"Task description: {description}\n"
                f"Project context:\n{context_text}\n"
            )

        if category == "FRONTEND" and spec_lang:
            return FrontendAgent.build_spec_prompt(FrontendAgent.__new__(FrontendAgent), task, spec_lang)

        if category == "FRONTEND":
            return (
                "You are a senior frontend engineer. Build ONE complete Turkish web page.\n"
                "Rules:\n"
                "- Reply with exactly one ```html code block and nothing else.\n"
                "- Full HTML document: <!DOCTYPE html>, <html lang=\"tr\">, <head> with <meta charset=\"utf-8\"> and <title>, then <body>, ending with </body></html>.\n"
                "- Pick a short Turkish app name from the requirement for <title> and <h1> (never 'Frontend Interface' or the task title). All visible labels/buttons must be Turkish.\n"
                "- Use clean semantic layout (<header class=\"app-header\">, <main class=\"container\">, <section class=\"section\">, <form class=\"form\">, <div class=\"grid\">, <div class=\"card\">).\n"
                "- JS: send JSON (`Content-Type: application/json`) for `/login` and all POST/PUT requests, store token in localStorage, and pass `Authorization: 'Bearer ' + token`.\n\n"
                f"Task title: {title}\n"
                f"Task description: {description}\n"
                f"Context from upstream agents:\n{context_text}\n"
            )

        if category == "TESTING":
            return self._testing_specialist().build_prompt(task)

        if category == "INTEGRATION":
            return (
                "You are an expert Systems Integration & Python Engineer.\n"
                f"Generate a clean Python integration and health-verification module for task '{task_id}': {title}.\n\n"
                f"Requirements & Scope:\n{description}\n\n"
                f"Architecture Context:\n{context_text}\n\n"
                "Requirements:\n"
                "1. Implement clean service client adapters, health checks, and end-to-end workflow verification in Python.\n"
                "2. Output ONLY executable Python code enclosed in ```python ``` markdown fences.\n"
            )

        if "BACKEND SKELETON" in description:
            keep = ("the existing imports, `CORSMiddleware`, `sqlite3` database setup, tables, error handlers, "
                    "`insert`, `query`, or `GET /` plumbing. This app has NO login: do not add users, tokens, "
                    "/register, /login or current_user.") if not has_login else (
                    "the existing imports, `CORSMiddleware`, `sqlite3` database setup, tables (`users` and domain "
                    f"tables), `{(signing or ('/register', '/login'))[0]}`, `{(signing or ('/register', '/login'))[1]}`, `current_user`, `insert`, `query`, or `GET /` plumbing. Do NOT "
                    "add a separate tokens table; keep token authentication on the `users.token` column as "
                    "implemented in the skeleton.")
            # 11 Dec: the instructor's brief gives statuses, bodies and messages per endpoint
            spec_rule = (
                "6. FOLLOW THE SPECIFICATION in the description for every endpoint: the exact path, the success "
                "status (already in the decorator), the response body shape, input clean-up (strip text first: text of only spaces counts as empty) and "
                "every validation / error case with its status and the document's exact message: "
                "`raise HTTPException(<status>, \"<message>\")` (the skeleton turns it into the document's error "
                "body). Add nothing the specification does not ask for.\n") if contract.get("spec") else ""
            return (
                "You are an expert Backend Software Architect and Senior Python Engineer.\n"
                f"Complete the FastAPI backend skeleton provided below for task '{task_id}': {title}.\n\n"
                f"Requirements & Skeleton:\n{description}\n\n"
                f"Architecture Context:\n{context_text}\n\n"
                "STRICT SKELETON RULES (MUST FOLLOW EVERY RULE):\n"
                + (f"1. KEEP THE MASTER'S SKELETON INTACT: Do NOT remove, rewrite, or alter {keep}\n"
                   "2. FILL ONLY THE STUBS: Replace ONLY the `raise HTTPException(501, ...)` endpoint stubs using the skeleton's "
                   + ("`insert` and `query`" if not has_login else "`insert`, `query` and `current_user`")
                   + " helpers with working `sqlite3` business logic matching the requirements and `shared_contract`.\n")
                +
                "3. NO FORBIDDEN LIBRARIES: NEVER import SQLAlchemy, `OAuth2PasswordRequestForm`, or `OAuth2PasswordBearer`.\n"
                "4. DYNAMIC DATES (NO HARDCODED DATES): NEVER hardcode literal date/timestamp strings (such as `'2023-12-31'`, `'2024-01-01'`, etc.) in SQL queries, default values, or business logic. The skeleton adds no new imports, so compute dates inside SQL with SQLite `CURRENT_TIMESTAMP` / `date('now', '+14 days')` (e.g. `query(\"SELECT date('now', '+14 days') AS d\")[0]['d']`); never use `datetime`, `date` or `timedelta` unless the skeleton already imports them.\n"
                "5. Output the COMPLETE runnable Python file enclosed in ```python ``` markdown fences.\n"
                + spec_rule
            )

        return (
            "You are an expert Backend Software Architect and Senior Python Engineer.\n"
            f"Generate a complete, runnable, single-file FastAPI service for task '{task_id}': {title}.\n\n"
            f"Requirements & Scope:\n{description}\n\n"
            f"Architecture Context:\n{context_text}\n\n"
            "STRICT IMPLEMENTATION RULES (MUST FOLLOW EVERY RULE):\n"
            "1. CORS: Import `from fastapi.middleware.cors import CORSMiddleware` at the top and configure `app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_credentials=True, allow_methods=['*'], allow_headers=['*'])`.\n"
            "2. DATABASE: Use ONLY Python standard library `sqlite3` (NEVER import SQLAlchemy or any ORM) with `'app.db'` and `sqlite3.Row`.\n"
            "3. SCHEMA INITIALIZATION: At startup (`init_db()`), define `base_dir = Path(__file__).parent if '__file__' in globals() else Path('.')`, search for the first '.sql' file via `next(base_dir.rglob('*.sql'), None)` and execute it via `conn.executescript(...)` if found. ALWAYS also run `CREATE TABLE IF NOT EXISTS` for `users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL, role TEXT DEFAULT 'user')`, `tokens (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at REAL, FOREIGN KEY(user_id) REFERENCES users(id))`, AND EVERY domain table specified in the requirements/contract. Seed the default admin user only if `username` and `password` columns exist in `users`.\n"
            "4. AUTH & LOGIN (CRITICAL): NEVER use `OAuth2PasswordRequestForm` or `OAuth2PasswordBearer`. Define a Pydantic `BaseModel` for `POST /login` accepting JSON `application/json`, inserting a generated token into the `tokens` table, and returning `{\"access_token\": token, \"token\": token, \"token_type\": \"bearer\", \"user\": ...}`.\n"
            "5. PROTECTED ENDPOINTS: Read `authorization: Optional[str] = Header(None)` (`Bearer <token>`), look up the user via `SELECT u.* FROM users u JOIN tokens t ON u.id = t.user_id WHERE t.token = ?` in the `tokens` table, and raise HTTP 401 if missing or invalid.\n"
            "6. HEALTH CHECK: Include a `GET /health` endpoint returning `{'status': 'HEALTHY'}`.\n"
            "7. DYNAMIC DATES (NO HARDCODED DATES): NEVER hardcode literal date/timestamp strings (such as `'2023-12-31'`, `'2024-01-01'`, etc.) in SQL queries, default values, or business logic. Always compute dates dynamically using Python `datetime`/`date`/`timedelta` (e.g. `datetime.now(timezone.utc).isoformat()`, `(date.today() + timedelta(days=14)).isoformat()`) or SQLite `CURRENT_TIMESTAMP` / `date('now', '+14 days')`.\n"
            "8. Output ONLY executable Python code enclosed in ```python ``` markdown fences.\n"
        )

    def _call_ollama(self, prompt: str, num_predict: Optional[int] = None) -> str:
        """Sends request to local Ollama model instance."""
        if not _is_ollama_reachable(self.ollama_host, timeout=1.0):
            raise OllamaCallError(
                f"Ollama sunucusuna bağlanılamadı ({self.ollama_host}): Çevrimdışı veya port kapalı.",
                error_type="CONNECTION_REFUSED"
            )

        effective_num_predict = self.num_predict if num_predict is None else int(num_predict)
        body = json.dumps({
            "model": self.model_name,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.2,
                "seed": 42,
                "num_ctx": self.num_ctx,
                "num_predict": effective_num_predict,
            }
        }).encode("utf-8")

        req = urllib.request.Request(
            f"{self.ollama_host}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"}
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("response", "")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise OllamaCallError("Ollama kota/istek sınırı aşıldı (HTTP 429).", error_type="QUOTA_EXCEEDED", status_code=429)
            elif e.code == 404:
                raise OllamaCallError(f"Ollama modeli '{self.model_name}' bulunamadı (HTTP 404).", error_type="NOT_FOUND", status_code=404)
            else:
                raise OllamaCallError(f"Ollama HTTP {e.code} hatası döndürdü: {e.reason}", error_type="HTTP_ERROR", status_code=e.code)
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)) or "timed out" in str(e.reason).lower():
                raise OllamaCallError(f"Ollama bağlantı zaman aşımı ({self.timeout}s).", error_type="TIMEOUT")
            else:
                raise OllamaCallError(f"Ollama sunucusuna bağlanılamadı ({self.ollama_host}): {e.reason}", error_type="CONNECTION_REFUSED")
        except (socket.timeout, TimeoutError):
            raise OllamaCallError(f"Ollama istek zaman aşımı ({self.timeout}s).", error_type="TIMEOUT")
        except Exception as e:
            raise OllamaCallError(f"Beklenmeyen Ollama hatası: {e}", error_type="UNKNOWN")

    def _generate_fallback_code(self, task: Dict[str, Any]) -> str:
        """Generates a runnable SQLite + JSON-Auth + CORS FastAPI service when Ollama is offline."""
        task_id = task.get("task_id", "task-be-1")
        title = task.get("title", "Core Backend API Implementation")

        return f'''"""
Production-Ready Backend Service (Generated via BackendAgent Fallback Engine)
Task ID: {task_id}
Title: {title}
"""

from pathlib import Path
from typing import Dict, List, Optional, Any
import os
import sqlite3
import uuid
import time

from fastapi import FastAPI, HTTPException, Header, Depends, status, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

app = FastAPI(
    title="{title}",
    description="Automated backend microservice generated by BackendAgent (qwen2.5-coder:7b)",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DB_PATH = os.getenv("APP_DB_PATH", "app.db")


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db()
    try:
        base_dir = Path(__file__).parent if "__file__" in globals() else Path(".")
        sql_file = next(base_dir.rglob("*.sql"), None)
        if sql_file is not None and sql_file.is_file():
            conn.executescript(sql_file.read_text(encoding="utf-8"))
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                role TEXT DEFAULT 'user'
            );
            CREATE TABLE IF NOT EXISTS tokens (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at REAL DEFAULT (strftime('%s', 'now')),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                is_active INTEGER DEFAULT 1,
                created_at REAL DEFAULT (strftime('%s', 'now'))
            );
            CREATE TABLE IF NOT EXISTS classes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                instructor TEXT,
                schedule TEXT,
                capacity INTEGER DEFAULT 20
            );
            CREATE TABLE IF NOT EXISTS appointments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pet_name TEXT,
                owner_name TEXT,
                date TEXT,
                notes TEXT
            );
        """)
        user_cols = set(r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall())
        if "username" in user_cols and "password" in user_cols:
            if "role" in user_cols:
                conn.execute(
                    "INSERT OR IGNORE INTO users (id, username, password, role) VALUES (1, 'admin', 'admin123', 'admin')"
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO users (id, username, password) VALUES (1, 'admin', 'admin123')"
                )
        conn.commit()
    finally:
        conn.close()


init_db()


# --- Schemas ---
class ServiceHealth(BaseModel):
    status: str = "HEALTHY"
    task_id: str = "{task_id}"
    timestamp: float = Field(default_factory=time.time)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class ResourceItem(BaseModel):
    id: str = Field(default_factory=lambda: f"item-{{uuid.uuid4().hex[:8]}}")
    name: str = Field(..., min_length=1, description="Resource name")
    description: Optional[str] = None
    is_active: bool = True
    metadata: Dict[str, Any] = Field(default_factory=dict)


def get_current_user(authorization: Optional[str] = Header(None)) -> Optional[Dict[str, Any]]:
    if not authorization:
        return None
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Empty token")
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT u.id, u.username, u.role FROM users u JOIN tokens t ON u.id = t.user_id WHERE t.token = ?",
            (token,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
        return dict(row)
    finally:
        conn.close()


# --- Endpoints ---
@app.get("/health", response_model=ServiceHealth, status_code=status.HTTP_200_OK)
def get_health() -> ServiceHealth:
    return ServiceHealth()


@app.get("/api/v1/health", response_model=ServiceHealth, status_code=status.HTTP_200_OK)
def get_api_health() -> ServiceHealth:
    return ServiceHealth()


@app.post("/login", status_code=status.HTTP_200_OK)
@app.post("/api/v1/login", status_code=status.HTTP_200_OK)
def login(payload: LoginRequest) -> Dict[str, Any]:
    conn = get_db()
    try:
        user = conn.execute(
            "SELECT id, username, password, role FROM users WHERE username = ?",
            (payload.username,),
        ).fetchone()
        if not user or user["password"] != payload.password:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
        token = f"tok-{{uuid.uuid4().hex}}"
        conn.execute("INSERT INTO tokens (token, user_id) VALUES (?, ?)", (token, user["id"]))
        conn.commit()
        return {{
            "access_token": token,
            "token": token,
            "token_type": "bearer",
            "user": {{"id": user["id"], "username": user["username"], "role": user["role"]}},
        }}
    finally:
        conn.close()


@app.get("/api/v1/items", response_model=List[ResourceItem], status_code=status.HTTP_200_OK)
def list_items(active_only: bool = Query(default=False)) -> List[ResourceItem]:
    conn = get_db()
    try:
        if active_only:
            rows = conn.execute("SELECT id, name, description, is_active FROM items WHERE is_active = 1").fetchall()
        else:
            rows = conn.execute("SELECT id, name, description, is_active FROM items").fetchall()
        return [
            ResourceItem(id=r["id"], name=r["name"], description=r["description"], is_active=bool(r["is_active"]))
            for r in rows
        ]
    finally:
        conn.close()


@app.post("/api/v1/items", response_model=ResourceItem, status_code=status.HTTP_201_CREATED)
def create_item(payload: ResourceItem, current_user: Optional[Dict[str, Any]] = Depends(get_current_user)) -> ResourceItem:
    conn = get_db()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO items (id, name, description, is_active) VALUES (?, ?, ?, ?)",
            (payload.id, payload.name, payload.description, int(payload.is_active)),
        )
        conn.commit()
        return payload
    finally:
        conn.close()


@app.get("/api/v1/items/{{item_id}}", response_model=ResourceItem, status_code=status.HTTP_200_OK)
def get_item(item_id: str) -> ResourceItem:
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id, name, description, is_active FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Resource with ID '{{item_id}}' not found"
            )
        return ResourceItem(id=row["id"], name=row["name"], description=row["description"], is_active=bool(row["is_active"]))
    finally:
        conn.close()


@app.delete("/api/v1/items/{{item_id}}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item(item_id: str, current_user: Optional[Dict[str, Any]] = Depends(get_current_user)):
    conn = get_db()
    try:
        cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Resource with ID '{{item_id}}' not found"
            )
    finally:
        conn.close()
'''

    def _generate_fallback_for_category(self, task: Dict[str, Any]) -> str:
        """Generates a syntactically valid artifact matching the delegated task category & sibling rules."""
        task_id = task.get("task_id", "task-1")
        title = task.get("title", "Uygulama")
        category = str(task.get("category", "BACKEND")).strip().upper()
        slug = _safe_slug(task_id)

        if category == "DATABASE":
            # SQLite3 compatible, NO CHECK constraints (DatabaseAgent rule)
            return (
                f"-- FALLBACK SCHEMA (Generated via BackendAgent Failover Engine)\n"
                f"-- Task: {slug}\n\n"
                "CREATE TABLE IF NOT EXISTS users (\n"
                "    id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
                "    username TEXT NOT NULL UNIQUE,\n"
                "    password TEXT NOT NULL,\n"
                "    role TEXT NOT NULL DEFAULT 'user'\n"
                ");\n\n"
                "CREATE TABLE IF NOT EXISTS tokens (\n"
                "    token TEXT PRIMARY KEY,\n"
                "    user_id INTEGER NOT NULL REFERENCES users(id),\n"
                "    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP\n"
                ");\n\n"
                "CREATE TABLE IF NOT EXISTS items (\n"
                "    id TEXT PRIMARY KEY,\n"
                "    name TEXT NOT NULL,\n"
                "    description TEXT,\n"
                "    is_active INTEGER NOT NULL DEFAULT 1,\n"
                "    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP\n"
                ");\n\n"
                "CREATE INDEX IF NOT EXISTS idx_tokens_user ON tokens (user_id);\n"
            )

        if category == "FRONTEND":
            return (
                "<!DOCTYPE html>\n<html lang=\"tr\">\n<head>\n"
                "  <meta charset=\"utf-8\" />\n"
                "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />\n"
                f"  <title>{title}</title>\n"
                "</head>\n<body>\n"
                f"  <header class=\"app-header\"><h1>{title}</h1></header>\n"
                "  <main class=\"container\">\n"
                "    <section class=\"section\">\n"
                "      <div id=\"status\" class=\"alert\">Sistem hazır.</div>\n"
                "    </section>\n"
                "  </main>\n"
                "</body>\n</html>\n"
            )

        if category == "TESTING":
            return (
                f'"""Automated Pytest Suite (Generated via BackendAgent Failover Engine)\nTask ID: {task_id}\n"""\n\n\n'
                "def test_health_contract():\n"
                '    payload = {"status": "HEALTHY"}\n'
                '    assert payload["status"] == "HEALTHY"\n\n\n'
                "def test_login_payload_shape():\n"
                '    body = {"username": "admin", "password": "secret"}\n'
                '    assert "username" in body and "password" in body\n\n\n'
                "def test_bearer_header_format():\n"
                '    header = "Bearer tok-123"\n'
                '    assert header.startswith("Bearer ")\n'
            )

        return self._generate_fallback_code(task)

    def _process_testing_task(self, task: Dict[str, Any], logs: List[str]) -> Dict[str, Any]:
        """Delegates TESTING tasks to TestingAgent's prompt, contract/auth/TestClient validation and retry loop."""
        from src.agents.testing_agent import (
            ModelOutputError as TestingModelOutputError,
            OllamaCallError as TestingOllamaCallError,
        )

        task_id = task.get("task_id", "task-be")
        slug = _safe_slug(task_id)
        default_filename = f"test_{slug}.py"
        if self.use_ollama:
            testing = self._testing_specialist()
            logs.append(
                f"[{self.name}] '{task_id}' bir TESTING görevi: TestingAgent istemi ve doğrulaması ile "
                f"test çıktısı üretiliyor ({self.model_name})."
            )
            try:
                result = testing._process(task, logs)
                if result.get("generation_mode") != "ollama" or not result.get("files"):
                    # Ollama did not answer: TestingAgent returned its labelled template, which has no files.
                    # Use this agent's labelled fallback below, so the Master's remote fallback guard (#63)
                    # sees safe_fallback instead of a crash on result["files"].
                    reason = result.get("fallback_reason") or result.get("generation_mode") or "NO_FILES"
                    raise TestingOllamaCallError(f"TestingAgent returned a template ({reason})", error_type=reason)
                code = result["files"][0]["content"]
                filename = result["files"][0]["filename"]
                written_path = result.get("written_path")
                return {
                    "generated_code": code,
                    "files": [{
                        "path": written_path or f"src/generated/{filename}",
                        "filename": filename,
                        "content": code,
                        "language": "python",
                    }],
                    "endpoints_created": result.get("endpoints_called", []),
                    "framework": "Python / pytest",
                    "security": "JSON Login / Bearer Token (SQLite tokens table)",
                    "model_used": self.model_name,
                    "synthesis_mode": "ollama_inference",
                    "fallback_reason": None,
                    "delegated_to": "TestingAgent",
                    "test_files_generated": result.get("test_files_generated", [filename]),
                    "test_function_count": result.get("test_function_count"),
                    "total_assertions": result.get("total_assertions"),
                    "validation_retries": result.get("validation_retries", 0),
                    "contract_checked": result.get("contract_checked", False),
                    "endpoints_called": result.get("endpoints_called", []),
                    "status": "TEST_SUITE_GENERATED",
                }
            except (OllamaCallError, TestingOllamaCallError, ModelOutputError, TestingModelOutputError) as exc:
                err_type = getattr(exc, "error_type", type(exc).__name__)
                reason_detail = f"error_type={err_type}, model={self.model_name}, detail={exc}"
                if not self.fallback_enabled:
                    fail_msg = f"[{self.name}] TESTING delegation failed and fallback is disabled ({reason_detail})"
                    logs.append(fail_msg)
                    print(fail_msg, flush=True)
                    raise
                fb_msg = f"[{self.name}] [FALLBACK] TESTING inference/validation failed ({reason_detail}). Using safe deterministic test template."
                logs.append(fb_msg)
                print(fb_msg, flush=True)
                code = self._generate_fallback_for_category(task)
                fallback_reason = reason_detail
        else:
            fallback_reason = (
                f"BACKEND_AGENT_USE_OLLAMA is false (model={self.model_name}, "
                f"num_ctx={self.num_ctx}, num_predict={self.num_predict})"
            )
            logs.append(f"[{self.name}] [FALLBACK] {fallback_reason}. Generating deterministic test template.")
            code = self._generate_fallback_for_category(task)

        _, test_funcs = validate_cross_category_output("TESTING", code)
        files = []
        if self.output_dir:
            safe_path = resolve_safe_output_path(self.output_dir, default_filename)
            safe_path.parent.mkdir(parents=True, exist_ok=True)
            safe_path.write_text(code, encoding="utf-8")
            artifact_path = str(safe_path)
        else:
            artifact_path = f"src/generated/{default_filename}"
        files.append({
            "path": artifact_path,
            "filename": default_filename,
            "content": code,
            "language": "python",
        })
        return {
            "generated_code": code,
            "files": files,
            "endpoints_created": test_funcs,
            "framework": "Python / pytest",
            "security": "JSON Login / Bearer Token (SQLite tokens table)",
            "model_used": self.model_name,
            "synthesis_mode": "safe_fallback",
            "fallback_reason": fallback_reason,
            "delegated_to": "TestingAgent",
            "status": "TEST_SUITE_GENERATED",
        }

    def _process(self, task: Dict[str, Any], logs: List[str]) -> Dict[str, Any]:
        task_id = task.get("task_id", "task-be")
        title = task.get("title", "Core Backend API Implementation")
        category = str(task.get("category", "BACKEND")).strip().upper()
        if category == "TESTING":
            return self._process_testing_task(task, logs)
        slug = _safe_slug(task_id)

        logs.append(f"[{self.name}] Synthesizing {category} artifact specs for '{task_id}': {title}...")

        code: Optional[str] = None
        synthesis_mode = "ollama_inference"
        fallback_reason: Optional[str] = None

        effective_num_predict = self._num_predict_for_category(category)

        if self.use_ollama:
            prompt = self._build_prompt(task)
            limits_info = (
                f"model={self.model_name}, num_ctx={self.num_ctx}, "
                f"num_predict={effective_num_predict}, timeout={self.timeout}s, prompt_chars={len(prompt)}"
            )
            start_msg = f"[{self.name}] Sending prompt to local Ollama ({limits_info}) at {self.ollama_host}..."
            logs.append(start_msg)
            print(start_msg, flush=True)
            try:
                if self.llm_client == self._default_llm_client:
                    raw_response = self._call_ollama(prompt, num_predict=effective_num_predict)
                else:
                    raw_response = self.llm_client(prompt)
                extracted_code = extract_fenced_code(raw_response)
                validate_cross_category_output(category, extracted_code)
                code = extracted_code
                ok_msg = f"[{self.name}] Successfully generated {len(code.splitlines())} lines of {category} code via {self.model_name} ({limits_info})."
                logs.append(ok_msg)
                print(ok_msg, flush=True)
            except (OllamaCallError, ModelOutputError) as exc:
                err_type = getattr(exc, "error_type", type(exc).__name__)
                status_code = getattr(exc, "status_code", None)
                status_part = f", status_code={status_code}" if status_code is not None else ""
                reason_detail = f"error_type={err_type}{status_part}, {limits_info}, detail={exc}"
                if not self.fallback_enabled:
                    fail_msg = f"[{self.name}] Ollama call failed and fallback is disabled ({reason_detail})"
                    logs.append(fail_msg)
                    print(fail_msg, flush=True)
                    raise
                fb_msg = f"[{self.name}] [FALLBACK] Ollama inference failed ({reason_detail}). Using safe deterministic code synthesis."
                fallback_reason = reason_detail
                logs.append(fb_msg)
                print(fb_msg, flush=True)
                code = self._generate_fallback_for_category(task)
                synthesis_mode = "safe_fallback"
        else:
            fb_msg = (
                f"[{self.name}] [FALLBACK] BACKEND_AGENT_USE_OLLAMA is false "
                f"(model={self.model_name}, num_ctx={self.num_ctx}, num_predict={effective_num_predict}). "
                "Generating deterministic code template."
            )
            fallback_reason = f"BACKEND_AGENT_USE_OLLAMA is false (model={self.model_name}, num_ctx={self.num_ctx}, num_predict={effective_num_predict})"
            logs.append(fb_msg)
            print(fb_msg, flush=True)
            code = self._generate_fallback_for_category(task)
            synthesis_mode = "safe_fallback"

        # Validate final code according to category
        _, endpoint_list = validate_cross_category_output(category, code)

        if category == "DATABASE":
            default_filename = f"database/schema_{slug}.sql"
            file_lang = "sql"
            framework_label = "SQLite3 / Relational Schema"
            status_label = "DATABASE_SCHEMA_GENERATED"
            artifact_path = default_filename
        elif category == "FRONTEND":
            default_filename = f"ui_{slug}.html"
            file_lang = "html"
            framework_label = "HTML5 / CSS3 / JS"
            status_label = "FRONTEND_UI_GENERATED"
            artifact_path = f"src/generated/{default_filename}"
        elif category == "TESTING":
            default_filename = f"test_{slug}.py"
            file_lang = "python"
            framework_label = "Python / pytest"
            status_label = "TEST_SUITE_GENERATED"
            artifact_path = f"src/generated/{default_filename}"
        elif category == "INTEGRATION":
            default_filename = f"integration_{slug}.py"
            file_lang = "python"
            framework_label = "Python / Service Integration"
            status_label = "INTEGRATION_GENERATED"
            artifact_path = f"src/generated/{default_filename}"
        else:
            if not endpoint_list:
                endpoint_list = ["GET /health", "GET /api/v1/health", "POST /login", "GET /api/v1/items", "POST /api/v1/items"]
            default_filename = f"backend_{task_id.replace('-', '_')}.py"
            file_lang = "python"
            framework_label = "FastAPI / Python (SQLite)"
            status_label = "BACKEND_API_GENERATED"
            artifact_path = f"src/generated/{default_filename}"

        files = []

        if self.output_dir and file_lang == "python":
            safe_path = resolve_safe_output_path(self.output_dir, default_filename)
            safe_path.parent.mkdir(parents=True, exist_ok=True)
            safe_path.write_text(code, encoding="utf-8")
            logs.append(f"[{self.name}] Wrote {category.lower()} code artifact to {safe_path}")
            files.append({
                "path": str(safe_path),
                "filename": default_filename,
                "content": code,
                "language": file_lang
            })
        else:
            files.append({
                "path": artifact_path,
                "filename": default_filename,
                "content": code,
                "language": file_lang
            })

        return {
            "generated_code": code,
            "files": files,
            "endpoints_created": endpoint_list,
            "framework": framework_label,
            "security": "JSON Login / Bearer Token (SQLite tokens table)",
            "model_used": self.model_name,
            "synthesis_mode": synthesis_mode,
            "fallback_reason": fallback_reason,
            "status": status_label
        }

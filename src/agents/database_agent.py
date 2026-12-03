"""
Database Specialist Agent implementation.
Designs database schemas, migrations, indices, and data persistence models
with a local Ollama model (default: llama3.2:3b).

S3-04 (Mahmut Karaalioğlu):
- The task description and project context are sent to the local Ollama model.
- The SQL in the reply is extracted and executed against a throw-away in-memory
  SQLite database. Only replies that really create at least one table pass.
- ATTACH / DETACH / VACUUM / PRAGMA / load_extension are refused, so a model
  reply can never create or touch a file on disk while being validated.
- Broken model output raises ModelOutputError -> BaseAgent marks the task FAILED.
- CHECK constraints are rejected during validation (matching analyzer rules for small
  models); on any SQL validation failure, the agent automatically re-requests a
  corrected schema with the exact error feedback (up to ``max_validation_retries``).
- When Ollama is unreachable the agent returns a clearly labelled fallback schema
  (FALLBACK_ENABLED=true); with fallback disabled the task fails.
- The agent never writes to disk itself: the generated .sql file is returned in
  output_artifacts["files"] and the Master Orchestrator writes it into
  workspaces/{run_id}/ through src/master/workspace.py.
"""

import json
import os
import re
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Any, List, Optional, Callable

from src.agents.base_agent import BaseAgent, AgentCapabilityProfile


class ModelOutputError(ValueError):
    """The model answered, but the answer is not a usable SQL schema."""


class OllamaCallError(RuntimeError):
    """Ollama could not be reached or returned an HTTP / protocol error."""

    def __init__(self, message: str, error_type: str = "UNKNOWN", status_code: Optional[int] = None):
        super().__init__(message)
        self.error_type = error_type  # TIMEOUT, CONNECTION_REFUSED, NOT_FOUND, HTTP_ERROR, INVALID_RESPONSE
        self.status_code = status_code


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        return max(0, int(value.strip()))
    except ValueError:
        return default


DEFAULT_MAX_VALIDATION_RETRIES = 2


def _is_ollama_reachable(host: str, timeout: float = 1.0) -> bool:
    """Quick TCP check so an offline Ollama fails fast instead of waiting for the full timeout."""
    try:
        parsed = urllib.parse.urlparse(host)
        hostname = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((hostname, port), timeout=timeout):
            return True
    except OSError:
        return False


_SQL_BLOCK = re.compile(r"```[ \t]*(?:sql|sqlite|postgresql|postgres)?[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_FORBIDDEN_SQL = re.compile(r"\b(ATTACH|DETACH|VACUUM|PRAGMA|LOAD_EXTENSION)\b", re.IGNORECASE)
_CHECK_CONSTRAINT = re.compile(r"\bCHECK\s*\(", re.IGNORECASE)
_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_SQL_NON_CODE = re.compile(
    r"--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"",
    re.DOTALL,
)
SQL_VALIDATION_TIMEOUT_SECONDS = 5.0


def extract_sql(raw_response: str) -> str:
    """Takes the longest fenced SQL block from the model reply, or the whole reply if none is fenced."""
    if not raw_response or not raw_response.strip():
        raise ModelOutputError("Model boş yanıt döndürdü.")
    blocks = [b.strip() for b in _SQL_BLOCK.findall(raw_response) if b.strip()]
    if blocks:
        return max(blocks, key=len)
    return raw_response.strip()


def _deny_dangerous(action, arg1, arg2, db_name, trigger):
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH, sqlite3.SQLITE_PRAGMA):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() == "load_extension":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _split_sql_statements(sql: str) -> List[str]:
    """Splits a SQL script on semicolons outside quotes and comments, skipping empty chunks."""
    statements: List[str] = []
    buf: List[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            end = sql.find("\n", i + 2)
            if end == -1:
                buf.append(sql[i:])
                break
            buf.append(sql[i:end + 1])
            i = end + 1
        elif ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                buf.append(sql[i:])
                break
            buf.append(sql[i:end + 2])
            i = end + 2
        elif ch in ("'", '"'):
            quote = ch
            j = i + 1
            while j < n:
                if sql[j] == quote:
                    if j + 1 < n and sql[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(sql[i:j])
            i = j
        elif ch == ";":
            chunk = "".join(buf).strip()
            if chunk and _SQL_COMMENT.sub("", chunk).strip():
                statements.append(chunk)
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    tail = "".join(buf).strip()
    if tail and _SQL_COMMENT.sub("", tail).strip():
        statements.append(tail)
    return statements


def _norm_ident(value: Any) -> str:
    return re.sub(r"[^a-z0-9_]", "_", str(value or "").strip().lower()).strip("_")


def extract_contract_requirements(shared_contract: Optional[Dict[str, Any]]) -> Dict[str, List[str]]:
    """
    Extracts ``{table_name: [column_name, ...]}`` from ``shared_contract['entities']``.
    Preserves field order and deduplicates names; returns ``{}`` when no contract is given.
    """
    if not isinstance(shared_contract, dict):
        return {}
    requirements: Dict[str, List[str]] = {}
    for ent in shared_contract.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        table = _norm_ident(ent.get("table") or ent.get("name"))
        if not table:
            continue
        cols: List[str] = requirements.setdefault(table, [])
        for field in ent.get("fields") or []:
            raw_name = field.get("name") if isinstance(field, dict) else field
            col = _norm_ident(raw_name)
            if col and col not in cols:
                cols.append(col)
    return requirements


def _format_contract_checklist(shared_contract: Optional[Dict[str, Any]]) -> str:
    """Flat, readable list of required tables and columns so small models never drop fields like user_id."""
    if not isinstance(shared_contract, dict):
        return ""
    lines: List[str] = []
    for ent in shared_contract.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        table = _norm_ident(ent.get("table") or ent.get("name"))
        if not table:
            continue
        parts: List[str] = []
        for field in ent.get("fields") or []:
            if isinstance(field, dict):
                col = _norm_ident(field.get("name"))
                ftype = str(field.get("type") or "text").strip().lower()
                if col:
                    parts.append(f"{col} ({ftype})")
            else:
                col = _norm_ident(field)
                if col:
                    parts.append(f"{col} (text)")
        if parts:
            lines.append(f"- {table}: {', '.join(parts)}")
    if not lines:
        return ""
    return (
        "Required tables and columns from shared_contract (you MUST include EVERY table and EVERY column "
        "listed below, especially relation/foreign-key columns like user_id):\n"
        + "\n".join(lines)
        + "\n"
    )


def _describe_created_tables(conn: sqlite3.Connection) -> str:
    """Returns a compact summary like ``users(id, email), bookings(id, member_id)`` for error feedback."""
    conn.set_authorizer(None)
    conn.set_progress_handler(None, 0)
    tables = [
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    parts = []
    for tbl in tables:
        quoted = tbl.replace('"', '""')
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{quoted}")').fetchall()]
        parts.append(f"{tbl}({', '.join(cols)})")
    return ", ".join(parts)


def _sql_repair_guidance(error: str) -> str:
    """Returns concrete, error-specific repair instructions for the retry prompt."""
    low = (error or "").lower()
    if "ortak sözleşmedeki" in low or "eksik sütunlar" in low or "eksik tablo" in low:
        return (
            "Your schema is missing required tables or columns from shared_contract. "
            "Add EVERY missing table and EVERY missing column listed in the validation error "
            "(especially relation columns like user_id) to the corresponding CREATE TABLE IF NOT EXISTS "
            "statements using the exact table and column names from shared_contract."
        )
    if "no such column" in low:
        return (
            "Every column referenced in CREATE INDEX or FOREIGN KEY(...) MUST exist in that table's "
            "CREATE TABLE definition. Either add the missing column to the CREATE TABLE statement or "
            "fix the index / foreign key column name to match an existing column shown above."
        )
    if "no such table" in low:
        return (
            "Define every table with CREATE TABLE IF NOT EXISTS BEFORE referencing it in any "
            "CREATE INDEX or FOREIGN KEY statement, and check table name spelling."
        )
    if "duplicate column" in low:
        return "Remove duplicate column names inside the same CREATE TABLE definition."
    if "check" in low:
        return "Remove every CHECK(...) constraint completely from the SQL."
    if "syntax error" in low:
        return (
            "Fix the SQLite 3 syntax error (check commas, parentheses, and remove non-SQLite keywords "
            "like SERIAL, AUTO_INCREMENT, UNSIGNED, ENUM, or ENGINE)."
        )
    if "hiçbir tablo oluşturmuyor" in low or "create table" in low:
        return "Include at least one valid CREATE TABLE IF NOT EXISTS statement matching the project entities."
    return "Fix the exact SQLite validation error above so every statement executes cleanly in SQLite 3."


def validate_sql_schema(sql: str, *, allow_check: bool = False,
                        shared_contract: Optional[Dict[str, Any]] = None) -> Dict[str, List[str]]:
    """
    Executes the script in an isolated in-memory SQLite database and returns the
    objects it created: {"tables": [...], "indexes": [...], "views": [...], "triggers": [...]}.
    Raises ModelOutputError if the script is not valid SQL, violates rules (e.g. forbidden
    statements, CHECK constraints when ``allow_check=False``, or missing tables/columns from
    ``shared_contract``), or creates no table.
    """
    if not sql or not sql.strip():
        raise ModelOutputError("SQL çıktısı boş.")
    code_only = _SQL_NON_CODE.sub(" ", sql)
    forbidden = _FORBIDDEN_SQL.search(code_only)
    if forbidden:
        raise ModelOutputError(f"SQL çıktısında izin verilmeyen ifade var: {forbidden.group(1).upper()}")
    if not allow_check and _CHECK_CONSTRAINT.search(code_only):
        raise ModelOutputError("SQL çıktısında yasaklanan CHECK kısıtı kullanılmış (CHECK kullanma kuralı ihlali).")

    conn = sqlite3.connect(":memory:")
    deadline = time.monotonic() + SQL_VALIDATION_TIMEOUT_SECONDS
    use_executescript = bool(re.search(r"\bBEGIN\b", code_only, re.IGNORECASE))
    statements = [] if use_executescript else _split_sql_statements(sql)
    current_stmt = ""
    actual_columns: Dict[str, set] = {}
    existing_summary = ""
    try:
        conn.set_authorizer(_deny_dangerous)
        # Abort runaway scripts (e.g. an endless WITH RECURSIVE) instead of hanging the agent
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        try:
            if use_executescript or not statements:
                conn.executescript(sql)
            else:
                for stmt in statements:
                    current_stmt = stmt
                    conn.execute(stmt)
        except sqlite3.Error as exc:
            if time.monotonic() > deadline:
                raise ModelOutputError(
                    f"SQL doğrulaması {SQL_VALIDATION_TIMEOUT_SECONDS} saniyede tamamlanamadı.") from exc
            detail = f"Model çıktısı geçerli SQLite SQL değil: {exc}"
            if current_stmt:
                compact = " ".join(current_stmt.split())[:220]
                detail += f" | Hatalı ifade: {compact}"
            if any(k in str(exc).lower() for k in ("no such column", "no such table")):
                existing = _describe_created_tables(conn)
                if existing:
                    detail += f" | Mevcut tablolar: {existing}"
            raise ModelOutputError(detail) from exc
        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)
        rows = conn.execute(
            "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        for obj_type, name in rows:
            if obj_type == "table":
                quoted = name.replace('"', '""')
                cols = {r[1].lower() for r in conn.execute(f'PRAGMA table_info("{quoted}")').fetchall()}
                actual_columns[name.lower()] = cols
        if shared_contract:
            existing_summary = _describe_created_tables(conn)
    finally:
        conn.close()

    objects: Dict[str, List[str]] = {"tables": [], "indexes": [], "views": [], "triggers": []}
    plural = {"table": "tables", "index": "indexes", "view": "views", "trigger": "triggers"}
    for obj_type, name in rows:
        if obj_type in plural:
            objects[plural[obj_type]].append(name)
    if not objects["tables"]:
        raise ModelOutputError("SQL çıktısı hiçbir tablo oluşturmuyor (CREATE TABLE bulunamadı).")

    required = extract_contract_requirements(shared_contract)
    if required:
        missing_parts: List[str] = []
        for table, fields in required.items():
            if table not in actual_columns:
                missing_parts.append(f"eksik tablo '{table}' (gerekli sütunlar: {', '.join(fields)})")
                continue
            cols = actual_columns[table]
            missing_cols = [
                f for f in fields
                if f not in cols and not (f == "password" and "password_hash" in cols)
            ]
            if missing_cols:
                missing_parts.append(f"'{table}' tablosunda eksik sütunlar: {', '.join(missing_cols)}")
        if missing_parts:
            msg = "SQL şeması ortak sözleşmedeki zorunlu tablo/alanları eksik bırakmış: " + "; ".join(missing_parts)
            if existing_summary:
                msg += f" | Mevcut tablolar: {existing_summary}"
            raise ModelOutputError(msg)

    return objects


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", value or "").strip("_").lower()
    return slug or "generated"


class DatabaseAgent(BaseAgent):
    """Specialized Agent for Database Schema Design & Migrations."""

    def __init__(self, agent_id: str = None, name: str = "Database Schema Agent", model_name: str = "llama3.2:3b",
                 use_ollama: Optional[bool] = None, ollama_host: Optional[str] = None,
                 timeout: Optional[float] = None, fallback_enabled: Optional[bool] = None,
                 llm_client: Optional[Callable[[str], str]] = None,
                 max_validation_retries: Optional[int] = None):
        profile = AgentCapabilityProfile(
            coding_score=94.0,
            reasoning_score=90.0,
            context_capacity=88.0,
            specialties=["database", "sql", "migrations", "indexing", "orm"]
        )
        super().__init__(agent_id=agent_id, name=name, model_name=model_name, capability_profile=profile)
        self.use_ollama = _env_flag("DATABASE_AGENT_USE_OLLAMA", True) if use_ollama is None else use_ollama
        self.ollama_host = (ollama_host or os.getenv("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        self.timeout = float(timeout if timeout is not None else os.getenv("OLLAMA_TIMEOUT", "180"))
        self.fallback_enabled = _env_flag("FALLBACK_ENABLED", True) if fallback_enabled is None else fallback_enabled
        self.max_validation_retries = (
            _env_int("DATABASE_AGENT_MAX_VALIDATION_RETRIES", DEFAULT_MAX_VALIDATION_RETRIES)
            if max_validation_retries is None else max(0, int(max_validation_retries))
        )
        # Injectable for tests; defaults to a real HTTP call to Ollama
        self.llm_client = llm_client or self._call_ollama

    # ------------------------------------------------------------------
    # Main entry
    # ------------------------------------------------------------------
    def _process(self, task: Dict[str, Any], logs: List[str]) -> Dict[str, Any]:
        task_id = task.get("task_id", "task-db")
        filename = f"database/schema_{_safe_slug(task_id)}.sql"
        logs.append(f"[{self.name}] Analyzing entity relationships and relational integrity for '{task_id}'...")

        if not self.use_ollama:
            logs.append(f"[{self.name}] Ollama disabled (DATABASE_AGENT_USE_OLLAMA=false); using labelled template schema.")
            return self._build_result(task, self._fallback_schema(task), filename,
                                      generation_mode="template", model_used=None)

        prompt = self.build_prompt(task)
        shared_contract = (task.get("context_artifacts") or {}).get("shared_contract")
        total_attempts = 1 + self.max_validation_retries

        try:
            for attempt in range(1, total_attempts + 1):
                self._current_attempt = attempt
                if attempt == 1:
                    logs.append(f"[{self.name}] Sending schema prompt to local Ollama model '{self.model_name}' at {self.ollama_host}...")
                try:
                    raw = self.llm_client(prompt)
                except OllamaCallError as exc:
                    if not self.fallback_enabled:
                        logs.append(f"[{self.name}] Ollama call failed and fallback is disabled: {exc}")
                        raise
                    logs.append(f"[{self.name}] [FALLBACK] Ollama unavailable ({exc.error_type}): {exc}. Using labelled fallback schema.")
                    return self._build_result(task, self._fallback_schema(task), filename,
                                              generation_mode="fallback", model_used=None, fallback_reason=exc.error_type)

                sql = None
                try:
                    sql = extract_sql(raw)
                    objects = validate_sql_schema(sql, allow_check=False, shared_contract=shared_contract)
                except ModelOutputError as exc:
                    if attempt < total_attempts:
                        logs.append(
                            f"[{self.name}] SQL doğrulama hatası (deneme {attempt}/{total_attempts}): {exc} "
                            f"Düzeltilmiş SQL '{self.model_name}' modelinden yeniden isteniyor..."
                        )
                        prompt = self.build_retry_prompt(task, sql or raw or "", str(exc))
                        continue
                    logs.append(f"[{self.name}] SQL doğrulaması {total_attempts} deneme sonunda başarısız oldu: {exc}")
                    raise

                logs.append(
                    f"[{self.name}] Model SQL validated in in-memory SQLite "
                    f"(attempt {attempt}/{total_attempts}): {len(objects['tables'])} tables, {len(objects['indexes'])} indexes."
                )
                return self._build_result(task, sql, filename, generation_mode="ollama",
                                          model_used=self.model_name, objects=objects,
                                          validation_retries=attempt - 1)
        finally:
            self._current_attempt = 1

        raise ModelOutputError("SQL üretimi tamamlanamadı.")

    # ------------------------------------------------------------------
    # Prompt / result helpers
    # ------------------------------------------------------------------
    def build_prompt(self, task: Dict[str, Any]) -> str:
        context = task.get("context_artifacts") or {}
        context_text = json.dumps(context, ensure_ascii=False, indent=2)[:6000] if context else "(none)"
        checklist = _format_contract_checklist(context.get("shared_contract"))
        return (
            "You are a senior database engineer. Design a relational database schema.\n"
            "Rules:\n"
            "- Reply with exactly one ```sql code block and nothing else.\n"
            "- The SQL must run unchanged on SQLite 3 (no SERIAL, no ENUM, no schema names).\n"
            "- Use ONLY CREATE TABLE IF NOT EXISTS and CREATE INDEX IF NOT EXISTS statements,\n"
            "  with INTEGER PRIMARY KEY, NOT NULL, UNIQUE, and FOREIGN KEY ... REFERENCES constraints.\n"
            "- Every column referenced in CREATE INDEX or FOREIGN KEY MUST be declared in that table's CREATE TABLE.\n"
            "- Do NOT use CHECK constraints, triggers, subqueries, PRAGMA, ATTACH, DETACH, or VACUUM.\n"
            "- Add CREATE INDEX IF NOT EXISTS statements only for columns that exist in the table.\n"
            "- If project context includes a shared_contract, you MUST include EVERY table and EVERY column "
            "from shared_contract (especially relation columns like user_id).\n\n"
            f"{checklist}"
            f"Task title: {task.get('title', '')}\n"
            f"Task description: {task.get('description', '')}\n"
            f"Project context:\n{context_text}\n"
        )

    def build_retry_prompt(self, task: Dict[str, Any], previous_output: str, error: str) -> str:
        """Builds a targeted repair prompt showing the exact SQLite validation error and rejected SQL."""
        snippet = (previous_output or "").strip()[:2500]
        guidance = _sql_repair_guidance(error)
        return (
            "IMPORTANT — Your previous SQLite schema FAILED validation and was REJECTED.\n"
            f"Validation error: {error}\n"
            f"How to fix: {guidance}\n"
            "Rules for your corrected reply:\n"
            "- Return the FULL corrected SQLite 3 schema inside exactly one ```sql code block and nothing else.\n"
            "- Do NOT use ANY CHECK(...) constraints, triggers, subqueries, PRAGMA, ATTACH, DETACH, or VACUUM.\n"
            "- Double-check that every table and column referenced in CREATE INDEX and FOREIGN KEY exists in CREATE TABLE.\n\n"
            f"Previous rejected SQL:\n```sql\n{snippet}\n```\n\n"
            "Original task reference:\n"
            f"{self.build_prompt(task)}"
        )

    def _build_result(self, task: Dict[str, Any], sql: str, filename: str, generation_mode: str,
                      model_used: Optional[str], objects: Optional[Dict[str, List[str]]] = None,
                      fallback_reason: Optional[str] = None,
                      validation_retries: int = 0) -> Dict[str, Any]:
        objects = objects or validate_sql_schema(sql, allow_check=(generation_mode != "ollama"))
        result = {
            "files": [{"filename": filename, "content": sql.rstrip() + "\n", "language": "sql"}],
            "generated_sql": sql,
            "tables_designed": objects["tables"],
            "indexes_created": objects["indexes"],
            "database_engine": "SQLite",
            "migration_version": f"001_{_safe_slug(task.get('task_id', 'schema'))}",
            "model_used": model_used,
            "generation_mode": generation_mode,
            "validation_retries": validation_retries,
            "status": "DATABASE_SCHEMA_GENERATED" if generation_mode == "ollama" else "DATABASE_SCHEMA_FALLBACK",
        }
        if fallback_reason:
            result["fallback_reason"] = fallback_reason
        return result

    def _fallback_schema(self, task: Dict[str, Any]) -> str:
        """Deterministic, valid SQLite schema used only when the model cannot be reached."""
        task_id = task.get("task_id", "task-db")
        return f"""-- FALLBACK SCHEMA (generated without a model; Ollama was not used)
-- Task: {_safe_slug(task_id)}

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'ARCHIVED')),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users (id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects (owner_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_user ON audit_log (user_id);
"""

    # ------------------------------------------------------------------
    # Ollama transport
    # ------------------------------------------------------------------
    def _call_ollama(self, prompt: str) -> str:
        """POSTs the prompt to Ollama /api/generate and returns the 'response' text."""
        if not _is_ollama_reachable(self.ollama_host, timeout=1.0):
            raise OllamaCallError(f"Ollama sunucusuna bağlanılamadı ({self.ollama_host}).",
                                  error_type="CONNECTION_REFUSED")
        seed = 42 + max(0, getattr(self, "_current_attempt", 1) - 1)
        body = json.dumps({
            "model": self.model_name,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.1, "seed": seed, "num_predict": 1536}
        }).encode("utf-8")
        req = urllib.request.Request(f"{self.ollama_host}/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise OllamaCallError(f"Model '{self.model_name}' Ollama üzerinde bulunamadı (HTTP 404).",
                                      error_type="NOT_FOUND", status_code=404)
            raise OllamaCallError(f"Ollama HTTP {e.code} hatası döndürdü.", error_type="HTTP_ERROR", status_code=e.code)
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)) or "timed out" in str(e.reason).lower():
                raise OllamaCallError(f"Ollama isteği zaman aşımına uğradı ({self.timeout}s).", error_type="TIMEOUT")
            raise OllamaCallError(f"Ollama sunucusuna bağlanılamadı ({self.ollama_host}).", error_type="CONNECTION_REFUSED")
        except (socket.timeout, TimeoutError):
            raise OllamaCallError(f"Ollama isteği zaman aşımına uğradı ({self.timeout}s).", error_type="TIMEOUT")

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise OllamaCallError("Ollama yanıtı JSON değil.", error_type="INVALID_RESPONSE")
        if not isinstance(data, dict) or not isinstance(data.get("response"), str):
            raise OllamaCallError("Ollama yanıtında 'response' alanı yok.", error_type="INVALID_RESPONSE")
        return data["response"]

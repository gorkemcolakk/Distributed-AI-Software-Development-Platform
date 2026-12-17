"""
Master Agent Orchestrator.
Main entrypoint connecting decomposition, capability evaluation, task scheduling,
contract envelope packaging (S3-01), and local/distributed agent execution.
"""

import hashlib
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, List, Optional, Tuple
from src.master.analyzer import RequirementsAnalyzer
from src.master.app_model import auth_paths
from src.master.capability_eval import CapabilityEvaluator
from src.master.scheduler import TaskScheduler, DagValidationError  # noqa: F401 (re-exported for callers)
from src.master.workspace import (
    RunWorkspace,
    UnsafePathError,
    DEFAULT_WORKSPACE_ROOT,
    normalize_relative_path,
)
from src.master.conflicts import SchemaConflictDetector
from src.master.retry_policy import RetryPolicy, TRANSIENT, classify_failure, failure_code
from src.agents.base_agent import BaseAgent, TaskCategory, TaskResult, AgentStatus
from src.contracts import (
    CONTRACT_VERSION,
    DEFAULT_TASK_TIMEOUT_SECONDS,
    ArtifactManifest,
    ManifestReportContract,
    DuplicateTaskTracker,
    OrchestratorTaskRecordContract_v1,
    OrchestratorTaskStatus,
    WorkerErrorCode,
    build_task_envelope,
    normalize_worker_status,
    validate_master_tasks,
)
from src.master import (browser_check, contract_completion, db_manager, generated_tests, page_scaffold, scaffold,
                        smoke_test, spec_reader)
from src.security.error_classification import classify_task_result, ErrorKind
from src.security.input_validation import validate_requirement_text
from src.security.output_sanitizer import redact_secrets, safe_log_message

logger = logging.getLogger(__name__)

# Tasks whose whole job is to produce files; a SUCCESS without files counts as a failure
CODE_CATEGORIES = frozenset({"DATABASE", "BACKEND", "FRONTEND", "TESTING"})


# Generation modes that mean "the model did not deliver, a canned template was returned instead"
FALLBACK_MODES = frozenset({"fallback", "safe_fallback", "template"})
PAGE_SUFFIXES = (".html", ".htm")
SQL_SUFFIXES = (".sql",)


def check_remote_database_output(category: str, agent: Any, raw_files: List[Any]) -> Optional[str]:
    """
    S5 (30 Nov): mirrors the #63 FRONTEND .html guard for DATABASE tasks.
    When a remote worker answers a DATABASE task without any .sql file (e.g. DATABASE failed over
    to the remote backend worker, which wrote a .py file instead of a schema), reject the result
    as CONTRACT_VIOLATION so it fails over or fails honestly instead of being marked COMPLETED.
    """
    if category != "DATABASE" or not raw_files or not getattr(agent, "endpoint_url", None):
        return None
    has_sql = any(
        str(f.get("filename") or f.get("path") or "").lower().endswith(SQL_SUFFIXES)
        for f in raw_files if isinstance(f, dict)
    )
    if has_sql:
        return None
    return f"[{WorkerErrorCode.CONTRACT_VIOLATION.value}] {agent.name} veritabanı görevinde SQL şeması (.sql) üretmedi"


def check_remote_backend_output(category: str, agent: Any, raw_files: List[Any]) -> Optional[str]:
    """
    S5 (1 Dec): same structure as the #63 FRONTEND .html guard and check_remote_database_output, for BACKEND tasks.
    When a remote worker answers a BACKEND task without a FastAPI application (a .py file that contains
    "FastAPI(" and whose name does not start with "test"), e.g. the task failed over to the remote testing
    worker, which only wrote a test file, reject the result as CONTRACT_VIOLATION so it fails over or fails
    honestly instead of being marked COMPLETED (book-club run: the task went to the testing worker, which wrote
    a test file, and it was accepted).
    """
    if category != "BACKEND" or not raw_files or not getattr(agent, "endpoint_url", None):
        return None
    for f in raw_files:
        if not isinstance(f, dict):
            continue
        path = str(f.get("filename") or f.get("path") or "").replace("\\", "/")
        name = os.path.basename(path).lower()
        if name.endswith(".py") and not name.startswith("test") and "FastAPI(" in str(f.get("content") or ""):
            return None
    return f"[{WorkerErrorCode.CONTRACT_VIOLATION.value}] {agent.name} arka uç görevinde FastAPI uygulaması (.py) üretmedi"


def check_testing_output(category: str, agent: Any, raw_files: List[Any],
                         context: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """
    S5 (4 Dec): the last of the category guards. When the TESTING task fails over to an agent that answers
    with something else (the Frontend agent writes ui_task_qa_1.html), there are no tests to run but the task
    looked COMPLETED. A test file pytest collects (test_*.py or *_test.py, the rule generated_tests uses) is
    required, from a remote worker or a local agent alike (a page is never a test); otherwise
    CONTRACT_VIOLATION and the next agent is tried. No files at all (the Testing agent's labelled template)
    is left to the other checks.

    S5 (6 Dec): in the course registration run the test file came from a failover agent and called
    TestClient("http://localhost:8000") without importing the backend, so 0/4 tests could run. When the task's
    context names the backend (code_under_test), a test file must import that module and pass the app to
    TestClient (testing_agent.find_testclient_problems, the rule the agents check themselves since #93).
    A test file that does not parse is left to pytest.
    """
    if category != "TESTING" or not raw_files:
        return None
    tests = [f for f in raw_files
             if isinstance(f, dict) and generated_tests.is_test_file(f.get("filename") or f.get("path") or "")]
    if not tests:
        return f"[{WorkerErrorCode.CONTRACT_VIOLATION.value}] {agent.name} test görevinde test dosyası (test_*.py) üretmedi"
    from src.agents.testing_agent import find_testclient_problems
    problems: List[str] = []
    for f in tests:
        try:
            found = find_testclient_problems(str(f.get("content") or ""), context or {})
        except SyntaxError:
            return None
        if not found:
            return None
        problems.extend(found)
    return (f"[{WorkerErrorCode.CONTRACT_VIOLATION.value}] {agent.name} test görevinde backend'i çalıştırmayan "
            f"test yazdı: {problems[0]}")


def repair_test_imports(category: str, raw_files: List[Any], context: Optional[Dict[str, Any]] = None) -> List[str]:
    """
    S5 (17 Dec, bug reporting run): Berat's test file imported `Bug` from `backend_task_be_1.models`, which
    does not exist, and never used it; pytest stopped at the ImportError and 0 tests ran. The Master applies
    the Testing agent's own clean-up to every test file before it is written, so a worker that has not
    pulled the fix is covered too: unused imports from the backend that cannot work are removed and missing
    standard imports (uuid, json...) are added. Returns what was changed; files that do not parse are left.
    """
    if category != "TESTING" or not raw_files:
        return []
    from src.agents.testing_agent import add_missing_imports, backend_defined_names, drop_unused_backend_imports
    backend_names = backend_defined_names(context or {})
    changes: List[str] = []
    for f in raw_files:
        if not isinstance(f, dict) or not generated_tests.is_test_file(f.get("filename") or f.get("path") or ""):
            continue
        code = str(f.get("content") or "")
        code, dropped = drop_unused_backend_imports(code, backend_names)
        code, added = add_missing_imports(code)
        if dropped or added:
            f["content"] = code
            changes += [f"silindi: {d}" for d in dropped] + [f"eklendi: {a}" for a in added]
    return changes


SKELETON_HEADER = "BACKEND SKELETON (complete it, keep the plumbing):"
RULES_HEADER = {
    TaskCategory.BACKEND: "BUSINESS RULES of the requirement (enforce each one in the endpoint logic, raise HTTPException with the given code when it is broken):",
}
# S5 (3 Dec): an attached document can make the requirement tens of thousands of characters long. The
# planner reads all of it; the agents get its beginning only, because they cut their whole context to
# 4000-6000 characters and the shared contract comes after the requirement there.
AGENT_REQUIREMENT_CHARS = 1500
AGENT_REQUIREMENT_CUT = ("[...] (long requirement shortened: the Master planner read all of it, "
                         "follow the shared_contract)")


# 11 Dec: for a written specification (contract["spec"]) the agents that build the app get the document itself
# in their task description (their context JSON is cut at 4000-6000 characters, the contract is not enough to
# know the screens, labels and messages). TESTING gets only the endpoint sections (its model has a small window).
SPEC_HEADER = "SPECIFICATION (the requirement document; build exactly what it says, nothing it puts out of scope):"
API_SPEC_HEADER = "API SPECIFICATION (from the requirement document):"
SPEC_DOCUMENT_CHARS = 9000


def spec_block(category: Any, contract: Optional[Dict[str, Any]], requirement_text: str) -> str:
    """The part of the requirement document the agent of this category gets, or "" (no specification)."""
    if not contract or not contract.get("spec"):
        return ""
    if category in (TaskCategory.BACKEND, TaskCategory.FRONTEND):
        return f"{SPEC_HEADER}\n{spec_reader.condensed(requirement_text, SPEC_DOCUMENT_CHARS)}"
    if category == TaskCategory.TESTING:
        parts = [str(ep.get("spec")) for ep in contract.get("endpoints") or [] if isinstance(ep, dict) and ep.get("spec")]
        return (f"{API_SPEC_HEADER}\n" + "\n".join(f"- {p}" for p in parts)) if parts else ""
    return ""


def requirement_for_agents(requirement_text: str) -> str:
    """The requirement as the agents see it: unchanged when short, otherwise its beginning plus a note."""
    text = str(requirement_text or "")
    if len(text) <= AGENT_REQUIREMENT_CHARS:
        return text
    head = text[:AGENT_REQUIREMENT_CHARS]
    space = max(head.rfind(" "), head.rfind("\n"))
    if space > AGENT_REQUIREMENT_CHARS // 2:
        head = head[:space]
    return f"{head.rstrip()}\n{AGENT_REQUIREMENT_CUT}"


def restore_backend_plumbing(dispatch_task: Dict[str, Any], raw_files: List[Any],
                             skeleton: Optional[str] = None) -> List[str]:
    """
    2 Dec: write the Master's skeleton plumbing back into the BACKEND file when the model edited it (see
    scaffold.restore_plumbing). The skeleton is taken from the task description the Master sent, unless given.
    Changes raw_files in place; returns the names of the files that were corrected.
    """
    if skeleton is None:
        description = str(dispatch_task.get("description") or "")
        if SKELETON_HEADER not in description:
            return []
        block = description.split(SKELETON_HEADER, 1)[1]
        if "```python\n" not in block:
            return []
        skeleton = block.split("```python\n", 1)[1].rsplit("```", 1)[0]
    fixed = []
    for entry in raw_files:
        if not isinstance(entry, dict) or not str(entry.get("filename") or entry.get("path") or "").endswith(".py"):
            continue
        restored = scaffold.restore_plumbing(str(entry.get("content") or ""), skeleton)
        if restored is not None:
            entry["content"] = restored
            fixed.append(str(entry.get("filename") or entry.get("path")))
        entry["content"] = scaffold.ensure_main_block(str(entry.get("content") or ""))
    return fixed


RUN_NOTE = "HOW_TO_RUN.md"


def run_note(project_title: str, backend: Optional[str], tests: List[str], auth: bool = True,
             tool: bool = False, roles: Optional[Dict[str, Any]] = None) -> str:
    """3 Dec: how to start the delivered app (the team opened the HTML file directly and saw errors).
    4 Dec: a game / tool has no sign-up unless it asked for one; the note says what the user does first."""
    if tool:
        first = "The game / tool opens on the page; every finished result is saved and shown in the list."
        if auth:
            first = "Sign up, log in; " + first[0].lower() + first[1:]
    elif auth:
        first = "Sign up, log in and use the app."
    else:
        first = "Use the app."
    if auth and roles:  # 12 Dec: "only admins can add books"
        seed = roles.get("seed") or {}
        first += {"first": f" The first user who signs up is the {roles['name']}; later users are normal users.",
                  "sent": f" The sign-up form has a role ({roles['name']} / {roles['other']}).",
                  "seed": f" Ready {roles['name']} account: {seed.get('identity')} / {seed.get('password')}."}[roles["assign"]]
    from src.master.app_model import short_title
    lines = [f"# {short_title(project_title) or project_title}", "",
             "This folder was generated by the Distributed AI Software Development Platform.", "",
             "## How to run", "",
             "1. Python 3.10 or newer must be installed.",
             "2. Open a terminal in this folder and install the packages:", "",
             "   ```", "   pip install fastapi uvicorn", "   ```", ""]
    if backend:
        lines += ["3. Start the app:", "", "   ```", f"   python {backend}", "   ```", "",
                  f"4. Open http://127.0.0.1:8000 in a browser. {first}",
                  "", "If port 8000 is in use, choose another port (PowerShell): `$env:PORT=8080; python " + backend + "`", "",
                  "Do not open the HTML file by double-clicking it: the page gets its data from the server and does not work without it.", ""]
    else:
        lines += ["No backend file was produced in this run.", ""]
    if tests:
        lines += ["## Tests", "", "   ```", "   pip install pytest httpx", "   python -m pytest " + " ".join(tests),
                  "   ```", ""]
    return "\n".join(lines)


def _now_iso() -> str:
    """UTC timestamp with milliseconds (S5-01 telemetry)."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


def build_run_telemetry(run_id: str, planning_ms: int, execution_ms: int, smoke_ms: int,
                        generated_tests_ms: int, total_ms: int,
                        attempt_logs: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """
    S5-01: one run's timings. A task starts with its first attempt and ends with its last one; its
    duration includes retries and failover. ``agent_busy_ms`` sums the attempts, so with parallel
    dispatch it can be larger than ``execution_ms`` (the wall clock).
    """
    tasks = {}
    for task_id, log in attempt_logs.items():
        timed = [a for a in log if a.get("started_at")]
        if not timed:
            continue
        tasks[task_id] = {
            "started_at": timed[0]["started_at"],
            "finished_at": timed[-1]["finished_at"],
            "duration_ms": sum(int(a.get("duration_ms") or 0) for a in timed),
            "attempts": len(timed),
            "agent": timed[-1].get("agent_name"),
        }
    busy = sum(t["duration_ms"] for t in tasks.values())
    return {
        "run_id": run_id,
        "planning_ms": planning_ms,
        "execution_ms": execution_ms,
        "smoke_test_ms": smoke_ms,
        "generated_tests_ms": generated_tests_ms,
        "total_ms": total_ms,
        "agent_busy_ms": busy,
        # > 1 means tasks really overlapped (parallel dispatch)
        "parallelism": round(busy / execution_ms, 2) if execution_ms else None,
        "tasks": tasks,
    }


def smoke_repair_rounds() -> int:
    """Rounds the Backend agent gets to fix its file (4 Dec: 1 by default, the Master's safety net follows)."""
    try:
        return max(1, min(3, int(os.environ.get("MASTER_SMOKE_REPAIR_ROUNDS", "1"))))
    except ValueError:
        return 1


def safety_net_enabled() -> bool:
    """4 Dec: when the backend still fails after the repair round, the Master replaces the failing endpoints
    with its own implementation (or the whole file). MASTER_SAFETY_NET=false keeps the model's best file."""
    return os.environ.get("MASTER_SAFETY_NET", "true").strip().lower() not in ("0", "false", "no", "off")


def tool_template_enabled() -> bool:
    """4 Dec: a game / tool the Master has a tested page for (XOX, calculator... tool_pages) is served from that
    page; the agent's page stays in the folder. MASTER_TOOL_TEMPLATE=false serves the agent's page when usable."""
    return os.environ.get("MASTER_TOOL_TEMPLATE", "true").strip().lower() not in ("0", "false", "no", "off")


AGENT_COPY_DIR = "ajan_ciktilari"
MASTER_BACKEND = "backend.py"
AGENT_PAGE_COPY = "agent_index.html"


def _serves_page(backend) -> bool:
    """The page is only reachable when the backend serves GET / (the Master's skeleton always does)."""
    if backend is None:
        return False
    try:
        return '@app.get("/"' in backend.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _page_dir(root, backend):
    """GET / of the skeleton serves index.html from the backend's own folder."""
    return backend.parent if backend is not None else root


def _serve_master_page(workspace, contract: Dict[str, Any], project_title: str, requirement: str,
                       agent_page: Optional[str], backend=None) -> Tuple[str, Optional[str]]:
    """Writes the Master's working page as index.html next to the backend (GET / serves it first). Returns the
    page's path and where the agent's page is now: an agent index.html is kept as agent_index.html."""
    root = workspace.path
    folder = _page_dir(root, backend)
    index = folder / page_scaffold.INDEX_PAGE
    served = index.relative_to(root).as_posix()
    if index.exists():
        old = index.read_text(encoding="utf-8", errors="replace")
        copy = (folder / AGENT_PAGE_COPY).relative_to(root).as_posix()
        workspace.write_files([{"filename": copy, "content": old}], owner="master-page")
        if agent_page == served:
            agent_page = copy
    index.write_text(page_scaffold.page_skeleton(contract, project_title, requirement), encoding="utf-8")
    return served, agent_page


_BROWSER_KEYS = ("status", "reason", "page", "problems", "notes", "browser", "buttons", "inputs", "clicked",
                 "buttons_after", "seconds")


def _browser_summary(report: Dict[str, Any]) -> Dict[str, Any]:
    return {k: report[k] for k in _BROWSER_KEYS if k in report}


# Files a run folder holds that are not part of the app (the same rule as the UI's zip export)
_MANIFEST_SKIP_SUFFIXES = (".db", ".db-wal", ".db-shm", ".db-journal", ".pyc", ".sqlite", ".sqlite3")
_MANIFEST_SKIP_DIRS = {"__pycache__", ".pytest_cache"}


def delivered_manifest(run_id: str, root: Any) -> Optional[Dict[str, Any]]:
    """
    S5 (4 Dec): SHA-256 catalogue of the files as DELIVERED. The Integration agent builds its manifest during
    the run, but the Master changes the folder afterwards (repaired / hybrid / Master backend, the served
    index.html, the run note), so that manifest no longer matched the zip: the backend's hash differed and
    index.html was missing. This one is built from the folder after every Master step, with the same
    contract (ManifestReportContract) and the same hash as the Integration agent and the workspace writer
    (SHA-256 of the bytes on disk, i.e. the UTF-8 text the agent sent). Returns None when there is no folder.
    """
    if root is None:
        return None
    from pathlib import Path
    base = Path(root)
    if not base.is_dir():
        return None
    manifests, unreadable = [], []
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base)
        if (not path.is_file() or any(part in _MANIFEST_SKIP_DIRS for part in rel.parts)
                or path.name.lower().endswith(_MANIFEST_SKIP_SUFFIXES)):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            unreadable.append(rel.as_posix())
            continue
        if not data.strip():
            unreadable.append(rel.as_posix())
            continue
        manifests.append(ArtifactManifest(file_name=path.name, relative_path=rel.as_posix(), size_bytes=len(data),
                                          sha256_hash=hashlib.sha256(data).hexdigest()))
    report = ManifestReportContract(run_id=run_id or "unknown_run", manifests=manifests,
                                    missing_or_empty_files=unreadable,
                                    catalog_status="COMPLETED" if not unreadable else "REVIEW_REQUIRED")
    return report.model_dump()


def _smoke_score(result: Optional[Dict[str, Any]]) -> int:
    """How good a smoke result is: passed checks; an app that does not even start scores -1."""
    if not result or str(result.get("reason") or "").startswith("uygulama başlamadı"):
        return -1
    return sum(1 for c in result.get("checks") or [] if c.get("ok"))


def _smoke_failures(result: Dict[str, Any]) -> List[str]:
    """What to show the model: the start-up error first (it hides everything else), then failed calls."""
    failures = [f"{c['method']} {c['path']} -> HTTP {c['status_code']}: {c.get('error') or ''}".strip()
                for c in result.get("checks") or [] if not c.get("ok")]
    reason = str(result.get("reason") or "")
    if reason.startswith("uygulama başlamadı") or not failures:
        failures.insert(0, reason)
    return failures[:8]


def smoke_repair_enabled() -> bool:
    """One repair round after a failed smoke test (only when the smoke test itself is on)."""
    return os.environ.get("MASTER_SMOKE_REPAIR", "true").strip().lower() not in ("0", "false", "no", "off")


def _generation_mode(result: Any) -> str:
    artifacts = getattr(result, "output_artifacts", None) or {}
    return str(artifacts.get("generation_mode") or artifacts.get("synthesis_mode") or "").lower()


def _category_value(task: Dict[str, Any]) -> str:
    category = task.get("category")
    return str(getattr(category, "value", category) or "").upper()

# How much generated code the Testing task sees (enough for signatures, short enough for small models)
TEST_CONTEXT_MAX_FILES = 2
TEST_CONTEXT_MAX_CHARS = 1500


def code_excerpts_for_testing(generated_files: Dict[str, str]) -> Dict[str, str]:
    """First part of each generated Python module (test files excluded), so TestingAgent
    writes tests against the real code instead of generic ones."""
    excerpts: Dict[str, str] = {}
    for path in sorted(generated_files):
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        content = generated_files[path]
        if not name.endswith(".py") or name.startswith("test_") or not isinstance(content, str):
            continue
        excerpt = content[:TEST_CONTEXT_MAX_CHARS]
        if len(content) > TEST_CONTEXT_MAX_CHARS:
            excerpt += "\n# ... (truncated)"
        excerpts[path] = excerpt
        if len(excerpts) >= TEST_CONTEXT_MAX_FILES:
            break
    return excerpts


class MasterOrchestrator:
    """Master Agent Orchestrator managing distributed multi-agent software development lifecycle."""

    def __init__(self, evaluator: Optional[CapabilityEvaluator] = None,
                 db_path: Optional[str] = None, persist: bool = True,
                 workspace_root: Optional[str] = None, write_artifacts: Optional[bool] = None,
                 task_timeout: float = DEFAULT_TASK_TIMEOUT_SECONDS,
                 retry_policy: Optional[RetryPolicy] = None, sleep=None,
                 analyzer: Optional[RequirementsAnalyzer] = None, parallel: Optional[bool] = None,
                 max_parallel: Optional[int] = None):
        self.persist = persist
        self.db_path = db_manager.init_db(db_path, verbose=False) if persist else None
        # S4-07: the UI passes RequirementsAnalyzer(use_llm=True); the default is the fixed template
        self.analyzer = analyzer or RequirementsAnalyzer()
        self.evaluator = evaluator or CapabilityEvaluator()
        self.scheduler = TaskScheduler()
        self.duplicate_tracker = DuplicateTaskTracker()
        self.task_timeout = float(task_timeout)
        # S4-01: TRANSIENT failures (remote TIMEOUT / UNREACHABLE) are retried on the same agent
        self.retry_policy = retry_policy or RetryPolicy.from_env()
        self._sleep = sleep or time.sleep
        # S4-07: independent ready tasks go to their agents at the same time (MASTER_PARALLEL_DISPATCH=false: one by one)
        env_parallel = os.environ.get("MASTER_PARALLEL_DISPATCH", "true").strip().lower() not in ("0", "false", "no", "off")
        self.parallel = env_parallel if parallel is None else bool(parallel)
        try:
            env_max = int(os.environ.get("MASTER_MAX_PARALLEL", "4"))
        except ValueError:
            env_max = 4
        self.max_parallel = max(1, int(max_parallel if max_parallel is not None else env_max))
        self._agent_locks: Dict[int, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._workspace_lock = threading.Lock()
        self.execution_history: List[TaskResult] = []
        self.dispatched_envelopes: List[Dict[str, Any]] = []
        # S3-04: agent output files are written only under <workspace_root>/<run_id>/.
        # Default: on for persisted runs, off for in-memory runs unless a root is given.
        self.write_artifacts = (persist or workspace_root is not None) if write_artifacts is None else write_artifacts
        self.workspace_root = self._resolve_workspace_root(workspace_root)

    def _resolve_workspace_root(self, workspace_root: Optional[str]) -> str:
        if workspace_root:
            return os.path.abspath(workspace_root)
        if os.environ.get("WORKSPACE_ROOT"):
            return os.path.abspath(os.environ["WORKSPACE_ROOT"])
        if self.db_path:
            # Keep workspaces next to the state DB (repo root in production, temp dir in tests)
            return os.path.join(os.path.dirname(os.path.abspath(self.db_path)), "workspaces")
        return DEFAULT_WORKSPACE_ROOT

    def _db(self, fn, *args, **kwargs):
        """Runs a persistence call; SQLite I/O errors are logged, never crash the run.
        ValueError (e.g. wrongly COMPLETED record) is intentionally propagated."""
        if not self.persist:
            return None
        try:
            return fn(*args, db_path=self.db_path, **kwargs)
        except sqlite3.Error as exc:
            logger.warning("SQLite persistence failed in %s: %s", fn.__name__, exc)
            return None

    def _agent_ids(self) -> Dict[str, str]:
        return {a.name: a.agent_id for a in self.evaluator.registered_agents}

    def _reset_error_agents(self):
        """Resets agents in ERROR status back to IDLE before a new run begins."""
        for agent in self.evaluator.registered_agents:
            raw_status = getattr(agent.status, "value", str(agent.status))
            if raw_status == "ERROR":
                agent.status = AgentStatus.IDLE


    # ------------------------------------------------------------------ S4-07 parallel dispatch
    def _agent_lock(self, agent) -> threading.Lock:
        """One lock per agent: two parallel tasks never run on the same agent at the same time."""
        with self._locks_guard:
            return self._agent_locks.setdefault(id(agent), threading.Lock())

    def _execute_wave(self, prepared, workspace) -> List[Dict[str, Any]]:
        """Runs the attempts of every prepared task; results come back in the same order."""
        if not prepared:
            return []
        jobs = [(task["task_id"], dispatch_task, ranked) for task, _cat, ranked, dispatch_task in prepared]
        if not self.parallel or len(jobs) < 2:
            return [self._run_attempts(*job, workspace=workspace) for job in jobs]
        logger.info("Dispatching %d independent tasks in parallel: %s", len(jobs), [j[0] for j in jobs])
        with ThreadPoolExecutor(max_workers=min(len(jobs), self.max_parallel)) as pool:
            futures = [pool.submit(self._run_attempts, *job, workspace=workspace) for job in jobs]
            return [f.result() for f in futures]

    def _run_attempts(self, task_id: str, dispatch_task: Dict[str, Any], ranked_candidates, workspace) -> Dict[str, Any]:
        """Failover over the ranked candidates, with bounded retry on TRANSIENT failures (S4-01)."""
        attempted_agents: List[str] = []
        attempt_log: List[Dict[str, Any]] = []
        last_result, last_agent, last_error = None, None, None
        written_files: List[Dict[str, Any]] = []
        succeeded = False

        for candidate in ranked_candidates:
            agent = candidate["agent"]
            with self._agent_lock(agent):
                # A parallel task may have left this agent ERROR / OFFLINE while we waited for it
                if getattr(agent.status, "value", str(agent.status)) in ("ERROR", "OFFLINE"):
                    continue
                retry_no = 0
                while True:
                    attempted_agents.append(agent.name)
                    last_agent = agent

                    attempt_started, attempt_t0 = _now_iso(), time.perf_counter()
                    result = agent.execute_task(dispatch_task)
                    attempt_finished, attempt_ms = _now_iso(), _ms(time.perf_counter() - attempt_t0)
                    norm_status = normalize_worker_status(getattr(result, "status", "FAILED"))
                    if hasattr(result, "status") and norm_status == "SUCCESS":
                        result.status = "SUCCESS"
                    self.execution_history.append(result)
                    last_result = result
                    is_successful = norm_status == "SUCCESS"
                    error_message = getattr(result, "error_message", None)

                    raw_files = ((getattr(result, "output_artifacts", None) or {}).get("files")) or []
                    if is_successful and not raw_files and _category_value(dispatch_task) in CODE_CATEGORIES:
                        # A code task that "succeeded" without a single file delivered nothing: fail it so the
                        # next candidate is tried and the run is not reported as COMPLETED (24 Nov: a 401 made
                        # every task fail over to Integration, which answered SUCCESS with no files)
                        is_successful = False
                        error_message = (f"[{WorkerErrorCode.CONTRACT_VIOLATION.value}] {agent.name} başarılı döndü "
                                         f"ama dosya üretmedi")
                    forced_kind = None
                    category = _category_value(dispatch_task)
                    if (is_successful and category in CODE_CATEGORIES and getattr(agent, "endpoint_url", None)
                            and _generation_mode(result) in FALLBACK_MODES):
                        # S5 (27 Nov): a remote worker whose model failed answered with its canned template
                        # (backend /api/v1/items) and the run looked COMPLETED. The model may succeed on a second
                        # call, so this is retried on the same agent like a transient failure, then failed over.
                        is_successful = False
                        reason = (getattr(result, "output_artifacts", None) or {}).get("fallback_reason")
                        error_message = (f"[{WorkerErrorCode.EXECUTION_ERROR.value}] {agent.name} modeli çıktı "
                                         f"üretemedi, yedek şablon döndü" + (f" ({reason})" if reason else ""))
                        forced_kind = TRANSIENT
                    if (is_successful and category == "FRONTEND" and raw_files and getattr(agent, "endpoint_url", None)
                            and not any(str(f.get("filename") or f.get("path") or "").lower().endswith(PAGE_SUFFIXES)
                                        for f in raw_files if isinstance(f, dict))):
                        # 26 Nov: FRONTEND failed over to the remote backend worker, which wrote a .py file instead of a page
                        is_successful = False
                        error_message = (f"[{WorkerErrorCode.CONTRACT_VIOLATION.value}] {agent.name} arayüz görevinde "
                                         f"HTML sayfası üretmedi")
                    if is_successful:
                        db_output_err = check_remote_database_output(category, agent, raw_files)
                        if db_output_err is not None:
                            is_successful = False
                            error_message = db_output_err
                    if is_successful:
                        be_output_err = check_remote_backend_output(category, agent, raw_files)
                        if be_output_err is not None:
                            is_successful = False
                            error_message = be_output_err
                    if is_successful:
                        qa_output_err = check_testing_output(category, agent, raw_files,
                                                             dispatch_task.get("context_artifacts") or {})
                        if qa_output_err is not None:
                            is_successful = False
                            error_message = qa_output_err
                        else:
                            fixed = repair_test_imports(category, raw_files,
                                                        dispatch_task.get("context_artifacts") or {})
                            if fixed:
                                logger.info("Task %s: Master fixed test imports (%s)", task_id, "; ".join(fixed))
                    if is_successful and category == "BACKEND":
                        # 4 Dec: the agent got the short plumbing; the full one comes from the contract
                        sent_contract = (dispatch_task.get("context_artifacts") or {}).get("shared_contract")
                        restored = restore_backend_plumbing(
                            dispatch_task, raw_files,
                            skeleton=scaffold.backend_skeleton(sent_contract) if sent_contract else None)
                        if restored:
                            logger.info("Task %s: Master plumbing written back into %s", task_id, restored)
                    if is_successful and workspace is not None:
                        try:
                            with self._workspace_lock:  # conflict detection keeps a per-run index
                                written_files = workspace.write_files(raw_files, owner=task_id)
                        except UnsafePathError as exc:
                            # The agent answered, but its output cannot be delivered safely
                            is_successful = False
                            error_message = f"Güvensiz çıktı yolu reddedildi: {exc}"
                            written_files = []
                        except OSError as exc:
                            is_successful = False
                            error_message = f"Çıktı dosyaları çalışma alanına yazılamadı: {exc}"
                            written_files = []
                    elif is_successful and raw_files:
                        # Validate relative paths even in in-memory mode (persist=False)
                        try:
                            in_mem_files = []
                            for entry in raw_files:
                                rel_raw = entry.get("filename") or entry.get("path")
                                clean_rel = normalize_relative_path(rel_raw).as_posix()
                                in_mem_files.append({
                                    "relative_path": clean_rel,
                                    "content": str(entry.get("content", "")),
                                })
                            written_files = in_mem_files
                        except UnsafePathError as exc:
                            is_successful = False
                            error_message = f"Güvensiz çıktı yolu reddedildi: {exc}"
                            written_files = []

                    if error_message:
                        error_message = redact_secrets(error_message)
                    last_error = error_message
                    error_code = None if is_successful else failure_code(result, error_message)
                    if is_successful:
                        error_kind = None
                    else:
                        raw_kind = forced_kind or getattr(result, "error_kind", None)
                        if raw_kind in (ErrorKind.TRANSIENT.value, ErrorKind.PERMANENT.value):
                            error_kind = raw_kind
                        else:
                            error_kind = classify_task_result(result, error_message).kind.value
                    attempt_log.append({
                        "agent_id": agent.agent_id,
                        "agent_name": agent.name,
                        "model_used": getattr(agent, "model_name", None),
                        "is_successful": is_successful,
                        "error_message": error_message,
                        "execution_time_seconds": getattr(result, "execution_time_seconds", 0.0),
                        "error_kind": error_kind,
                        "error_code": error_code,
                        "retry_no": retry_no,
                        # S5-01: real start / end of the attempt as the Master saw it (includes the network)
                        "started_at": attempt_started,
                        "finished_at": attempt_finished,
                        "duration_ms": attempt_ms,
                    })

                    if is_successful or error_kind != TRANSIENT or retry_no >= self.retry_policy.max_retries:
                        break
                    # TRANSIENT: same agent once more after a short pause (bounded by max_retries)
                    retry_no += 1
                    logger.info("Retrying %s on %s after %s (retry %d/%d)", task_id, agent.name,
                                error_code, retry_no, self.retry_policy.max_retries)
                    agent.status = AgentStatus.IDLE
                    self._sleep(self.retry_policy.delay_for(retry_no))

                if is_successful:
                    succeeded = True
                    break
                # A worker that only timed out stays usable for later tasks of this run;
                # unreachable or permanently failing agents keep their ERROR status until the next run.
                if error_code == WorkerErrorCode.TIMEOUT.value:
                    agent.status = AgentStatus.IDLE

        return {"attempted_agents": attempted_agents, "attempt_log": attempt_log, "succeeded": succeeded,
                "last_result": last_result, "last_agent": last_agent, "last_error": last_error,
                "written_files": written_files}

    def process_requirement(self, requirement_text: str, project_title: str) -> Dict[str, Any]:
        """
        Full orchestration pipeline:
        1. Reset ERROR agents to IDLE and initialize isolated run_id
        2. Decompose requirement into task DAG
        3. Validate the DAG before execution: structural errors raise DagValidationError;
           cyclic / undefined-dependency tasks and everything downstream are BLOCKED up front
        4. Validate task schemas and build versioned TaskPayloadContract_v1 envelopes
           with run_id, task_id, timeout_seconds, and chained upstream context_artifacts (S3-01)
        5. Evaluate agent capabilities and match tasks with failover support (local or RemoteAgentProxy)
        6. Schedule and execute tasks in topological order; write agent files only
           into workspaces/{run_id}/ (unsafe paths fail the attempt)
        7. Apply deadlock protection for unsatisfied dependencies
        8. Determine dynamic system_status and return comprehensive execution report

        If execution is interrupted after create_run (exception, KeyboardInterrupt,
        or Streamlit StopException), the finally guard closes the RUNNING row as
        ABORTED so no orphaned RUNNING record stays in SQLite.
        """
        run_state: Dict[str, Any] = {"run_id": None, "finished": False}
        try:
            return self._execute_requirement(requirement_text, project_title, run_state)
        finally:
            if run_state["run_id"] and not run_state["finished"]:
                abort_counts = {
                    "COMPLETED": len(self.scheduler.completed_tasks),
                    "FAILED": len(self.scheduler.failed_tasks),
                    "UNASSIGNED": len(self.scheduler.unassigned_tasks),
                    "BLOCKED": len(self.scheduler.blocked_tasks),
                }
                self._db(db_manager.upsert_agents, self.evaluator.registered_agents)
                self._db(db_manager.mark_run_aborted, run_state["run_id"], status_counts=abort_counts)

    def _execute_requirement(self, requirement_text: str, project_title: str,
                             run_state: Dict[str, Any]) -> Dict[str, Any]:
        requirement_text = validate_requirement_text(requirement_text)
        self._reset_error_agents()
        run_id = self.scheduler.reset()
        self.duplicate_tracker.clear()
        self.dispatched_envelopes = []
        self._attempt_logs_by_task: Dict[str, List[Dict[str, Any]]] = {}
        self._run_requirement = requirement_text  # the smoke repair of a specification's backend needs it again

        # S5-01 telemetry: planning, task execution and the checks after it are timed separately
        run_t0 = time.perf_counter()
        decomposition = self.analyzer.decompose(requirement_text, project_title)
        planning_ms = _ms(time.perf_counter() - run_t0)
        execution_t0 = time.perf_counter()
        tasks = decomposition["tasks"]
        # Rejects the whole run (before anything is persisted or executed) if the graph is malformed
        dag_report = self.scheduler.validate_graph(tasks)
        # Validate task contract schemas (S2-04 / S3-01)
        is_schema_valid, schema_err, _ = validate_master_tasks(tasks)
        if not is_schema_valid:
            logger.warning("Task decomposition schema warning in run %s: %s", run_id, schema_err)

        task_map = {t["task_id"]: t for t in tasks}
        assignments = []
        assignment_by_id = {}
        agent_ids = self._agent_ids()
        workspace = RunWorkspace(run_id, root=self.workspace_root) if self.write_artifacts else None
        project_context = {"project_title": project_title, "requirement": requirement_for_agents(requirement_text)}
        # S4-07: every agent gets the same entity / field / endpoint names from the Master model
        if decomposition.get("shared_contract"):
            # 11 Dec: without the document excerpts (they go into the task descriptions, see spec_block)
            project_context["shared_contract"] = contract_completion.strip_spec_details(decomposition["shared_contract"])
        full_contract = decomposition.get("shared_contract")

        # Track upstream task outputs & generated file contents across the DAG (S3-01 / S3-05 / S4-04)
        completed_task_artifacts: Dict[str, Dict[str, Any]] = {}
        generated_files_by_path: Dict[str, str] = {}
        artifact_sources_by_path: Dict[str, List[str]] = {}
        schema_detector = SchemaConflictDetector()
        run_conflicts: List[Dict[str, Any]] = []
        integration_review: Optional[Dict[str, Any]] = None  # the Integration agent's report (before the repair)

        self._db(db_manager.upsert_agents, self.evaluator.registered_agents)
        self._db(db_manager.create_run, run_id, project_title,
                 requirement_id=decomposition["requirement_id"], total_tasks=len(tasks),
                 workspace_path=str(workspace.path) if workspace else None)
        run_state["run_id"] = run_id

        # Pre-execution DAG rejection: these tasks are never handed to an agent
        for task in tasks:
            task_id = task["task_id"]
            if task_id in dag_report["rejected"]:
                reasons = dag_report["rejected"][task_id]
            elif task_id in dag_report["blocked_downstream"]:
                reasons = [f"bağımlı olduğu görev '{dep}', durum BLOCKED"
                           for dep in dag_report["blocked_downstream"][task_id]]
            else:
                continue
            self.scheduler.mark_blocked(task_id)
            record = self._blocked_record(task, "Çalıştırma öncesi DAG doğrulaması: " + "; ".join(reasons), run_id=run_id)
            assignments.append(record)
            assignment_by_id[task_id] = record
            self._db(db_manager.save_task_result, run_id, task, record, agent_ids=agent_ids)

        while not self.scheduler.is_all_finished(tasks):
            executable_tasks = self.scheduler.get_executable_tasks(tasks)
            if not executable_tasks:
                # No more executable tasks ready, break to deadlock resolution
                break

            # S4-07: 1) prepare every ready task in order (ranking, context, envelope),
            # 2) run the agents - in parallel when several tasks are ready and none depends on another,
            # 3) record the results in order on this thread (scheduler, shared dicts and SQLite stay single-threaded).
            prepared = []
            for task in executable_tasks:
                task_id = task["task_id"]
                category = TaskCategory(task["category"])
                specialty = task.get("required_specialty")

                # Duplicate dispatch check within the same run (S3-01 Item 3)
                dup_state, _ = self.duplicate_tracker.begin(run_id, task_id)
                if dup_state != "NEW":
                    logger.warning("Skipping duplicate dispatch for (%s, %s): state=%s", run_id, task_id, dup_state)
                    continue

                # Evaluate and rank candidates with availability filtering
                ranked_candidates = self.evaluator.evaluate_and_rank(
                    category, required_specialty=specialty, available_only=True
                )

                if not ranked_candidates:
                    self.duplicate_tracker.release(run_id, task_id)
                    self.scheduler.mark_unassigned(task_id)
                    record = self._validate_record(run_id, {
                        "contract_version": CONTRACT_VERSION,
                        "run_id": run_id,
                        "task_id": task_id,
                        "title": task["title"],
                        "assigned_agent": None,
                        "model_used": None,
                        "fit_score": 0.0,
                        "execution_time_seconds": 0.0,
                        "status": "UNASSIGNED",
                        "agent_result_status": None,
                        "reason": f"No available agent found for category '{category.value}'",
                        "attempted_agents": [],
                        "output_files": []
                    })
                    assignments.append(record)
                    assignment_by_id[task_id] = record
                    self._db(db_manager.save_task_result, run_id, task, record, agent_ids=agent_ids)
                    continue

                # Build concise upstream context from completed dependency tasks (excluding bulky raw code strings)
                deps = task.get("dependencies", [])
                upstream_ctx = {}
                for dep_id in deps:
                    if dep_id in completed_task_artifacts:
                        raw_art = completed_task_artifacts[dep_id] or {}
                        compact_art = {
                            k: v for k, v in raw_art.items()
                            if k not in ("files", "generated_code", "generated_sql", "generated_html")
                        }
                        if "files" in raw_art and isinstance(raw_art["files"], list):
                            compact_art["files_generated"] = [
                                f.get("filename") or f.get("path")
                                for f in raw_art["files"]
                                if isinstance(f, dict)
                            ]
                        upstream_ctx[dep_id] = compact_art

                merged_context = {
                    **project_context,
                    **(task.get("context_artifacts") or {}),
                }
                if category != TaskCategory.DATABASE:
                    if upstream_ctx:
                        merged_context["upstream_artifacts"] = upstream_ctx
                    if generated_files_by_path:
                        merged_context["generated_files"] = sorted(generated_files_by_path.keys())
                # Testing needs to see the code it tests: send a short excerpt of the generated
                # Python modules (not the full files, so small models stay within their timeout)
                if category == TaskCategory.TESTING:
                    excerpts = code_excerpts_for_testing(generated_files_by_path)
                    if excerpts:
                        merged_context["code_under_test"] = excerpts
                # Backend executes the workspace's .sql schema file at startup; when DATABASE already ran
                # (e.g. template/sequential mode), include the schema file path and a short excerpt.
                if category == TaskCategory.BACKEND:
                    sql_files = sorted(p for p in generated_files_by_path if p.endswith(".sql"))
                    if sql_files:
                        schema_rel = sql_files[0]
                        merged_context["database_schema_file"] = schema_rel
                        schema_text = generated_files_by_path.get(schema_rel, "")
                        if schema_text:
                            merged_context["database_schema_sql"] = schema_text[:2000]

                # Build versioned S3-01 task envelope (includes run_id, task_id, timeout_seconds)
                envelope = build_task_envelope(
                    task,
                    run_id=run_id,
                    context_artifacts=merged_context,
                    timeout_seconds=float(task.get("timeout_seconds", self.task_timeout)),
                )
                dispatch_task = envelope.model_dump()
                if category == TaskCategory.BACKEND and project_context.get("shared_contract"):
                    # S5 (30 Nov): the Master writes the plumbing, the model writes the endpoint logic
                    dispatch_task["description"] = (
                        f"{dispatch_task.get('description', '')}\n\n{SKELETON_HEADER}\n"
                        f"```python\n{scaffold.model_skeleton(full_contract)}\n```")
                rules = (project_context.get("shared_contract") or {}).get("rules") or []
                if rules and category == TaskCategory.BACKEND:
                    # 9 Dec: the requirement's business rules, which the agents' 1500 characters may not reach
                    dispatch_task["description"] = (
                        f"{dispatch_task.get('description', '')}\n\n{RULES_HEADER[category]}\n"
                        + "\n".join(f"- {r}" for r in rules))
                if category == TaskCategory.FRONTEND and project_context.get("shared_contract"):
                    brief = page_scaffold.ui_brief(project_context["shared_contract"])
                    if brief:
                        dispatch_task["description"] = f"{dispatch_task.get('description', '')}\n\n{brief}"
                document = spec_block(category, full_contract, requirement_text)
                if document:
                    dispatch_task["description"] = f"{dispatch_task.get('description', '')}\n\n{document}"
                # Preserve any extra custom keys from task dict
                for k, v in task.items():
                    if k not in dispatch_task:
                        dispatch_task[k] = v

                # For Integration tasks, pass collected files & sources so IntegrationAgent inspects real outputs
                if category == TaskCategory.INTEGRATION and generated_files_by_path:
                    dispatch_task.setdefault("output_artifacts", dict(generated_files_by_path))
                    dispatch_task.setdefault(
                        "artifact_sources",
                        {p: list(srcs) for p, srcs in artifact_sources_by_path.items()},
                    )
                    if run_conflicts:
                        dispatch_task.setdefault("conflicts_log", list(run_conflicts))

                self.dispatched_envelopes.append(dict(dispatch_task))
                prepared.append((task, category, ranked_candidates, dispatch_task))

            outcomes = self._execute_wave(prepared, workspace)
            for (task, category, _ranked, dispatch_task), outcome in zip(prepared, outcomes):
                task_id = task["task_id"]
                attempted_agents = outcome["attempted_agents"]
                attempt_log = outcome["attempt_log"]
                self._attempt_logs_by_task[task_id] = list(attempt_log)
                task_succeeded = outcome["succeeded"]
                last_result = outcome["last_result"]
                last_agent = outcome["last_agent"]
                last_error = outcome["last_error"]
                written_files = outcome["written_files"]

                task_conflicts: List[Dict[str, Any]] = []
                if task_succeeded:
                    self.scheduler.mark_completed(task_id)
                    artifacts_dict = getattr(last_result, "output_artifacts", None) or {}
                    completed_task_artifacts[task_id] = artifacts_dict

                    # Record generated files (using resolved paths if workspace renamed/deduplicated them)
                    raw_files = artifacts_dict.get("files") or []
                    content_by_req = {}
                    for entry in raw_files:
                        if isinstance(entry, dict) and isinstance(entry.get("content"), str):
                            rel_raw = entry.get("filename") or entry.get("path")
                            try:
                                content_by_req[normalize_relative_path(rel_raw).as_posix()] = entry["content"]
                            except UnsafePathError:
                                pass

                    if written_files:
                        for wf in written_files:
                            resolved_rel = wf["relative_path"]
                            req_rel = wf.get("requested_path") or resolved_rel
                            content = wf.get("content") if "content" in wf else content_by_req.get(req_rel, "")
                            conflict = wf.get("conflict")
                            if conflict:
                                task_conflicts.append(conflict)
                            if not (conflict and conflict.get("resolution") == "DEDUPLICATED"):
                                generated_files_by_path[resolved_rel] = content
                                # append, not overwrite: in-memory mode (no workspace) does not rename,
                                # so two producers of one path must stay visible to the IntegrationAgent
                                producers = artifact_sources_by_path.setdefault(resolved_rel, [])
                                if last_agent.name not in producers:
                                    producers.append(last_agent.name)
                            if resolved_rel.endswith(".sql") and content:
                                task_conflicts.extend(schema_detector.check(task_id, resolved_rel, content))
                    else:
                        for clean_rel, content in content_by_req.items():
                            generated_files_by_path[clean_rel] = content
                            artifact_sources_by_path.setdefault(clean_rel, []).append(last_agent.name)
                            if clean_rel.endswith(".sql") and content:
                                task_conflicts.extend(schema_detector.check(task_id, clean_rel, content))

                    run_conflicts.extend(task_conflicts)

                    # Update SQLite review_status on output_files after IntegrationAgent inspects them
                    if category == TaskCategory.INTEGRATION and isinstance(artifacts_dict, dict):
                        if artifacts_dict.get("status") in ("APPROVED", "REVIEW_REQUIRED", "REJECTED"):
                            integration_review = artifacts_dict  # a review report, not another agent's output
                        review_map: Dict[str, str] = {}
                        for p in artifacts_dict.get("inspected_files") or []:
                            review_map[p] = "APPROVED"
                        for finding in artifacts_dict.get("findings") or []:
                            if not isinstance(finding, dict):
                                continue
                            fp = finding.get("file_path")
                            sev = finding.get("severity")
                            if fp in review_map:
                                if sev == "CRITICAL":
                                    review_map[fp] = "REJECTED"
                                elif sev == "WARNING" and review_map[fp] != "REJECTED":
                                    review_map[fp] = "REVIEW_REQUIRED"
                        if review_map:
                            self._db(db_manager.update_output_file_reviews, run_id, review_map)

                    record = self._validate_record(run_id, {
                        "contract_version": CONTRACT_VERSION,
                        "run_id": run_id,
                        "task_id": task_id,
                        "title": task["title"],
                        "assigned_agent": last_agent.name,
                        "model_used": last_agent.model_name,
                        "fit_score": last_agent.capabilities.calculate_fit_score(category),
                        "execution_time_seconds": last_result.execution_time_seconds,
                        "status": "COMPLETED",
                        "agent_result_status": "SUCCESS",
                        "reason": f"Successfully executed by '{last_agent.name}'",
                        "attempted_agents": attempted_agents,
                        "output_files": [f["relative_path"] for f in written_files] if workspace is not None else []
                    })
                    self.duplicate_tracker.complete(run_id, task_id, record)
                    assignments.append(record)
                    assignment_by_id[task_id] = record
                else:
                    self.duplicate_tracker.release(run_id, task_id)
                    self.scheduler.mark_failed(task_id)
                    err_msg = last_error or "Execution failed"
                    record = self._validate_record(run_id, {
                        "contract_version": CONTRACT_VERSION,
                        "run_id": run_id,
                        "task_id": task_id,
                        "title": task["title"],
                        "assigned_agent": last_agent.name if last_agent else None,
                        "model_used": last_agent.model_name if last_agent else None,
                        "fit_score": last_agent.capabilities.calculate_fit_score(category) if last_agent else 0.0,
                        "execution_time_seconds": last_result.execution_time_seconds if last_result else 0.0,
                        "status": "FAILED",
                        "agent_result_status": "FAILED",
                        "reason": f"All eligible candidate agents failed: {err_msg}",
                        "attempted_agents": attempted_agents,
                        "output_files": []
                    })
                    assignments.append(record)
                    assignment_by_id[task_id] = record

                self._db(db_manager.save_task_result, run_id, task, record,
                         attempts=attempt_log, agent_ids=agent_ids,
                         file_records=written_files if workspace is not None else None,
                         conflicts=task_conflicts)

        # Deadlock protection for remaining unfinished tasks
        processed = self.scheduler.get_processed_tasks()
        remaining_tasks = [t for t in tasks if t["task_id"] not in processed]
        cycle_of = {tid: cycle for cycle in self.scheduler.find_cycles(tasks) for tid in cycle}

        for task in remaining_tasks:
            task_id = task["task_id"]
            deps = task.get("dependencies", [])
            block_reasons = []
            if task_id in cycle_of:
                block_reasons.append(f"döngüsel bağımlılık tespit edildi: {' <-> '.join(cycle_of[task_id])}")

            for dep in deps:
                if dep not in task_map:
                    block_reasons.append(f"bağımlı olduğu görev '{dep}' tanımlı değil")
                elif dep in self.scheduler.failed_tasks:
                    block_reasons.append(f"bağımlı olduğu görev '{dep}', durum FAILED")
                elif dep in self.scheduler.unassigned_tasks:
                    block_reasons.append(f"bağımlı olduğu görev '{dep}', durum UNASSIGNED")
                elif dep in self.scheduler.blocked_tasks:
                    block_reasons.append(f"bağımlı olduğu görev '{dep}', durum BLOCKED")
                elif dep not in self.scheduler.completed_tasks:
                    dep_status = assignment_by_id.get(dep, {}).get("status", "UNSATISFIED")
                    block_reasons.append(f"bağımlı olduğu görev '{dep}', durum {dep_status}")

            if not block_reasons:
                block_reasons.append("Çözülemeyen veya döngüsel bağımlılık")

            reason_str = "; ".join(block_reasons)
            self.scheduler.mark_blocked(task_id)
            record = self._blocked_record(task, reason_str, run_id=run_id)
            assignments.append(record)
            assignment_by_id[task_id] = record
            self._db(db_manager.save_task_result, run_id, task, record, agent_ids=agent_ids)

        # Calculate system status
        completed_count = len(self.scheduler.completed_tasks)
        failed_count = len(self.scheduler.failed_tasks)
        unassigned_count = len(self.scheduler.unassigned_tasks)
        blocked_count = len(self.scheduler.blocked_tasks)
        total_tasks = len(tasks)

        if completed_count == total_tasks:
            system_status = "COMPLETED"
        elif completed_count == 0:
            system_status = "FAILED"
        else:
            system_status = "PARTIALLY_COMPLETED"

        status_counts = {
            "COMPLETED": completed_count,
            "FAILED": failed_count,
            "UNASSIGNED": unassigned_count,
            "BLOCKED": blocked_count
        }
        self._db(db_manager.upsert_agents, self.evaluator.registered_agents)
        self._db(db_manager.finish_run, run_id, system_status, status_counts)
        run_state["finished"] = True

        # S5-06: run the generated tests and keep their pass rate as the testing model's benchmark metric
        testing_model = next((r.get("model_used") for r in assignments
                              if r.get("status") == "COMPLETED"
                              and str(task_map.get(r["task_id"], {}).get("category", "")).upper().endswith("TESTING")),
                             None)
        execution_ms = _ms(time.perf_counter() - execution_t0)
        checks_t0 = time.perf_counter()
        contract = decomposition.get("shared_contract")
        backend_delivery = self._ensure_backend(workspace, contract)
        page_result = self._ensure_page(workspace, contract, project_title, requirement_text)
        smoke_result = self._smoke_and_repair(workspace, contract, run_id, task_map, assignments,
                                              backend_delivery)
        page_result = self._final_page_check(workspace, contract, project_title, requirement_text, page_result)
        if smoke_result is not None and page_result is not None:
            smoke_result = dict(smoke_result, page=page_result)
        artifact_manifest = delivered_manifest(run_id, workspace.path if workspace else None)
        if artifact_manifest:
            # the agents' rows in output_files carry the hash of what they wrote; the Master may have changed it
            self._db(db_manager.refresh_output_file_hashes, run_id,
                     {m["relative_path"]: (m["size_bytes"], m["sha256_hash"]) for m in artifact_manifest["manifests"]})
        final_review = self._final_review(workspace, contract, run_id, integration_review)
        smoke_ms = _ms(time.perf_counter() - checks_t0)
        tests_t0 = time.perf_counter()
        generated_tests_result = self._generated_tests(workspace)
        generated_tests_ms = _ms(time.perf_counter() - tests_t0)
        telemetry = build_run_telemetry(run_id, planning_ms, execution_ms, smoke_ms, generated_tests_ms,
                                        _ms(time.perf_counter() - run_t0), self._attempt_logs_by_task)
        self._db(db_manager.save_run_telemetry, run_id, telemetry)
        if generated_tests_result is not None:
            generated_tests_result["model_used"] = testing_model
            self._db(db_manager.save_generated_test_result, run_id, generated_tests_result, testing_model)

        return {
            "contract_version": CONTRACT_VERSION,
            "run_id": run_id,
            "project_title": project_title,
            "requirement_id": decomposition["requirement_id"],
            "total_tasks_processed": len(assignments),
            "task_assignments": assignments,
            "system_status": system_status,
            "status_counts": {
                "COMPLETED": completed_count,
                "FAILED": failed_count,
                "UNASSIGNED": unassigned_count,
                "BLOCKED": blocked_count
            },
            "workspace_path": str(workspace.path) if workspace else None,
            "conflicts": run_conflicts,
            # S5: does the delivered app actually answer? (opt-in, it runs model-written code)
            "smoke_test": smoke_result,
            # S5 (4 Dec): whose backend the app runs on (agent / agent_repaired / hybrid / master)
            "delivery": (smoke_result or {}).get("delivery") or backend_delivery,
            # S5 (3 Dec): is the page usable, and which page GET / serves (the agent's or the Master's)
            "page_check": page_result,
            # S5 (4 Dec): size + SHA-256 of every delivered file, built after the Master's last change
            "artifact_manifest": artifact_manifest,
            # S5 (5 Dec): Elif's rule-based review of the delivered package (the Integration task ran before the repair)
            "final_review": final_review,
            # S5-01: where the time went (planning vs execution vs checks) and each task's start / end
            "telemetry": telemetry,
            # S5-06: how many of the generated tests pass against the generated backend (same opt-in)
            "generated_tests": generated_tests_result,
            # S4-07: what the engine actually ran (the UI shows this instead of a second decomposition)
            "decomposition": {
                "mode": decomposition.get("decomposition_mode", "template"),
                "label": decomposition.get("decomposition_label", ""),
                "fallback_reason": decomposition.get("fallback_reason"),
                "shared_contract": decomposition.get("shared_contract"),
                "tasks": tasks,
            },
            "dag_validation": {
                "is_valid": dag_report["is_valid"],
                "cycles": dag_report["cycles"],
                "missing_dependencies": dag_report["missing_dependencies"],
                "rejected_tasks": sorted(dag_report["rejected"]),
                "blocked_downstream": sorted(dag_report["blocked_downstream"]),
            }
        }

    @staticmethod
    def _smoke_test(workspace, contract) -> Optional[Dict[str, Any]]:
        if workspace is None or not smoke_test.is_enabled():
            return None
        try:
            result = smoke_test.run_smoke_test(workspace.path, contract)
        except Exception as exc:  # a broken smoke test must never break the run report
            result = {"status": "FAILED", "reason": f"duman testi çalıştırılamadı: {exc}", "checks": []}
        logger.info("Smoke test: %s (%s)", result["status"], result.get("reason"))
        return result

    @staticmethod
    def _ensure_backend(workspace, contract) -> Optional[Dict[str, Any]]:
        """
        4 Dec: when no agent delivered a backend (the task failed on every agent), the Master writes its own
        complete implementation of the contract, so the run still delivers an app. Never breaks the run report.
        """
        if workspace is None or not contract:
            return None
        try:
            if smoke_test.find_backend(workspace.path) is not None:
                return None
            workspace.write_files([{"filename": MASTER_BACKEND, "content": scaffold.complete_backend(contract)}],
                                  owner="master-backend")
            logger.info("No backend from the agents; the Master's backend was written as %s", MASTER_BACKEND)
            return {"source": "master", "file": MASTER_BACKEND,
                    "reason": "backend görevi çalışan bir uygulama dosyası üretmedi"}
        except Exception as exc:
            logger.warning("Master backend could not be written: %s", exc)
            return None

    def _smoke_and_repair(self, workspace, contract, run_id: str, task_map: Dict[str, Any],
                          assignments: List[Dict[str, Any]],
                          delivery: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """
        S5: when the generated app fails the smoke test, the failures and the current file go back to the
        agent that wrote the backend (MASTER_SMOKE_REPAIR, default on) for up to MASTER_SMOKE_REPAIR_ROUNDS
        rounds (default 1). 30 Nov: a repair can make things worse (it added a missing import and the app
        stopped starting), so after every round the BEST version so far is kept on disk and the next round
        starts from it; the report lists every round.
        4 Dec: if the backend still fails, the Master's safety net (MASTER_SAFETY_NET, default on) replaces the
        failing endpoints with its own implementation, or the whole file; the report says which ("delivery").
        """
        result = self._repair_backend(workspace, contract, run_id, task_map, assignments)
        if result is None:
            return None
        if delivery is None:
            delivery = {"source": "agent", "file": result.get("backend_file")}
            if (result.get("repair") or {}).get("outcome") == "fixed":
                delivery["source"] = "agent_repaired"
        if result.get("status") == "FAILED" and contract and safety_net_enabled():
            result, net = self._safety_net(workspace, contract, result)
            if net:
                delivery = net
        result = dict(result)
        result["delivery"] = delivery
        return result

    def _safety_net(self, workspace, contract, result: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """
        4 Dec: replace the failing endpoints of the model's file with the Master's implementation (a few rounds:
        a swapped borrow must agree with the model's return), then the whole file if that is not enough. The
        best version stays on disk; the model's own file is kept under ajan_ciktilari/ as text.
        """
        try:
            backend_path = smoke_test.find_backend(workspace.path)
            if backend_path is None:
                return result, None
            relative = backend_path.relative_to(workspace.path).as_posix()
            owner = workspace.owner_of(relative)  # overwrite in place (another owner would get a renamed copy)
            original = backend_path.read_text(encoding="utf-8", errors="replace")
            best, best_score, best_code = result, _smoke_score(result), original
            net: Dict[str, Any] = {"file": relative, "before": result.get("reason"), "replaced": []}
            routes = smoke_test.failing_routes(result)
            code = original
            for _round in range(3):
                if not routes:
                    break
                hybrid = scaffold.swap_endpoints(code, contract, routes)
                if hybrid is None:
                    break
                hybrid = scaffold.ensure_main_block(hybrid)
                workspace.write_files([{"filename": relative, "content": hybrid}], owner=owner)
                trial = self._smoke_test(workspace, contract) or {"status": "FAILED", "checks": []}
                score = _smoke_score(trial)
                if score > best_score or (trial.get("status") == "PASSED"):
                    best, best_score, best_code = trial, score, hybrid
                    net.update(source="hybrid", replaced=sorted(" ".join(r) for r in routes))
                if trial.get("status") == "PASSED":
                    break
                more = smoke_test.failing_routes(trial) - routes
                if not more:
                    break
                code, routes = hybrid, routes | more
            if best.get("status") != "PASSED":
                full = scaffold.complete_backend(contract)
                workspace.write_files([{"filename": relative, "content": full}], owner=owner)
                trial = self._smoke_test(workspace, contract) or {"status": "FAILED", "checks": []}
                if trial.get("status") == "PASSED" or _smoke_score(trial) > best_score:
                    best, best_score, best_code = trial, _smoke_score(trial), full
                    net.update(source="master", replaced=["tüm uç noktalar"])
            workspace.write_files([{"filename": relative, "content": best_code}], owner=owner)
            if best_code == original:
                return result, None
            copy = f"{AGENT_COPY_DIR}/{backend_path.name}.txt"
            workspace.write_files([{"filename": copy, "content": original}], owner="master-safety-net")
            net.update(agent_copy=copy, after=best.get("reason"))
            logger.info("Safety net: %s (%s)", net.get("source"), ", ".join(net.get("replaced") or []))
            return dict(best, repair=result.get("repair")) if result.get("repair") else best, net
        except Exception as exc:  # the safety net must never break the run report
            logger.warning("Safety net failed: %s", exc)
            return result, None

    def _repair_backend(self, workspace, contract, run_id: str, task_map: Dict[str, Any],
                        assignments: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        result = self._smoke_test(workspace, contract)
        if not result or result.get("status") != "FAILED" or not smoke_repair_enabled():
            return result
        backend_record = next((r for r in assignments if r.get("status") == "COMPLETED"
                               and _category_value(task_map.get(r["task_id"], {})) == "BACKEND"), None)
        backend_path = smoke_test.find_backend(workspace.path)
        agent = next((a for a in self.evaluator.registered_agents
                      if backend_record and a.name == backend_record.get("assigned_agent")), None)
        if backend_record is None or backend_path is None or agent is None:
            return result
        if getattr(agent.status, "value", str(agent.status)) in ("ERROR", "OFFLINE"):
            return result

        relative = backend_path.relative_to(workspace.path).as_posix()
        original = dict(task_map[backend_record["task_id"]])
        best_code = backend_path.read_text(encoding="utf-8", errors="replace")
        best, best_score = result, _smoke_score(result)
        repair = {"attempted": True, "agent": agent.name, "failures": _smoke_failures(result),
                  "before": {"status": result.get("status"), "reason": result.get("reason")}, "rounds": []}
        for round_no in range(1, smoke_repair_rounds() + 1):
            failures = _smoke_failures(best)
            fix_task = dict(original)
            auth = auth_paths(contract)
            # 11 Dec: the repair of a specification's backend gets the document again (exact statuses / messages)
            document = spec_block(TaskCategory.BACKEND, contract, getattr(self, "_run_requirement", ""))
            fix_task.update({
                # a new task id per round: workers cache finished (run_id, task_id) pairs and replay them
                "task_id": f"{original['task_id']}-fix{round_no}",
                "run_id": run_id,
                "description": (
                    f"{original.get('description', '')}\n\n"
                    + (f"{document}\n\n" if document else "")
                    + "YOUR FILE FAILED THE AUTOMATIC SMOKE TEST (a real client "
                    + ("registered, logged in and called" if auth else "called")
                    + " every endpoint). Return the COMPLETE corrected file. Keep the Master's plumbing (imports, "
                    + (f"CORS, database setup, {auth[0]}, {auth[1]}, current_user, GET /" if auth
                       else "CORS, database setup, error format, GET /")
                    + ") exactly as it is and fix:\n- "
                    + "\n- ".join(failures)
                    + f"\n\nCurrent file ({relative}, Master plumbing shortened):\n```python\n"
                    f"{scaffold.compact_plumbing(best_code)[:7000]}\n```"),
                "context_artifacts": {"shared_contract": contract, "smoke_test_failures": failures,
                                      "previous_backend_file": relative},
            })
            step = {"round": round_no}
            try:
                agent.status = AgentStatus.IDLE
                answer = agent.execute_task(fix_task)
                files = ((getattr(answer, "output_artifacts", None) or {}).get("files")) or []
                usable = (normalize_worker_status(getattr(answer, "status", "FAILED")) == "SUCCESS" and files
                          and _generation_mode(answer) not in FALLBACK_MODES)
                if not usable:
                    step["outcome"] = "agent returned no usable file"
                    repair["rounds"].append(step)
                    continue
                candidate = str(files[0].get("content", ""))
                if contract:
                    candidate = (scaffold.restore_plumbing(candidate, scaffold.backend_skeleton(contract))
                                 or candidate)
                candidate = scaffold.ensure_main_block(candidate)
                workspace.write_files([{"filename": relative, "content": candidate}], owner=original["task_id"])
                trial = self._smoke_test(workspace, contract) or {"status": "FAILED", "checks": []}
            except Exception as exc:  # a failed repair must never break the run report
                step["outcome"] = f"repair failed: {type(exc).__name__}: {str(exc)[:200]}"
                repair["rounds"].append(step)
                workspace.write_files([{"filename": relative, "content": best_code}], owner=original["task_id"])
                continue
            score = _smoke_score(trial)
            step.update({"status": trial.get("status"), "reason": trial.get("reason")})
            if score > best_score:
                best, best_score, best_code = trial, score, candidate
                step["outcome"] = "kept (better)"
            else:
                workspace.write_files([{"filename": relative, "content": best_code}], owner=original["task_id"])
                step["outcome"] = "reverted (not better)"
            repair["rounds"].append(step)
            if best.get("status") == "PASSED":
                break
        repair["outcome"] = ("fixed" if best.get("status") == "PASSED"
                             else "improved" if best is not result else "still failing")
        best = dict(best)
        best["repair"] = repair
        logger.info("Smoke repair by %s: %s after %d round(s)", agent.name, repair["outcome"], len(repair["rounds"]))
        return best

    @staticmethod
    def _ensure_page(workspace, contract, project_title: str, requirement: str = "") -> Optional[Dict[str, Any]]:
        """
        S5 (3 Dec): the library run's page could not sign up (wrong body keys) and loaded its list without the
        token. When the Frontend agent's page has such problems (page_scaffold.check_page), the Master's
        working page is written as index.html (GET / serves it); the agent's page stays in the folder.
        4 Dec, games and tools (contract kind "tool"): when the Master has a tested page for the requested tool
        (tool_pages: XOX, calculator, converter...), that page is served (MASTER_TOOL_TEMPLATE, default on): a
        small model's game can look complete and still never declare a winner, which no check can see. Without
        a template the agent's game is kept unless it has no script or nothing to press; gaps in saving its
        results are notes. Also writes the run note. Never breaks the run report.
        """
        if workspace is None:
            return None
        try:
            from src.master import tool_pages
            root = workspace.path
            backend = smoke_test.find_backend(root)
            serves_page = _serves_page(backend)
            pages = sorted(root.rglob("*.htm*"), key=lambda p: (p.name == page_scaffold.INDEX_PAGE, str(p)))
            agent_page = pages[0] if pages else None
            text = agent_page.read_text(encoding="utf-8", errors="replace") if agent_page else None
            is_tool = bool(contract) and contract.get("kind") == "tool"
            tool = tool_pages.choose_tool(f"{project_title} {requirement}") if is_tool else None
            notes: List[str] = []
            if is_tool:
                problems = page_scaffold.tool_page_problems(text)
                if text and not problems:
                    notes = page_scaffold.check_page(text, contract)
            else:
                problems = page_scaffold.check_page(text, contract) if contract else []
            result = {"agent_page": agent_page.relative_to(root).as_posix() if agent_page else None,
                      "problems": problems, "notes": notes, "served": None,
                      "kind": "tool" if is_tool else "data", "tool": tool}
            use_template = bool(tool) and tool_template_enabled()
            if contract and serves_page and (problems or use_template):
                result["served"], result["agent_page"] = _serve_master_page(
                    workspace, contract, project_title, requirement, result["agent_page"], backend)
                result["source"] = "master"
                result["reason"] = ("; ".join(problems) if problems else
                                    f"Master'ın denenmiş {tool_pages.tool_title(tool, f'{project_title} {requirement}')} sayfası")
                logger.info("Master page written as %s (%s)", result["served"], result["reason"])
            else:
                result["served"], result["source"] = result["agent_page"], "agent" if agent_page else None
                folder = _page_dir(root, backend)
                if serves_page and agent_page is not None and agent_page.parent != folder \
                        and not (folder / page_scaffold.INDEX_PAGE).exists():
                    # GET / only looks in the backend's folder: the agent's page in another folder would never show
                    index = folder / page_scaffold.INDEX_PAGE
                    index.write_text(text or "", encoding="utf-8")
                    result["served"] = index.relative_to(root).as_posix()
            tests = sorted(p.relative_to(root).as_posix() for p in root.rglob("test_*.py"))
            workspace.write_files([{"filename": RUN_NOTE,
                                    "content": run_note(project_title,
                                                        backend.relative_to(root).as_posix() if backend else None,
                                                        tests, auth=page_scaffold.has_auth(contract),
                                                        tool=is_tool, roles=(contract or {}).get("roles"))}], owner="master-note")
            return result
        except Exception as exc:  # the page check must never break the run report
            logger.warning("Page check failed: %s", exc)
            return {"problems": [f"sayfa kontrolü çalışmadı: {exc}"], "served": None, "source": None}

    @staticmethod
    def _final_page_check(workspace, contract, project_title: str, requirement: str,
                          page_result: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """
        4 Dec, after the repair rounds and the safety net (so against the final backend):
        1. a page _ensure_page found unusable while the agents' backend did not serve GET / is replaced now;
        2. the static checks read the HTML; a page whose script stops at the first line or whose buttons
        throw passed them (3 Dec: the library page "worked" until it was opened by hand). After the repair
        rounds and the safety net (so against the final backend) the served page is opened in headless Edge /
        Chrome and its buttons are pressed (browser_check). When the agent's page fails, the Master's page
        replaces it and is checked the same way. A game without a Master template is only replaced when it
        does not load or has nothing to press: a click error in one button still leaves a playable game, and
        the Master's page for it would only be a results form. Runs where the smoke test runs; never breaks
        the run report.
        """
        if workspace is None or not page_result:
            return page_result
        try:
            root = workspace.path
            backend = smoke_test.find_backend(root)
            if (page_result.get("source") != "master" and page_result.get("problems") and contract
                    and _serves_page(backend)):
                # 4 Dec: when the page was checked the agents' backend did not serve GET / (template backend);
                # the safety net's backend does, so the unusable page is replaced now, browser or not
                served, agent_page = _serve_master_page(workspace, contract, project_title, requirement,
                                                        page_result.get("agent_page"), backend)
                page_result = dict(page_result, served=served, agent_page=agent_page, source="master",
                                   reason="; ".join(page_result["problems"]))
                logger.info("Master page served after the backend changed (%s)", page_result["reason"])
            if not page_result.get("served") or not browser_check.is_enabled():
                return page_result
            report = browser_check.run_page_check(root, page_result["served"], backend)
            page_result = dict(page_result, browser=_browser_summary(report))
            logger.info("Browser page check (%s): %s (%s)", page_result["served"], report.get("status"),
                        report.get("reason"))
            if (report.get("status") != "FAILED" or page_result.get("source") != "agent" or not contract
                    or not _serves_page(backend)):
                return page_result
            hard = [p for p in report.get("problems") or [] if not p.startswith("butona basınca")]
            if page_result.get("kind") == "tool" and not page_result.get("tool") and not hard:
                return page_result
            served, agent_page = _serve_master_page(workspace, contract, project_title, requirement,
                                                    page_result["served"], backend)
            master = browser_check.run_page_check(root, served, backend)
            page_result.update(
                agent_page=agent_page, served=served, source="master",
                reason="tarayıcıda: " + "; ".join(report.get("problems") or []),
                problems=list(page_result.get("problems") or [])
                + [f"tarayıcıda: {p}" for p in report.get("problems") or []],
                agent_browser=page_result["browser"], browser=_browser_summary(master))
            logger.info("Agent page failed in the browser; Master page served (%s)", master.get("status"))
            return page_result
        except Exception as exc:  # the browser check must never break the run report
            logger.warning("Browser page check failed: %s", exc)
            return dict(page_result, browser={"status": "SKIPPED", "reason": f"tarayıcı kontrolü çalışmadı: {exc}"})

    def _final_review(self, workspace, contract, run_id: str,
                      integration_review: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """
        S5 (5 Dec): the Integration task runs inside the DAG, BEFORE the Master repairs the backend and writes
        its page, so its verdict describes files that are no longer delivered (a working app could show
        REJECTED). After the last change the Master runs the same rule-based checks (contract, fallback template,
        stubs, undefined names; no model, no network) on the delivered folder with
        IntegrationAgent.verify_final_package and keeps the first review for comparison.
        MASTER_FINAL_REVIEW=false switches it off. Must never break the run report.
        """
        if workspace is None or os.environ.get("MASTER_FINAL_REVIEW", "true").strip().lower() in (
                "0", "false", "no", "off"):
            return None
        try:
            from src.agents.integration_agent import IntegrationAgent
            reviewer = IntegrationAgent(agent_id="master-final-review", name="Master final review")
            # the agent's replaced files kept under ajan_ciktilari/ are not part of the app
            files = {p: c for p, c in reviewer._read_package_dir(workspace.path).items()
                     if not p.startswith(AGENT_COPY_DIR + "/")}
            if "index.html" in files:
                # GET / serves index.html; other pages (the agent's page the Master replaced) are not opened
                files = {p: c for p, c in files.items() if p == "index.html" or not p.lower().endswith((".html", ".htm"))}
            if not files:
                return None
            report = reviewer.verify_final_package(files, shared_contract=contract,
                                                   previous_report=integration_review, run_id=run_id)
            result = report.model_dump(mode="json")
            result["review_mode"] = "final"
            result["first_review_status"] = (integration_review or {}).get("status")
            statuses: Dict[str, str] = {p: "APPROVED" for p in files}
            for f in result.get("findings") or []:
                path = f.get("file_path")
                if path in statuses:
                    if f.get("severity") == "CRITICAL":
                        statuses[path] = "REJECTED"
                    elif f.get("severity") == "WARNING" and statuses[path] != "REJECTED":
                        statuses[path] = "REVIEW_REQUIRED"
            self._db(db_manager.update_output_file_reviews, run_id, statuses)
            logger.info("Final review of the delivered package: %s (%d findings)", result.get("status"),
                        len(result.get("findings") or []))
            return result
        except Exception as exc:
            logger.warning("Final review failed: %s", exc)
            return None

    @staticmethod
    def _generated_tests(workspace) -> Optional[Dict[str, Any]]:
        if workspace is None or not smoke_test.is_enabled():
            return None
        try:
            result = generated_tests.run_generated_tests(workspace.path)
        except Exception as exc:  # measuring the tests must never break the run report
            result = {"status": "FAILED", "reason": f"üretilen testler çalıştırılamadı: {exc}",
                      "pass_rate": None, "cases": []}
        logger.info("Generated tests: %s (%s)", result["status"], result.get("reason"))
        return result

    @staticmethod
    def _validate_record(run_id: str, record: Dict[str, Any]) -> Dict[str, Any]:
        """Validates orchestrator task record against OrchestratorTaskRecordContract_v1."""
        OrchestratorTaskRecordContract_v1(
            contract_version=record.get("contract_version", CONTRACT_VERSION),
            run_id=run_id,
            task_id=record["task_id"],
            status=OrchestratorTaskStatus(record["status"]),
            assigned_agent=record.get("assigned_agent"),
            agent_result_status=record.get("agent_result_status"),
            attempted_agents=record.get("attempted_agents", []),
            output_files=record.get("output_files", []),
            error_message=None if record["status"] == "COMPLETED" else record.get("reason"),
        )
        return record

    @classmethod
    def _blocked_record(cls, task: Dict[str, Any], reason: str, run_id: str = "run-blocked") -> Dict[str, Any]:
        return cls._validate_record(run_id, {
            "contract_version": CONTRACT_VERSION,
            "run_id": run_id,
            "task_id": task["task_id"],
            "title": task["title"],
            "assigned_agent": None,
            "model_used": None,
            "fit_score": 0.0,
            "execution_time_seconds": 0.0,
            "status": "BLOCKED",
            "agent_result_status": None,
            "reason": reason,
            "attempted_agents": [],
            "output_files": []
        })
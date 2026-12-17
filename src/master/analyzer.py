"""
Requirements Analyzer & Task Decomposition Engine.

S4-07 (Eren Görkem Çolak): the Master model (qwen2.5:7b on local Ollama) reads the
requirement and returns
  - the tasks for this requirement (category, title, description, dependencies), and
  - a shared contract (entities with table / field names, API endpoints) that every
    worker agent receives, so the generated files use the same names and fit together.

The model output is normalised and checked before use (known categories only, at most
MAX_LLM_TASKS tasks, unique ids, no cycles; an INTEGRATION task is always added last).
If the model is switched off, unreachable or returns something unusable, the fixed
6-task template below is used and the result says so (decomposition_mode="template"
plus fallback_reason) - the run never silently pretends the model planned it.

The model is only asked when use_llm is True (the Streamlit UI turns it on, or
MASTER_ANALYZER_USE_OLLAMA=true). The default stays the template, so unit tests and
scripts never call Ollama by accident.
"""

import json
import os
import re
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.agents.base_agent import TaskCategory
from src.master import contract_completion
from src.master.app_model import auth_paths, is_account_entity

MAX_LLM_TASKS = 10  # raw model tasks accepted (same-category tasks are merged afterwards)
# One task per worker role: every agent writes one file, all from the same contract.
# A model that splits e.g. the backend into 3 tasks would otherwise get 3 separate FastAPI apps (seen with
# qwen2.5:7b on 19.11.2026), and a missing role (no FRONTEND task) would leave that agent idle.
CORE_CATEGORIES = ("DATABASE", "BACKEND", "FRONTEND", "TESTING")
# REQUIREMENTS tasks from the model are dropped: the Master already did that work by writing the shared
# contract, and a separate "architecture skeleton" task produced a second FastAPI app on the backend agent.
CATEGORY_ORDER = CORE_CATEGORIES
DEFAULT_TASKS = {
    "DATABASE": ("Database schema", "Create the tables of the shared contract."),
    "BACKEND": ("Backend API", "Implement every endpoint of the shared contract."),
    "FRONTEND": ("User interface", "Build the page that uses every endpoint of the shared contract."),
    "TESTING": ("API tests", "Test the main endpoints of the shared contract."),
}
DEFAULT_MODEL = "qwen2.5:7b"
# S5 (3 Dec): an attached project document can be long. The planner reads up to this many characters of
# the requirement (MASTER_ANALYZER_MAX_CHARS) and asks Ollama for a context window that fits the prompt
# and the answer; a short typed requirement keeps Ollama's default window, so the loaded model is reused.
# 17 Dec: 30,000 (was 16,000) so a long instructor document is read whole; see planner_text
DEFAULT_MAX_REQUIREMENT_CHARS = 30000
PLANNER_NUM_PREDICT = 1500
MAX_RULES = 6
MAX_RULE_CHARS = 160
OLLAMA_DEFAULT_CTX = 4096
MAX_PLANNER_CTX = 20480  # 30,000 characters / 2 + answer; was 16384
# On the Master PC (GTX 1650, 4 GB: qwen2.5:7b runs half on the CPU, ~5 tokens/s) a 4.7k-character brief
# took 174 s and a 2-page scanned brief hit the 180 s default timeout (3 Dec). A prompt with an attached
# document, or one that needs a larger window, gets at least this long.
LONG_PROMPT_TIMEOUT = 420
# a prompt that needs more than a 16k window (a 20-30k character document) gets longer still
VERY_LONG_PROMPT_TIMEOUT = 720
# 4 Dec: a typed requirement took 98-147 s to plan and a long one 174 s, so 180 s left almost no margin
DEFAULT_TIMEOUT = 300
# One more try when the answer was cut off or unusable (the same prompt with seed 42 gives the same answer)
RETRY_NOTE = ("\n(Your previous answer could not be used: {reason}. Answer again with ONE complete JSON object "
              "that has both \"contract\" and \"tasks\". Keep it short: at most 4 entities, 10 endpoints and "
              "one-sentence descriptions.)\n")
RETRY_REASONS = ("EMPTY_RESPONSE", "INVALID_JSON", "INVALID_TASKS", "INVALID_CONTRACT")
DOCUMENT_MARKER = "--- Ekli belge:"
DOCUMENT_HINT = ("(The requirement contains attached document text between '--- Ekli belge' and '--- Belge sonu' "
                 "lines. Plan only the software the document asks for; ignore cover pages, course details, "
                 "deadlines, grading and report-format instructions.)")

CATEGORY_ALIASES = {
    "REQUIREMENTS": "REQUIREMENTS", "ARCHITECTURE": "REQUIREMENTS", "DESIGN": "REQUIREMENTS",
    "DATABASE": "DATABASE", "DB": "DATABASE", "SQL": "DATABASE", "SCHEMA": "DATABASE",
    "BACKEND": "BACKEND", "API": "BACKEND", "SERVER": "BACKEND",
    "FRONTEND": "FRONTEND", "UI": "FRONTEND", "WEB": "FRONTEND", "CLIENT": "FRONTEND",
    "TESTING": "TESTING", "TEST": "TESTING", "TESTS": "TESTING", "QA": "TESTING",
}
SPECIALTY = {
    "REQUIREMENTS": "architecture", "DATABASE": "database", "BACKEND": "backend",
    "FRONTEND": "frontend", "TESTING": "testing", "INTEGRATION": "integration",
}
ID_PREFIX = {"REQUIREMENTS": "req", "DATABASE": "db", "BACKEND": "be", "FRONTEND": "fe",
             "TESTING": "qa", "INTEGRATION": "int"}
# Short rules appended to every description: the worker models are small (3B-7B) and
# these limits keep them inside their timeout and away from SQL they get wrong (#41).
AUTH_TABLES = ("users", "user", "accounts", "members", "customers")
AUTH_WORDS = ("register", "signup", "sign-up", "login", "signin", "sign-in", "token", "auth")


def _is_auth_endpoint(ep: Dict[str, Any], entities: List[Dict[str, Any]]) -> bool:
    """POST /register, /users/login, /auth/signin... or POST /users (creating a user = signing up)."""
    if ep.get("method") != "POST":
        return False
    parts = [p.lower() for p in str(ep.get("path") or "").strip("/").split("/") if p]
    if any(p in AUTH_WORDS for p in parts):
        return True
    # 4 Dec: POST /customers {name, phone, company} in a CRM adds a customer, it is not signing up
    return len(parts) == 1 and parts[0] in AUTH_TABLES and is_account_entity(parts[0], ep.get("request") or [])
INDEPENDENT_CATEGORIES = ("DATABASE", "BACKEND", "FRONTEND")
# 4 Dec: a game / calculator / converter ("tool") is the page itself; the contract only saves its results
TOOL_RULES = {
    "FRONTEND": ("This app is a TOOL: the page IS the game / calculator / converter of the requirement. Write one "
                 "HTML5 page in Turkish, titled with the application's name, whose JavaScript implements ALL of "
                 "its logic (rules, moves, calculation, timer) with buttons the user clicks and a visible result, "
                 "using the Frontend agent's ready stylesheet classes. Save each finished result with fetch POST "
                 "to the contract's endpoint (relative path) and show the saved results from its GET endpoint. "
                 "Never hard-coded sample data."),
    "NO_LOGIN": " This app has no login: do not call current_user and do not send an Authorization header.",
}
# 11 Dec: the rules for an app without sign-in (the requirement says "no login") and for a written specification
# (the instructor's sample brief states its endpoints, status codes, messages and screens)
NO_LOGIN_RULES = {
    "BACKEND": ("Start from the BACKEND SKELETON in this task: it already has the imports, CORS, the SQLite "
                "connection, schema.sql loading, every contract table and GET / serving the page. The app has no "
                "login. Return the COMPLETE file: keep the skeleton as it is and replace every stub that raises "
                "HTTPException(501) with real logic. Use only the helpers insert(table, dict) and query(sql, params). "
                "Return plain dicts or lists of dicts. No SQLAlchemy, no OAuth2 classes, no new imports."),
    "FRONTEND": ("Write one HTML5 page in {language}, titled with the application's name, using the Frontend "
                 "agent's ready stylesheet classes (cards, grid, tabs, alerts) that loads and sends ALL data through "
                 "the shared contract's endpoints with fetch on relative paths (e.g. fetch('/items')), never "
                 "hard-coded sample data. Use the contract's field names in forms and lists and show success and "
                 "error messages. The app has no login: no sign-up / log-in form, no Authorization header."),
}
SPEC_RULES = {
    "DATABASE": ("Use SQLite 3 with only CREATE TABLE IF NOT EXISTS and CREATE INDEX statements; no CHECK "
                 "constraints, triggers or subqueries. Create exactly the tables and columns of the shared contract "
                 "(the requirement document defines them) and nothing else."),
    "BACKEND": ("Start from the BACKEND SKELETON in this task: it already has the imports, CORS, the SQLite "
                "connection, schema.sql loading, the contract tables, the error body format of the document and "
                "GET / serving the page. Return the COMPLETE file: keep the skeleton as it is and replace every stub "
                "that raises HTTPException(501) with the logic the SPECIFICATION gives for that endpoint: its exact "
                "path, success status, response body shape, validation and error cases (raise "
                "HTTPException(<status>, \"<the document's message>\")). Use only the helpers insert(table, dict) "
                "and query(sql, params). Return plain dicts or lists of dicts. No SQLAlchemy, no new imports."),
    "FRONTEND": ("Write one HTML5 page in {language} that does exactly what the SPECIFICATION describes: every "
                 "page it lists is a section of this one file, switched by a navigation bar whose current link is "
                 "highlighted; the first page shows when the app opens. Use the document's exact headings, labels, "
                 "button texts and messages. Call only the contract's endpoints with fetch on the same relative "
                 "paths (e.g. fetch('/api/books')), read list answers in the shape the document gives, and show "
                 "every value with textContent, never innerHTML. No sample data."),
    "TESTING": ("Write concise pytest tests (under 60 lines) with fastapi.testclient.TestClient(app) for the "
                "endpoints of the API SPECIFICATION: the success case and the error cases it lists, with the status "
                "codes, messages and response shapes it gives. Make test data unique (uuid) so tests do not collide; each "
                "test adds the records it checks itself (never relies on another test's records)."),
}
SPEC_LOGIN_RULES = {
    "BACKEND": (" POST {register} and POST {login} are already written in the skeleton: keep them. Call "
                "current_user(authorization) in every other endpoint and store / filter by its \"id\" as user_id."),
    "FRONTEND": (" The app has sign-in: first show Log in and Sign up forms (POST {register} with {fields}; POST {login} "
                 "with {identity} and {password}, sent as JSON); keep the returned token in localStorage and send "
                 "Authorization: 'Bearer ' + token with every other request."),
    "TESTING": (" The app has sign-in: each test first registers its own unique user with POST {register} ({fields}) and "
                "logs in with POST {login} ({identity}, {password}), then sends headers={{'Authorization': 'Bearer ' + token}} "
                "with every other call."),
}
LANGUAGE_NAMES = {"en": "English", "tr": "Turkish"}

CATEGORY_RULES = {
    "REQUIREMENTS": "Keep it a concise FastAPI skeleton (under 45 lines) that follows the shared contract.",
    "DATABASE": ("Use SQLite 3 with only CREATE TABLE IF NOT EXISTS and CREATE INDEX statements; "
                 "no CHECK constraints, triggers or subqueries. Use the table and column names of the shared contract."),
    "BACKEND": ("Start from the BACKEND SKELETON in this task: it already has the imports, CORS, the SQLite "
                "connection, schema.sql loading, every contract table, /register, /login with a token, the "
                "current_user(authorization) lookup and GET / serving the page. Return the COMPLETE file: keep "
                "the skeleton as it is and replace every stub that raises HTTPException(501) with real logic. Use "
                "only the helpers insert(table, dict), query(sql, params) and current_user(authorization) (call "
                "it in every endpoint that belongs to the logged-in user and take user_id from it). Return plain "
                "dicts or lists of dicts. No SQLAlchemy, no OAuth2 classes, no new imports."),
    "FRONTEND": ("Write one HTML5 page in Turkish, titled with the application's name, using the Frontend agent's "
                 "ready stylesheet classes (cards, grid, tabs, alerts) that "
                 "loads and sends ALL data through the shared contract's endpoints with fetch on relative paths "
                 "(e.g. fetch('/items')), never hard-coded sample data. Use the contract's field names in forms and "
                 "lists and show success and error messages. After POST /login save the returned token "
                 "(localStorage) and send it as the Authorization: Bearer header on every later request."),
    "TESTING": ("Write 3 concise pytest tests (under 40 lines) for the backend endpoints of the shared contract, "
                "using fastapi.testclient.TestClient. Call only endpoints listed in the contract, with its request "
                "fields, and create test data through those endpoints."),
}

PROMPT = """You are the Master Agent of a multi-agent software team. Plan the work for the requirement below.

Return ONLY a JSON object with this shape:
{{
  "contract": {{
    "kind": "data",
    "entities": [{{"name": "Book", "table": "books", "label": "Kitaplar", "visibility": "shared", "fields": [{{"name": "id", "type": "integer"}}, {{"name": "title", "type": "text"}}]}}],
    "endpoints": [{{"method": "POST", "path": "/books", "description": "add a book", "request": ["title"], "response": "Book"}},
                  {{"method": "GET", "path": "/books", "description": "list or search books", "request": ["title"], "response": "list of Book"}}],
    "rules": ["a book that is on loan cannot be borrowed again (409)"]
  }},
  "tasks": [
    {{"id": "t1", "category": "DATABASE", "title": "short title", "description": "what to build for THIS requirement", "depends_on": []}}
  ]
}}

Rules:
- kind is "data" when the app stores records (most apps). It is "tool" for a game, calculator, converter or
  timer that runs in the web page: its logic is in the page and the contract only saves its results
  (e.g. scores: player_name, score).
- category is one of: DATABASE, BACKEND, FRONTEND, TESTING.
- Exactly one task per category: one DATABASE, one BACKEND, one FRONTEND, one TESTING.
  Each task covers ALL features of the requirement for its layer.
- depends_on lists ids of tasks that must finish first. DATABASE, BACKEND and FRONTEND only need the contract,
  so they have no dependencies. TESTING depends on BACKEND.
- A "data" app has users: the contract includes POST /register and POST /login (request: username, password),
  unless the requirement says there is no login / no user accounts; then it has neither.
- When the requirement itself lists its API endpoints (e.g. "POST /api/books", "GET /api/books?search="), the
  contract has exactly those methods and paths (keep prefixes such as /api) and no others. Never add a feature
  the requirement calls out of scope.
- Every thing the user creates, rates, reviews, books or joins is its own entity with its own table
  (e.g. reviews with rating and comment, enrollments with user_id and class_id). Do not drop features.
- Every action verb in the requirement (borrow, return, join, attend, book, cancel, rate, comment...) is its own
  endpoint, e.g. POST /events/{{id}}/attend or POST /loans. Undo actions count too: return / iade
  (POST /loans/{{id}}/return), cancel / iptal (POST /orders/{{id}}/cancel). Before writing the contract, list the
  requirement's verbs to yourself (Turkish: al, ver, iade et, katıl, iptal et, puanla, yorum yap...) and check
  that each one has an endpoint.
- Joining / borrowing / attending / ordering links the user to a thing: store it in its own table with user_id
  and the thing's id (attendances: user_id, event_id; loans: user_id, book_id) and add a GET endpoint that lists
  the logged-in user's own rows (GET /attendances, GET /loans). "I can see what I joined / borrowed" needs it.
- Tables of things a logged-in user creates or joins have a user_id field. The users table has no user_id.
  user_id is never a request field: the backend takes it from the login token.
- visibility is "shared" when every user sees all rows (books, events, products, recipes) and "private" when
  each user sees only their own rows (loans, orders, to-dos, notes). label is the table's name in the
  requirement's language.
- The contract is shared by every agent: 1 to 5 entities, snake_case table and field names, 3 to 10 endpoints
  that cover every feature in the requirement. Every entity users create or change has a POST (or PUT) endpoint,
  every list or search has a GET endpoint. "request" lists the body or query field names, "response" names what comes back.
- "rules" lists the business rules the requirement states (limits, required or positive values, what is an
  error, what is not allowed, who may do what), at most 6, one short English sentence each with the HTTP error
  code. Use [] when the requirement states none. Do not invent rules.
- Descriptions name the concrete entities, fields and endpoints. No code in the JSON.

Project: {title}
Requirement:
{requirement}
"""


class DecompositionError(Exception):
    """The model answer could not be turned into a usable plan (reason in .reason)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def _env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def planner_text(requirement_text: Any, cut: bool = True) -> str:
    """
    17 Dec (bug reporting spec, 18,187 characters): the planner got the first 16,000 characters and lost the
    last acceptance criteria. PDF text is mostly blank lines and one word per line; when a requirement is
    over the limit, the out-of-scope part is dropped and the text is condensed first (15,362 characters:
    all of it fits). Only what is still too long is cut. A larger window is not used: on the Master PC
    (GTX 1650, 4 GB) a 30k prompt needs a 20k window and up to VERY_LONG_PROMPT_TIMEOUT to plan.
    """
    from src.master import spec_reader
    text = str(requirement_text or "")
    limit = max_requirement_chars()
    if len(text) > limit:
        text = spec_reader.condensed(spec_reader.scope_text(text), 10 ** 9)
    return text[:limit] if cut else text


def _short(text: Any, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def max_requirement_chars() -> int:
    try:
        value = int(os.getenv("MASTER_ANALYZER_MAX_CHARS") or DEFAULT_MAX_REQUIREMENT_CHARS)
    except ValueError:
        value = DEFAULT_MAX_REQUIREMENT_CHARS
    return max(1000, value)


def planner_num_ctx(prompt: str) -> Optional[int]:
    """Context window for the planner prompt, or None when Ollama's default already fits it.
    About 2 characters per token keeps Turkish text on the safe side."""
    needed = len(prompt) // 2 + PLANNER_NUM_PREDICT + 256
    if needed <= OLLAMA_DEFAULT_CTX:
        return None
    return min(MAX_PLANNER_CTX, -(-needed // 2048) * 2048)


def _snake(text: Any) -> str:
    return re.sub(r"[^a-z0-9_]", "", re.sub(r"[\s\-]+", "_", str(text or "").strip().lower()))[:40]


class RequirementsAnalyzer:
    """Decomposes high-level requirements into execution tasks for worker agents."""

    def __init__(self, use_llm: Optional[bool] = None, model: Optional[str] = None,
                 host: Optional[str] = None, timeout: Optional[float] = None,
                 llm_client: Optional[Callable[[str], str]] = None):
        self.use_llm = _env_flag("MASTER_ANALYZER_USE_OLLAMA", False) if use_llm is None else bool(use_llm)
        self.model = model or os.getenv("OLLAMA_MODEL") or DEFAULT_MODEL
        self.host = (host or os.getenv("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
        self.timeout = float(timeout or os.getenv("MASTER_ANALYZER_TIMEOUT") or DEFAULT_TIMEOUT)
        self._llm_client = llm_client

    # ------------------------------------------------------------------ public
    def decompose(self, requirement_text: str, project_title: str = "Generated Software System") -> Dict[str, Any]:
        """
        Returns {requirement_id, project_title, raw_requirement, total_tasks, tasks,
        decomposition_mode ("llm" | "template"), decomposition_label, fallback_reason, shared_contract}.
        """
        req_id = f"req-{uuid.uuid4().hex[:6]}"
        tasks, contract, reason = None, None, "DISABLED"
        if self.use_llm:
            try:
                tasks, contract = self._plan_with_model(requirement_text, project_title)
                reason = None
            except DecompositionError as exc:
                reason = exc.reason
        if tasks is None and self.use_llm:
            # 4 Dec: the planner was asked and failed (Ollama off, cut JSON twice). The old 6-task chain had no
            # contract, so the run could not deliver an app. The Master plans it from the requirement's words.
            contract = contract_completion.fallback_contract(requirement_text, project_title)
            tasks = self._tool_rules(self.normalize_tasks(self._default_tasks()), contract)
            mode, label = "template", f"Sabit şablon ({reason})"
        elif tasks is None:
            tasks = self._template_tasks(project_title)
            mode, label = "template", f"Sabit şablon ({reason})"
        else:
            mode, label = "llm", f"Yerel Ollama ({self.model})"
        return {
            "requirement_id": req_id,
            "project_title": project_title,
            "raw_requirement": requirement_text,
            "total_tasks": len(tasks),
            "tasks": tasks,
            "decomposition_mode": mode,
            "decomposition_label": label,
            "fallback_reason": reason,
            "shared_contract": contract,
        }

    # ------------------------------------------------------------------ model
    def _plan_with_model(self, requirement_text: str, project_title: str) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        requirement = planner_text(requirement_text)
        if DOCUMENT_MARKER in requirement:
            requirement = f"{DOCUMENT_HINT}\n{requirement}"
        prompt = PROMPT.format(max_tasks=MAX_LLM_TASKS, title=_short(project_title, 120), requirement=requirement)
        error: Optional[DecompositionError] = None
        for attempt in range(2):
            ask = prompt if attempt == 0 else prompt + RETRY_NOTE.format(reason=error.reason if error else "")
            raw = self._llm_client(ask) if self._llm_client else self._call_ollama(ask, seed=42 + attempt)
            try:
                return self._plan_from_answer(raw, requirement_text, project_title)
            except DecompositionError as exc:
                error = exc
                if exc.reason not in RETRY_REASONS:
                    break
        raise error

    def _plan_from_answer(self, raw: Any, requirement_text: str, project_title: str):
        """Tasks and the completed contract from one model answer (DecompositionError when unusable)."""
        data = self._parse_json(raw)
        contract = self.normalize_contract(data.get("contract"))
        completed = contract_completion.complete_contract(contract, requirement_text, project_title) if contract else None
        try:
            tasks = self.normalize_tasks(data.get("tasks"))
        except DecompositionError:
            if completed is None:
                raise
            tasks = self.normalize_tasks(self._default_tasks())  # the contract is what matters; roles are fixed
        if completed is None:
            if contract is not None:
                raise DecompositionError("INVALID_CONTRACT", "the contract has no table to store anything in")
            # S4-07 behaviour: a plan without a contract still runs; the Master writes one from the requirement
            completed = contract_completion.fallback_contract(requirement_text, project_title)
        return self._tool_rules(tasks, completed), completed

    @staticmethod
    def _default_tasks() -> List[Dict[str, Any]]:
        return [{"id": cat.lower(), "category": cat, "title": DEFAULT_TASKS[cat][0],
                 "description": DEFAULT_TASKS[cat][1], "depends_on": []} for cat in CORE_CATEGORIES]

    @staticmethod
    def _tool_rules(tasks: List[Dict[str, Any]], contract: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """A tool's page holds the logic (not a CRUD screen); an app without /login must not ask for a token.
        11 Dec: a written specification gets SPEC_RULES, an app without login NO_LOGIN_RULES (the default rules
        talk about /register and /login), and the page is written in the requirement's language."""
        if not contract:
            return tasks
        tool = contract.get("kind") == "tool"
        signing = auth_paths(contract)
        login = signing is not None
        language = (LANGUAGE_NAMES.get(contract.get("lang") or "tr", "Turkish")
                    if contract.get("spec") or contract.get("kind") != "tool" else "Turkish")
        for task in tasks:
            category = task.get("category")
            rule = CATEGORY_RULES.get(category, "")
            if contract.get("spec") and category in SPEC_RULES:
                new = SPEC_RULES[category].format(language=language)
            elif tool and category == "FRONTEND":
                new = TOOL_RULES["FRONTEND"]
            elif not login and category in NO_LOGIN_RULES:
                new = NO_LOGIN_RULES[category].format(language=language)
            else:
                new = rule
            if language != "Turkish":
                new = new.replace("in Turkish", f"in {language}")
            if rule and new != rule:
                task["description"] = task["description"].replace(rule, new)
            if not login and category in ("BACKEND", "FRONTEND", "TESTING"):
                task["description"] += TOOL_RULES["NO_LOGIN"]
            elif contract.get("spec") and category in SPEC_LOGIN_RULES:  # 12 Dec: the document's own sign-in
                from src.master.contract_completion import own_spelling
                stated = own_spelling(contract)
                task["description"] += SPEC_LOGIN_RULES[category].format(
                    register=signing[0], login=signing[1], identity=stated.get("identity") or "username",
                    password=stated.get("password") or "password",
                    fields=", ".join(stated.get("fields") or ["username", "password"]))
            if contract.get("roles") and category in ("BACKEND", "FRONTEND", "TESTING"):  # 12 Dec
                from src.master.roles import describe_roles
                task["description"] += describe_roles(contract["roles"])
                if category == "FRONTEND":
                    task["description"] += " Show the server's error text when an action answers 403."
        return tasks

    def _call_ollama(self, prompt: str, seed: int = 42) -> str:
        options = {"temperature": 0.1, "seed": seed, "num_predict": PLANNER_NUM_PREDICT}
        num_ctx = planner_num_ctx(prompt)
        if num_ctx:
            options["num_ctx"] = num_ctx
        body = json.dumps({"model": self.model, "prompt": prompt, "stream": False, "format": "json",
                           "keep_alive": "30m", "options": options}).encode("utf-8")
        req = urllib.request.Request(f"{self.host}/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            long_prompt = bool(num_ctx) or DOCUMENT_MARKER in prompt
            timeout = max(self.timeout, LONG_PROMPT_TIMEOUT) if long_prompt else self.timeout
            if num_ctx and num_ctx > 16384:
                timeout = max(timeout, VERY_LONG_PROMPT_TIMEOUT)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")).get("response", "")
        except urllib.error.HTTPError as exc:
            raise DecompositionError(f"HTTP_{exc.code}") from exc
        except (TimeoutError, OSError) as exc:  # URLError is an OSError
            text = str(getattr(exc, "reason", exc)).lower()
            raise DecompositionError("TIMEOUT" if "timed out" in text or isinstance(exc, TimeoutError)
                                     else "CONNECTION_REFUSED", str(exc)) from exc
        except ValueError as exc:
            raise DecompositionError("INVALID_RESPONSE", str(exc)) from exc

    @staticmethod
    def _parse_json(raw: Any) -> Dict[str, Any]:
        text = str(raw or "").strip()
        if not text:
            raise DecompositionError("EMPTY_RESPONSE")
        match = re.search(r"\{.*\}", text, re.DOTALL)
        try:
            data = json.loads(match.group(0) if match else text)
        except ValueError as exc:
            raise DecompositionError("INVALID_JSON", str(exc)) from exc
        if not isinstance(data, dict):
            raise DecompositionError("INVALID_JSON", "top level is not an object")
        return data

    # ------------------------------------------------------------------ normalisation
    @staticmethod
    def normalize_tasks(raw_tasks: Any) -> List[Dict[str, Any]]:
        """Model tasks -> engine tasks with our ids, specialties, rules and a final INTEGRATION task."""
        if not isinstance(raw_tasks, list):
            raise DecompositionError("INVALID_TASKS", "tasks is not a list")
        picked = []
        for item in raw_tasks:
            if not isinstance(item, dict):
                continue
            category = CATEGORY_ALIASES.get(str(item.get("category", "")).strip().upper())
            if category is None or category not in CORE_CATEGORIES:
                continue  # INTEGRATION is added by the analyzer; REQUIREMENTS = the contract itself
            picked.append((item, category))
        if len(picked) < 2:
            raise DecompositionError("INVALID_TASKS", f"only {len(picked)} usable tasks")
        if len(picked) > MAX_LLM_TASKS:
            raise DecompositionError("INVALID_TASKS", f"{len(picked)} tasks (max {MAX_LLM_TASKS})")

        # Merge same-category tasks into one (keeps every model id pointing at the merged task)
        groups: Dict[str, Dict[str, Any]] = {}
        id_map: Dict[str, str] = {}
        for item, category in picked:
            group = groups.setdefault(category, {"titles": [], "descriptions": [], "raw_deps": []})
            title = _short(item.get("title"), 80)
            description = _short(item.get("description"), 400)
            if title and title not in group["titles"]:
                group["titles"].append(title)
            if description and description not in group["descriptions"]:
                group["descriptions"].append(description)
            deps = item.get("depends_on", item.get("dependencies", item.get("dependson", [])))
            group["raw_deps"].extend(deps if isinstance(deps, list) else [deps] if deps else [])
            new_id = f"task-{ID_PREFIX[category]}-1"
            id_map[str(item.get("id") or item.get("task_id") or new_id)] = new_id

        # Every worker role gets a task, even if the model forgot one
        for category in CORE_CATEGORIES:
            if category not in groups:
                title, description = DEFAULT_TASKS[category]
                groups[category] = {"titles": [title], "descriptions": [description], "raw_deps": []}

        tasks = []
        for category in CATEGORY_ORDER:
            if category not in groups:
                continue
            group = groups[category]
            task_id = f"task-{ID_PREFIX[category]}-1"
            title = " + ".join(group["titles"])[:120] or DEFAULT_TASKS.get(category, (f"{category.title()} task",))[0]
            description = " ".join(d if d.endswith(".") else d + "." for d in group["descriptions"])[:900]
            deps = []
            for dep in group["raw_deps"]:
                mapped = id_map.get(str(dep))
                if mapped and mapped != task_id and mapped not in deps:
                    deps.append(mapped)
            tasks.append({
                "task_id": task_id,
                "title": title if len(title) >= 2 else f"{category.title()} task",
                "category": category,
                "description": f"{description} {CATEGORY_RULES[category]}",
                "dependencies": deps,
                "required_specialty": SPECIALTY[category],
            })

        # The contract is enough for DATABASE / BACKEND / FRONTEND, so they run in parallel (S5: the model
        # sometimes chained FRONTEND after BACKEND, which left only FRONTEND || TESTING in parallel).
        # TESTING needs the backend code it tests (code_under_test only comes from finished tasks).
        backend_ids = [t["task_id"] for t in tasks if t["category"] == "BACKEND"]
        for task in tasks:
            if task["category"] in INDEPENDENT_CATEGORIES:
                task["dependencies"] = []
            if task["category"] == "TESTING":
                for be in backend_ids:
                    if be not in task["dependencies"]:
                        task["dependencies"].append(be)

        from src.master.scheduler import TaskScheduler  # local import: scheduler imports nothing from here
        if TaskScheduler().find_cycles(tasks):
            raise DecompositionError("CYCLE", "the model's dependencies contain a cycle")

        tasks.append({
            "task_id": "task-int-1",
            "title": "Code Review, Integration & Deployment Package",
            "category": TaskCategory.INTEGRATION.value,
            "description": ("Review all generated files against the shared contract, report syntax errors and "
                            "conflicts, assemble the final package."),
            "dependencies": [t["task_id"] for t in tasks],
            "required_specialty": "integration",
        })
        return tasks

    @staticmethod
    def normalize_contract(raw: Any) -> Optional[Dict[str, Any]]:
        """Small, predictable contract: up to 4 entities (10 fields each) and 10 endpoints."""
        if not isinstance(raw, dict):
            return None
        entities = []
        for ent in raw.get("entities") or []:
            if not isinstance(ent, dict):
                continue
            name = _short(ent.get("name"), 40)
            table = _snake(ent.get("table") or name)
            fields = []
            for f in ent.get("fields") or []:
                if isinstance(f, dict) and _snake(f.get("name")):
                    fields.append({"name": _snake(f.get("name")), "type": _short(f.get("type") or "text", 20).lower()})
                elif isinstance(f, str) and _snake(f):
                    fields.append({"name": _snake(f), "type": "text"})
            if is_account_entity(table, [f["name"] for f in fields]):  # 3 Dec: the planner gave users a user_id
                fields = [f for f in fields if f["name"] != "user_id"]
            if name and table and fields:
                entity = {"name": name, "table": table, "fields": fields[:10]}
                # 4 Dec: who sees the rows (shared catalogue vs one user's records) and the Turkish name
                visibility = str(ent.get("visibility") or "").strip().lower()
                if visibility in ("shared", "private"):
                    entity["visibility"] = visibility
                if _short(ent.get("label"), 40):
                    entity["label"] = _short(ent.get("label"), 40)
                entities.append(entity)
        endpoints = []
        for ep in raw.get("endpoints") or []:
            if not isinstance(ep, dict):
                continue
            method = str(ep.get("method") or "GET").strip().upper()
            path = str(ep.get("path") or "").strip()
            if method in ("GET", "POST", "PUT", "PATCH", "DELETE") and path.startswith("/"):
                entry = {"method": method, "path": path[:80], "description": _short(ep.get("description"), 120)}
                # 3 Dec: the planner listed user_id as a request field; it comes from the login token
                request = [_snake(f) for f in (ep.get("request") or []) if isinstance(f, str) and _snake(f)
                           and _snake(f) != "user_id"]
                if request:  # S5: request/response shape so tests call what the backend really serves
                    entry["request"] = request[:10]
                if ep.get("response"):
                    entry["response"] = _short(ep.get("response"), 60)
                endpoints.append(entry)
        if not entities and not endpoints:
            return None
        endpoints = endpoints[:10]
        # S5: an app with users needs real sign up / log in, not only "create user". 30 Nov: the planner also
        # wrote POST /users and /users/login next to them, so every agent picked a different one. Sign up and
        # log in are always exactly POST /register and POST /login (the backend skeleton serves those).
        has_users = any(is_account_entity(e["table"], [f["name"] for f in e["fields"]]) for e in entities) or any(
            _is_auth_endpoint(ep, entities) for ep in endpoints)
        if has_users:
            endpoints = [ep for ep in endpoints if not _is_auth_endpoint(ep, entities)]
            for path, desc, response in (("/register", "sign up", "User"), ("/login", "log in", "token")):
                endpoints.append({"method": "POST", "path": path, "description": desc,
                                  "request": ["username", "password"], "response": response})
        for ep in endpoints:
            # 26 Nov: the planner wrote "User" as the /login response and the backend returned the password hash
            if ep["method"] == "POST" and ep["path"].rstrip("/").endswith("/login"):
                ep["response"] = "token"
        contract = {"entities": entities[:5], "endpoints": endpoints[:12]}
        # 8 Dec: the document's business rules (section 6 of the meeting-room brief) never reached the agents,
        # who see only the first 1500 characters of the requirement. The planner reads the whole text.
        rules = [_short(r, MAX_RULE_CHARS) for r in (raw.get("rules") or []) if isinstance(r, str) and _short(r, 5)]
        if rules:
            contract["rules"] = rules[:MAX_RULES]
        kind = str(raw.get("kind") or "").strip().lower()
        if kind in ("data", "tool"):
            contract["kind"] = kind
        return contract

    # ------------------------------------------------------------------ template
    @staticmethod
    def _template_tasks(project_title: str) -> List[Dict[str, Any]]:
        """Fixed 6-task chain used when the model is off or its answer is unusable."""
        return [
            {
                "task_id": "task-req-1",
                "title": "System Specification & Architecture Design",
                "category": TaskCategory.REQUIREMENTS.value,
                "description": (
                    f"Analyze requirement spec for '{project_title}' and generate a concise "
                    "FastAPI architecture skeleton with /health and 2 core resource endpoints (under 45 lines)."
                ),
                "dependencies": [],
                "required_specialty": "architecture"
            },
            {
                "task_id": "task-db-1",
                "title": "Database Schema & Migration Definition",
                "category": TaskCategory.DATABASE.value,
                "description": (
                    "Design simple SQLite 3 tables, relationships, and indexes based on architecture spec. "
                    "IMPORTANT: Do NOT use CHECK constraints, triggers, or subqueries; "
                    "use only simple CREATE TABLE IF NOT EXISTS and CREATE INDEX statements."
                ),
                "dependencies": ["task-req-1"],
                "required_specialty": "database"
            },
            {
                "task_id": "task-be-1",
                "title": "Core Backend API Implementation",
                "category": TaskCategory.BACKEND.value,
                "description": (
                    "Implement a concise FastAPI service (under 50 lines) with /health, "
                    "GET and POST endpoints using Pydantic BaseModel and in-memory dict storage."
                ),
                "dependencies": ["task-db-1"],
                "required_specialty": "backend"
            },
            {
                "task_id": "task-fe-1",
                "title": "Frontend User Interface & Components",
                "category": TaskCategory.FRONTEND.value,
                "description": (
                    "Develop a concise responsive HTML5 UI page with header, main, form, input, button, and ul."
                ),
                "dependencies": ["task-be-1"],
                "required_specialty": "frontend"
            },
            {
                "task_id": "task-qa-1",
                "title": "Automated Testing & Quality Assurance",
                "category": TaskCategory.TESTING.value,
                "description": (
                    "Write 3 concise, self-contained pytest unit test functions (test_normal, test_invalid, "
                    "test_edge, under 35 lines total) using simple assert statements."
                ),
                "dependencies": ["task-fe-1"],
                "required_specialty": "testing"
            },
            {
                "task_id": "task-int-1",
                "title": "Code Review, Integration & Deployment Package",
                "category": TaskCategory.INTEGRATION.value,
                "description": "Review code quality, resolve integration conflicts, assemble final build package and documentation.",
                "dependencies": ["task-qa-1"],
                "required_specialty": "integration"
            }
        ]

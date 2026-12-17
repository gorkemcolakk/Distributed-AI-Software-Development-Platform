"""
Testing Specialist Agent implementation.
Generates unit tests with a local Ollama model (default: deepseek-coder:6.7b).

S3-06 (Berat İnan):
- The task description / context artifacts are sent to the local Ollama model.
- The model reply is parsed and validated (must be valid Python with at least one test_ function).
- Broken model output raises ModelOutputError -> BaseAgent marks the task FAILED.
- When Ollama is unreachable the agent returns a labelled template (FALLBACK_ENABLED=true).
- Output file names coming from the task payload are checked against path traversal (../).

S5-06 (Berat İnan):
- When the task context has a shared_contract, the prompt lists its endpoints as the only ones
  the tests may call, and every client.get/post/... call in the reply is checked against it.
  A call outside the contract is a validation error: the model is asked once more with the
  rejected calls listed (TESTING_AGENT_VALIDATION_RETRIES, default 1), then the task FAILS.
- (27 Nov) The prompt shows a valid example body per POST/PUT endpoint (types from the generated
  backend's Pydantic models when its code is in the context) and says 422 is expected only for a body
  that leaves out a required field. Status-code assertions that contradict the body actually sent
  (422 for a complete body, 200 for a body missing a field) are rejected like off-contract calls.
- (İrem's proposal, book club run) Output follows task['category']: a BACKEND task failed over to this
  agent gets a FastAPI backend (FRONTEND a page, DATABASE a SQL schema) written with that specialist's
  prompt and validation on this agent's model, instead of a test file. TESTING tasks are unchanged.
- (3 Dec, recipe 1/6 and event 1/7 runs) With /register and /login in the contract the prompt gives an
  auth_headers() helper (unique user per test, sign-up 201, log-in token, Authorization: Bearer) and
  rejects tests that call protected endpoints without a token, never log in or register, expect exactly
  200 from sign-up or register one username in several tests. Body schemas of the Master's skeleton are
  rebuilt from the contract (its fields are optional, so a missing field answers 200, not 422).
"""

import ast
import builtins
import json
import os
import re
import socket
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Dict, Any, List, Optional, Callable, Set, Tuple

from src.agents.api_contract import (  # noqa: F401 (re-exported for existing imports)
    ALWAYS_ALLOWED_ENDPOINTS, HTTP_METHODS, contract_endpoints, off_contract, path_matches,
)
from src.agents.base_agent import BaseAgent, AgentCapabilityProfile
from src.agents.testing_patterns import LOGIN_RULE, RULES, example_body, example_tests, find_guesses, sign_up_fields


class ModelOutputError(ValueError):
    """The model answered, but the answer is not a usable Python test file."""


class OllamaCallError(RuntimeError):
    """Ollama could not be reached or returned an HTTP / protocol error."""

    def __init__(self, message: str, error_type: str = "UNKNOWN", status_code: Optional[int] = None):
        super().__init__(message)
        self.error_type = error_type  # TIMEOUT, CONNECTION_REFUSED, NOT_FOUND, HTTP_ERROR, INVALID_RESPONSE
        self.status_code = status_code


class UnsafePathError(ValueError):
    """A requested output path would escape the agent's output directory."""


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def resolve_safe_output_path(base_dir: str, filename: str) -> Path:
    """
    Returns base_dir/filename as an absolute path, or raises UnsafePathError if the
    name is absolute, has a drive letter, contains '..', or resolves outside base_dir.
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
        raise UnsafePathError(f"Yalnızca .py test dosyaları yazılabilir: '{filename}'")

    base = Path(base_dir).resolve()
    candidate = base.joinpath(*parts).resolve()
    if candidate != base and base not in candidate.parents:
        raise UnsafePathError(f"Çıktı dizini dışına yazma girişimi: '{filename}'")
    return candidate


_CODE_BLOCK = re.compile(r"```[ \t]*(?:python|py)?[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_python_code(raw_response: str) -> str:
    """Takes the first fenced code block from the model reply, or the whole reply if there is none."""
    if not raw_response or not raw_response.strip():
        raise ModelOutputError("Model boş yanıt döndürdü.")
    blocks = [b.strip() for b in _CODE_BLOCK.findall(raw_response) if b.strip()]
    if blocks:
        return max(blocks, key=len)
    return raw_response.strip()


def validate_test_code(code: str,
                       backend_names: Optional[Dict[str, Optional[Set[str]]]] = None) -> Tuple[int, int]:
    """
    Checks that the code parses and defines at least one test function.
    Returns (test_function_count, assertion_count).

    S5-06 (event run, 7 Dec):
    - Two test_ functions with the same name in one scope are rejected: Python keeps only the last
      definition, so the first never runs (test_cancel_attendance was defined twice).
    - With backend_names ({module stem: names defined in that backend file}, see backend_defined_names)
      every name imported from a backend module must be defined there; otherwise pytest stops at an
      ImportError and no test runs ('from backend_task_be_1 import app, auth_headers': 8 tests never ran).
      A module whose names are unknown (None) is not judged.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ModelOutputError(f"Model çıktısı geçerli Python değil (satır {exc.lineno}: {exc.msg}).") from exc

    test_functions = 0
    assertions = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            test_functions += 1
        elif isinstance(node, ast.Assert):
            assertions += 1
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr.startswith("assert")):
            assertions += 1

    if test_functions == 0:
        raise ModelOutputError("Model çıktısında hiçbir test_ fonksiyonu bulunamadı.")

    duplicates = find_duplicate_tests(tree)
    if duplicates:
        raise ModelOutputError(
            "Aynı adlı test fonksiyonları var: " + ", ".join(duplicates)
            + ". Python yalnızca son tanımı tutar, öncekiler hiç koşmaz; her teste farklı bir ad ver.")

    missing = find_missing_backend_imports(tree, backend_names or {})
    if missing:
        raise ModelOutputError(
            "Backend'de tanımlı olmayan adlar içe aktarılıyor: " + "; ".join(missing)
            + ". ImportError yüzünden hiçbir test koşmaz; backend'den yalnızca app'i al, "
              "auth_headers gibi yardımcıları test dosyasının içinde tanımla.")

    undefined = find_undefined_names(tree)
    if undefined:
        raise ModelOutputError(
            "Test dosyasında tanımlanmamış ya da içe aktarılmamış adlar kullanılıyor: " + ", ".join(undefined)
            + ". Bu satırlar NameError verir ve testler kalır; her adı içe aktar ya da dosyada tanımla.")
    return test_functions, assertions


# --------------------------------------------------------------------------------------------------
# S5-06 (meeting room run-670c8f37): the tests used uuid.uuid4() without `import uuid`, so 0/3 passed with
# NameError. A name that is used but never bound in the file is either a missing standard import, which
# add_missing_imports puts in without another model call, or is rejected by validate_test_code.
# --------------------------------------------------------------------------------------------------
# name used in the test -> the import line that defines it
KNOWN_IMPORTS = {
    **{m: f"import {m}" for m in ("uuid", "json", "time", "random", "string", "os", "re", "math", "secrets",
                                  "hashlib", "sqlite3", "itertools", "collections", "tempfile", "base64",
                                  "pytest")},
    "Path": "from pathlib import Path",
    "TestClient": "from fastapi.testclient import TestClient",
    "date": "from datetime import date",
    "timedelta": "from datetime import timedelta",
    **{n: f"from pydantic import {n}" for n in ("BaseModel", "Field")},  # 12 Dec: models copied from the document
    **{n: f"from typing import {n}" for n in ("Optional", "List", "Dict", "Any")},
    "timezone": "from datetime import timezone",  # 11 Dec: datetime.now(timezone.utc) in the library run
}
# `datetime.now()` needs the class, `datetime.date.today()` the module
_DATETIME_CLASS_ATTRS = {"now", "utcnow", "today", "fromisoformat", "strptime", "fromtimestamp", "combine", "min", "max"}
_ALWAYS_BOUND = set(dir(builtins)) | {"__name__", "__file__", "__doc__", "__builtins__", "__spec__"}


def find_undefined_names(tree: ast.AST) -> List[str]:
    """
    Names the file reads but never binds (import, def, class, assignment, parameter, loop/with/except
    target, comprehension, global) and that are not builtins, in order of first use. Scopes are not
    told apart, so a name bound anywhere counts as bound: this finds the sure NameErrors only.
    A star import makes every name possible, so nothing is reported then.
    """
    bound = set(_ALWAYS_BOUND)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    return []
                bound.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.arguments):
            for arg in node.posonlyargs + node.args + node.kwonlyargs + [node.vararg, node.kwarg]:
                if arg is not None:
                    bound.add(arg.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif hasattr(ast, "MatchAs") and isinstance(node, getattr(ast, "MatchAs")) and node.name:
            bound.add(node.name)
    undefined: List[str] = []
    for node in sorted((n for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)),
                       key=lambda n: (n.lineno, n.col_offset)):
        if node.id not in bound and node.id not in undefined:
            undefined.append(node.id)
    return undefined


def _import_line_for(name: str, tree: ast.AST) -> Optional[str]:
    if name == "datetime":
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                 and isinstance(n.value, ast.Name) and n.value.id == "datetime"}
        return "from datetime import datetime" if attrs & _DATETIME_CLASS_ATTRS else "import datetime"
    return KNOWN_IMPORTS.get(name)


def add_missing_imports(code: str) -> Tuple[str, List[str]]:
    """
    Puts in the import lines for used-but-unbound names that are standard modules or fixed imports
    (uuid, json, datetime, pytest, TestClient...), after the module docstring and __future__ imports.
    Returns (code, added import lines); code that does not parse is returned unchanged.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code, []
    added: List[str] = []
    for name in find_undefined_names(tree):
        line = _import_line_for(name, tree)
        if line and line not in added:
            added.append(line)
    if not added:
        return code, []
    insert_after = 0
    for stmt in tree.body:
        is_docstring = (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str))
        is_future = isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__"
        if not (is_docstring or is_future):
            break
        insert_after = stmt.end_lineno or insert_after
    lines = code.splitlines()
    new_code = "\n".join(lines[:insert_after] + added + lines[insert_after:])
    return new_code, added


def find_duplicate_tests(tree: ast.AST) -> List[str]:
    """'test_x (2 kez)' for every test function defined more than once at module level or in one class."""
    scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    found: List[str] = []
    for scope in scopes:
        counts: Dict[str, int] = {}
        for node in getattr(scope, "body", []):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                counts[node.name] = counts.get(node.name, 0) + 1
        prefix = f"{scope.name}." if isinstance(scope, ast.ClassDef) else ""
        found += [f"{prefix}{name} ({count} kez)" for name, count in counts.items() if count > 1]
    return found


def _backend_submodule(node: ast.AST, known: Dict[str, Any]) -> bool:
    """`from <backend>.models import X`: the backend is one file, so it has no submodules (17 Dec run)."""
    if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
        return False
    parts = node.module.lower().split(".")
    return len(parts) > 1 and parts[0] in known


def _used_names(tree: ast.AST) -> Set[str]:
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
           {n.value.id for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}


def drop_unused_backend_imports(code: str, backend_names: Dict[str, Optional[Set[str]]]) -> Tuple[str, List[str]]:
    """
    S5 (17 Dec, bug reporting run): the test file had `from backend_task_be_1.models import Bug`, never used Bug,
    and pytest stopped at the ImportError: 0 of its 3 tests ran. An import from the backend that cannot work
    (a submodule of the one-file backend, or a name the backend does not define) and whose names the file
    never uses is removed without another model call. Returns (code, removed lines). Used names are left to
    validate_test_code, which rejects them.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code, []
    known = {module.lower(): names for module, names in (backend_names or {}).items()}
    if not known:
        return code, []
    used = _used_names(tree)
    lines = code.splitlines()
    drop: List[Tuple[int, int]] = []
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
            continue
        names = known.get(node.module.split(".")[-1].lower())
        bad = _backend_submodule(node, known) or (
            names is not None and any(a.name != "*" and a.name not in names for a in node.names))
        bound = [a.asname or a.name for a in node.names]
        if bad and "*" not in bound and not any(b in used for b in bound):
            drop.append((node.lineno, node.end_lineno or node.lineno))
    if not drop:
        return code, []
    removed = ["\n".join(lines[a - 1:b]) for a, b in drop]
    for a, b in reversed(drop):
        del lines[a - 1:b]
    return "\n".join(lines) + ("\n" if code.endswith("\n") else ""), removed


def find_missing_backend_imports(tree: ast.AST, backend_names: Dict[str, Optional[Set[str]]]) -> List[str]:
    """`from <backend> import a, b` lines that name something the backend file does not define."""
    known = {module.lower(): names for module, names in backend_names.items()}
    missing: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
            continue
        if _backend_submodule(node, known):
            missing.append(f"'from {node.module} import ...': backend tek dosya, '{node.module}' diye bir modül yok")
            continue
        module = node.module.split(".")[-1].lower()
        names = known.get(module)
        if names is None:
            continue
        absent = [a.name for a in node.names if a.name != "*" and a.name not in names]
        if absent:
            missing.append(f"'from {node.module} import {', '.join(a.name for a in node.names)}': "
                           f"{', '.join(absent)} '{node.module}' içinde yok")
    return missing


_TOP_DEF_RE = re.compile(r"^(?:async[ \t]+def|def|class)[ \t]+(\w+)", re.M)
_TOP_ASSIGN_RE = re.compile(r"^([A-Za-z_]\w*)[ \t]*(?::[^=\n]*)?=(?!=)", re.M)
_TOP_FROM_RE = re.compile(r"^from[ \t]+\S+[ \t]+import[ \t]+\(?([^)\n]+)\)?", re.M)
_TOP_IMPORT_RE = re.compile(r"^import[ \t]+([^\n]+)", re.M)


def top_level_names(code: str) -> Set[str]:
    """Names a module defines at top level (functions, classes, assignments, imports); works on excerpts."""
    names = set(_TOP_DEF_RE.findall(code or "")) | set(_TOP_ASSIGN_RE.findall(code or ""))
    for group in _TOP_FROM_RE.findall(code or ""):
        for part in group.split(","):
            words = part.strip().split()
            if words:
                names.add(words[-1])  # 'x as y' -> y
    for group in _TOP_IMPORT_RE.findall(code or ""):
        for part in group.split(","):
            words = part.strip().split()
            if words:
                names.add(words[-1].split(".")[0] if len(words) == 1 else words[-1])
    return names


def backend_defined_names(context: Optional[Dict[str, Any]]) -> Dict[str, Optional[Set[str]]]:
    """
    {module stem: names defined in it} for the backend modules in code_under_test. The orchestrator sends
    only the first 1500 characters: a backend built on the Master's skeleton is completed from the same
    contract (its names come after the plumbing); for any other cut file the names are unknown (None).
    """
    context = context or {}
    code_under_test = context.get("code_under_test")
    if not isinstance(code_under_test, dict):
        return {}
    result: Dict[str, Optional[Set[str]]] = {}
    for path, code in code_under_test.items():
        name = PurePosixPath(str(path).replace("\\", "/")).name
        if not name.endswith(".py") or name.startswith("test_") or name.endswith("_test.py"):
            continue
        code = str(code or "")
        names = top_level_names(code)
        if SKELETON_MARKER in code and context.get("shared_contract"):
            from src.master import scaffold
            names |= top_level_names(scaffold.backend_skeleton(context["shared_contract"]))
        elif "(truncated)" in code[-60:]:
            result[PurePosixPath(name).stem] = None
            continue
        result[PurePosixPath(name).stem] = names
    return result


def _literal_path(node: ast.AST) -> Optional[str]:
    """The URL of a call argument: a plain string, or an f-string with each {expr} kept as '{}'."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def find_endpoint_calls(code: str) -> List[Tuple[str, str]]:
    """(METHOD, path) of every client.get('/x') / client.request('POST', '/x') style call with a literal URL."""
    calls = []
    for node in ast.walk(ast.parse(code)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        attr = node.func.attr.lower()
        if attr.upper() in HTTP_METHODS and node.args:
            method, url_node = attr.upper(), node.args[0]
        elif attr == "request" and len(node.args) >= 2 and isinstance(node.args[0], ast.Constant):
            method, url_node = str(node.args[0].value).upper(), node.args[1]
        else:
            continue
        path = _literal_path(url_node)
        if path is None:
            continue
        if "://" in path:  # http://testserver/books -> /books
            path = "/" + path.split("://", 1)[1].partition("/")[2]
        if path.startswith("/"):
            calls.append((method, path))
    return calls


def find_off_contract_calls(code: str, endpoints: List[Tuple[str, str]]) -> List[str]:
    """Calls in the test code that the contract does not define ('POST /orders'), in order, without duplicates."""
    return off_contract(find_endpoint_calls(code), endpoints)


# --------------------------------------------------------------------------------------------------
# S5-06 (27 Nov finding): "invalid request" tests must expect what the contract really defines.
# FastAPI answers 422 only when the JSON body fails Pydantic validation (a required field is missing or
# a value has the wrong type). An empty string or a past date is still a valid str, so the backend
# answers 200 (test_invalid_events expected 422); a body without a required field is rejected with
# 422 (test_tickets expected 200). The agent now shows a valid example body per endpoint and checks
# every status-code assertion against the body that was actually sent.
# --------------------------------------------------------------------------------------------------
BODY_METHODS = ("POST", "PUT", "PATCH")
# Line of the Master's backend skeleton (src/master/scaffold.py) that is inside the code excerpt
SKELETON_MARKER = "plumbing from the Master"
_MODEL_RE = re.compile(r"^class\s+(\w+)\s*\(\s*(?:pydantic\.)?BaseModel\s*\)\s*:[ \t]*\n((?:[ \t]+[^\n]*\n?|[ \t]*\n)*)", re.M)
_FIELD_RE = re.compile(r"^[ \t]+(\w+)\s*:\s*([^=\n#]+?)\s*(=[^\n#]*)?[ \t]*(?:#[^\n]*)?$", re.M)
_ROUTE_RE = re.compile(
    r"@\w+\.(get|post|put|patch|delete)\(\s*[\"']([^\"']+)[\"'][^\n]*\n(?:[ \t]*@[^\n]*\n)*"
    r"[ \t]*(?:async[ \t]+)?def[ \t]+\w+[ \t]*\(([^)]*)\)", re.I)


def _type_kind(annotation: str) -> str:
    """'number', 'bool', 'str' or 'any' for a Pydantic field annotation."""
    a = annotation.replace(" ", "").lower()
    for wrapper in ("optional[", "typing.optional["):
        if a.startswith(wrapper):
            a = a[len(wrapper):-1]
    a = a.split("|")[0]
    if a in ("int", "float", "decimal", "conint", "confloat", "positiveint"):
        return "number"
    if a == "bool":
        return "bool"
    if a in ("str", "emailstr", "constr", "date", "datetime", "time"):
        return "str"
    return "any"


def parse_body_models(code: str) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """
    {(METHOD, path): {"fields": {name: kind}, "required": [names]}} for each route of the generated
    backend that takes a Pydantic body. Uses regexes, so it also works on a truncated code excerpt.
    """
    models: Dict[str, Dict[str, Any]] = {}
    for match in _MODEL_RE.finditer(code or ""):
        fields, required = {}, []
        for f in _FIELD_RE.finditer(match.group(2)):
            name, annotation, default = f.group(1), f.group(2), f.group(3)
            if name in ("model_config", "Config") or annotation.startswith(("ClassVar", "class")):
                continue
            fields[name] = _type_kind(annotation)
            optional = default is not None or "optional" in annotation.lower() or "none" in annotation.lower()
            if not optional:
                required.append(name)
        models[match.group(1)] = {"fields": fields, "required": required}

    routes: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for route in _ROUTE_RE.finditer(code or ""):
        method, path, params = route.group(1).upper(), route.group(2), route.group(3)
        for param in params.split(","):
            if ":" not in param:
                continue
            annotation = param.split(":", 1)[1].split("=")[0].strip()
            if annotation in models:
                routes[(method, path)] = models[annotation]
                break
    return routes


def endpoint_body_schemas(context: Optional[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """
    Body schema of every POST/PUT/PATCH endpoint of the contract: field types and required fields from the
    generated backend when its code is in the context, otherwise the contract's request fields (all
    required, types unknown), as the backend rule asks for Pydantic models with exactly those fields.
    """
    context = context or {}
    code = "\n".join(str(v) for v in (context.get("code_under_test") or {}).values())
    from_code = parse_body_models(code)
    contract = context.get("shared_contract") or {}
    if SKELETON_MARKER in code and contract:
        # The backend was built on the Master's skeleton (src/master/scaffold.py). Its request models come
        # after the plumbing, beyond the 1500-character excerpt, so they are rebuilt from the same contract:
        # every body field is Optional there, so a missing field answers 200, not 422.
        from src.master import scaffold
        for key, schema in parse_body_models(scaffold.backend_skeleton(contract)).items():
            from_code.setdefault(key, schema)
    schemas: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for ep in contract.get("endpoints") or []:
        if not isinstance(ep, dict):
            continue
        method, path = str(ep.get("method") or "").upper(), str(ep.get("path") or "")
        if method not in BODY_METHODS:
            continue
        found = next((s for (m, p), s in from_code.items() if m == method and path_matches(p, path)), None)
        if found is not None:
            # 12 Dec (real model run): the code's "taskname" / task_name is what a client sends as "taskName"
            own = {re.sub(r"[\W_]+", "", str(n)).lower(): str(n) for n in ep.get("request") or [] if isinstance(n, str)}

            def spelled(name: str) -> str:
                return own.get(re.sub(r"[\W_]+", "", name).lower(), name)
            schemas[(method, path)] = dict(found, source="code", fields={spelled(n): k for n, k in found["fields"].items()},
                                           required=[spelled(n) for n in found["required"]])
            continue
        names = [str(n) for n in ep.get("request") or [] if str(n) and str(n) != "id"]
        if names:
            schemas[(method, path)] = {"fields": {n: "any" for n in names}, "required": names, "source": "contract"}
    return schemas


def sample_value(name: str, kind: str) -> Any:
    """A value that passes validation for the field (used in the prompt's example bodies)."""
    lowered = name.lower()
    if kind == "number" or (kind == "any" and (lowered == "id" or lowered.endswith(("_id", "_count")) or lowered in (
            "price", "amount", "quantity", "year", "age", "capacity", "seats", "count", "total", "rating"))):
        return 1
    if kind == "bool" or (kind == "any" and lowered.startswith(("is_", "has_")) or lowered in ("done", "completed")):
        return True
    if "email" in lowered:
        return "user@example.com"
    if "date" in lowered:
        return "2030-12-01"  # a day that has not passed
    if "password" in lowered:
        return "secret123"
    return f"test {lowered}"


def _value_fits(value: Any, kind: str) -> bool:
    if kind == "number":
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return True
        return isinstance(value, str) and re.fullmatch(r"\s*-?\d+(\.\d+)?\s*", value) is not None
    if kind == "bool":
        return isinstance(value, bool) or value in (0, 1, "true", "false", "True", "False", "yes", "no")
    if kind == "str":
        return isinstance(value, str)
    return value is not None


def _field_kind(name: str, schema: Dict[str, Any]) -> str:
    """The field's type; without backend code it is guessed from the name (event_id, capacity -> number)."""
    kind = schema["fields"].get(name, "any")
    if kind != "any":
        return kind
    sample = sample_value(name, "any")
    if isinstance(sample, bool):
        return "bool"
    return "number" if isinstance(sample, int) else "any"


_UNKNOWN = object()


def _call_info(call: ast.Call) -> Optional[Dict[str, Any]]:
    """Method, path and JSON body (when it is a dict literal) of a client.get/post/... call."""
    if not isinstance(call.func, ast.Attribute):
        return None
    attr = call.func.attr.lower()
    if attr.upper() in HTTP_METHODS and call.args:
        method, url_node = attr.upper(), call.args[0]
    elif attr == "request" and len(call.args) >= 2 and isinstance(call.args[0], ast.Constant):
        method, url_node = str(call.args[0].value).upper(), call.args[1]
    else:
        return None
    path = _literal_path(url_node)
    if path is None or not path.startswith("/"):
        return None
    body: Any = None
    for kw in call.keywords:
        if kw.arg == "json":
            if isinstance(kw.value, ast.Dict) and all(isinstance(k, ast.Constant) for k in kw.value.keys):
                body = {k.value: (v.value if isinstance(v, ast.Constant) else _UNKNOWN)
                        for k, v in zip(kw.value.keys, kw.value.values)}
            else:
                body = _UNKNOWN
    has_headers = any(kw.arg == "headers" for kw in call.keywords)
    return {"method": method, "path": path, "body": body, "has_headers": has_headers}


def _status_assertions(func: ast.AST):
    """(call info, expected codes) for every `resp.status_code == X` / `client.x(...).status_code in (...)` in a test."""
    responses: Dict[str, Dict[str, Any]] = {}
    nodes = sorted((n for n in ast.walk(func) if hasattr(n, "lineno")), key=lambda n: (n.lineno, n.col_offset))
    for node in nodes:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            info = _call_info(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if info:
                        responses[target.id] = info
                    else:
                        responses.pop(target.id, None)
        if not isinstance(node, ast.Compare):
            continue
        left = node.left
        if not (isinstance(left, ast.Attribute) and left.attr == "status_code"):
            continue
        if isinstance(left.value, ast.Name):
            info = responses.get(left.value.id)
        elif isinstance(left.value, ast.Call):
            info = _call_info(left.value)
        else:
            info = None
        codes = _expected_codes(node)
        if info and codes:
            yield info, codes


def _expected_codes(compare: ast.Compare) -> Optional[set]:
    """{422} for `x.status_code == 422`, {200, 201} for `x.status_code in (200, 201)`."""
    if len(compare.ops) != 1 or len(compare.comparators) != 1:
        return None
    op, right = compare.ops[0], compare.comparators[0]
    if isinstance(op, ast.Eq) and isinstance(right, ast.Constant) and isinstance(right.value, int):
        return {right.value}
    if isinstance(op, ast.In) and isinstance(right, (ast.Tuple, ast.List, ast.Set)):
        codes = {e.value for e in right.elts if isinstance(e, ast.Constant) and isinstance(e.value, int)}
        return codes if codes and len(codes) == len(right.elts) else None
    return None


def is_spec(task: Dict[str, Any]) -> bool:
    """11 Dec: the Master marks a contract read from a written specification with "spec": true."""
    contract = (task.get("context_artifacts") or {}).get("shared_contract")
    return isinstance(contract, dict) and bool(contract.get("spec"))


def find_wrong_status_expectations(code: str, schemas: Dict[Tuple[str, str], Dict[str, Any]],
                                   auth: bool = False) -> List[str]:
    """
    Status-code assertions that cannot hold for the body the test sends:
    - 4xx expected although every required field is sent with a valid type (the backend answers 200);
    - 2xx expected although a required field is missing or has the wrong type (FastAPI answers 422).
    With auth=True a 401/403 expectation is about the token, not the body, so it is not judged here.
    Calls whose body is not a dict literal, or endpoints without a known schema, are not judged.
    """
    if not schemas:
        return []
    problems: List[str] = []
    tree = ast.parse(code)
    for func in ast.walk(tree):
        if not (isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and func.name.startswith("test")):
            continue
        for info, codes in _status_assertions(func):
            if info["method"] not in BODY_METHODS or info["body"] is _UNKNOWN:
                continue
            if auth and codes <= {401, 403}:
                continue
            schema = next((s for (m, p), s in schemas.items()
                           if m == info["method"] and path_matches(p, info["path"])), None)
            if schema is None:
                continue
            body = info["body"] or {}
            missing = [f for f in schema["required"] if f not in body]
            wrong_type = [f for f, v in body.items()
                          if v is not _UNKNOWN and f in schema["fields"] and not _value_fits(v, _field_kind(f, schema))]
            label = f"{func.name}: {info['method']} {info['path']}"
            expected = "/".join(str(c) for c in sorted(codes))
            if all(400 <= c < 500 for c in codes) and not missing and not wrong_type:
                hint = ("geçersiz istek için zorunlu bir alanı çıkar" if schema["required"] else
                        "bu uçta tüm alanlar opsiyonel, eksik alan da 200 döner; 422 için sayı beklenen alana metin gönder")
                problems.append(f"{label} tüm zorunlu alanları geçerli tiple gönderiyor, uç nokta 200 döner "
                                f"ama test {expected} bekliyor ({hint})")
            elif all(200 <= c < 300 for c in codes) and (missing or wrong_type):
                why = ", ".join([f"eksik alan '{f}'" for f in missing] + [f"'{f}' alanının tipi yanlış" for f in wrong_type])
                problems.append(f"{label} için {why}: FastAPI 422 döner ama test {expected} bekliyor")
    return problems


# --------------------------------------------------------------------------------------------------
# S5-06 (3 Dec finding): protected endpoints must be called with a token. In the recipe (1/6) and event
# (1/7) runs the tests called the endpoints without logging in, and the backend (Master skeleton,
# current_user) answered 401. With /register and /login in the contract, every other call needs
# register -> login -> Authorization: Bearer <token>, each test with its own user.
# --------------------------------------------------------------------------------------------------
REGISTER_SUFFIXES = ("/register", "/signup", "/sign-up")
LOGIN_SUFFIXES = ("/login", "/signin", "/sign-in", "/token")
PUBLIC_PATHS = ("/health", "/")
_GLOBAL_HEADERS_RE = re.compile(r"\.headers\s*(?:\.update\s*\(|\[|=)|TestClient\([^)]*headers\s*=")


def auth_paths(endpoints: List[Tuple[str, str]]) -> Optional[Tuple[str, str]]:
    """(register path, login path) when the contract has both as POST endpoints, else None."""
    register = next((p for m, p in endpoints if m == "POST" and p.rstrip("/").lower().endswith(REGISTER_SUFFIXES)), None)
    login = next((p for m, p in endpoints if m == "POST" and p.rstrip("/").lower().endswith(LOGIN_SUFFIXES)), None)
    return (register, login) if register and login else None


def _stated_answer(ep: Dict[str, Any]) -> str:
    """"  -> 201" / "  -> status_code in (200, 201, 204), answer: a plain JSON list" for an endpoint of a document."""
    status = ep.get("status")
    out = f"  -> {status}" if isinstance(status, int) else "  -> status_code in (200, 201, 204)"
    if str(ep.get("response") or "").lower().startswith("list of"):
        key = (ep.get("envelope") or {}).get("list")
        out += f", the list is r.json()[{key!r}]" if key else ", r.json() is a plain list"
    return out


def task_auth(task: Dict[str, Any], endpoints: List[Tuple[str, str]]) -> Dict[str, Any]:
    """
    12 Dec: sign-in as the contract describes it: {paths, identity, fields, status}. A written specification
    may sign in with an email at /api/auth/signup, so the names come from the contract, not from this file.
    """
    contract = (task.get("context_artifacts") or {}).get("shared_contract")
    contract = contract if isinstance(contract, dict) else {}
    from src.master.app_model import auth_paths as contract_auth_paths
    paths = (contract_auth_paths(contract) if contract.get("spec") else None) or auth_paths(endpoints)
    stated = contract.get("auth") if isinstance(contract.get("auth"), dict) else {}
    identity = str(stated.get("identity") or "username")
    secret = str(stated.get("password") or "password")
    fields = [str(x) for x in stated.get("fields") or []] or [identity, secret]
    status = next((ep.get("status") for ep in contract.get("endpoints") or [] if isinstance(ep, dict) and paths
                   and str(ep.get("method") or "").upper() == "POST"
                   and str(ep.get("path") or "").rstrip("/") == paths[0]), None)
    return {"paths": paths, "identity": identity, "password": secret, "fields": fields, "status": status if isinstance(status, int) else 201,
            "token": [str(x) for x in stated.get("token") or []]}


def _is_auth_or_public(path: str, paths: Tuple[str, str]) -> bool:
    return any(path_matches(p, path) for p in paths) or path in PUBLIC_PATHS


def find_auth_problems(code: str, endpoints: List[Tuple[str, str]], auth: Optional[Dict[str, Any]] = None) -> List[str]:
    """
    For a contract with sign-up and log-in: protected calls without an Authorization header (unless that
    test checks for 401/403), a token used without logging in or without registering first, a sign-up
    expected to answer exactly 200 (it answers 201) and one constant username registered by several tests
    (the second sign-up answers 409).
    """
    auth = auth or {"paths": auth_paths(endpoints), "identity": "username", "status": 201}
    paths = auth["paths"]
    if not paths:
        return []
    register_path, login_path = paths
    created = auth["status"]
    tree = ast.parse(code)
    global_headers = bool(_GLOBAL_HEADERS_RE.search(code))
    problems: List[str] = []

    all_calls = [info for node in ast.walk(tree) if isinstance(node, ast.Call) for info in [_call_info(node)] if info]
    registers = any(i["method"] == "POST" and path_matches(register_path, i["path"]) for i in all_calls)
    logs_in = any(i["method"] == "POST" and path_matches(login_path, i["path"]) for i in all_calls)
    protected = [i for i in all_calls if not _is_auth_or_public(i["path"], paths)]
    if protected and not logs_in:
        problems.append(f"korumalı uçlar çağrılıyor ama hiçbir test giriş yapmıyor (POST {login_path}); "
                        f"token girişten alınmalı")
    if logs_in and not registers:
        problems.append(f"giriş yapılıyor ama kullanıcı önce kaydedilmiyor (POST {register_path}); "
                        f"kayıtsız kullanıcının girişi 401 döner")

    usernames: Dict[str, List[str]] = {}
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        is_test = func.name.startswith("test")
        checks_401 = any(codes <= {401, 403} for _, codes in _status_assertions(func))
        for node in ast.walk(func):
            info = _call_info(node) if isinstance(node, ast.Call) else None
            if not info:
                continue
            if (is_test and not info["has_headers"] and not global_headers and not checks_401
                    and not _is_auth_or_public(info["path"], paths)):
                problems.append(f"{func.name}: {info['method']} {info['path']} token olmadan çağrılıyor "
                                f"(headers={{'Authorization': 'Bearer ' + token}} gönder)")
            body = info["body"] if isinstance(info["body"], dict) else {}
            name = body.get(auth["identity"])
            if info["method"] == "POST" and path_matches(register_path, info["path"]) and isinstance(name, str):
                usernames.setdefault(name, []).append(func.name)
        if is_test:
            for info, codes in _status_assertions(func):
                if (info["method"] == "POST" and path_matches(register_path, info["path"])
                        and all(200 <= c < 300 for c in codes) and created not in codes):
                    problems.append(f"{func.name}: POST {register_path} {created} döner ama test "
                                    f"{'/'.join(str(c) for c in sorted(codes))} bekliyor (in (200, 201) kullan)")

    test_names = {f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name.startswith("test")}
    for name, funcs in usernames.items():
        users = set(funcs) & test_names
        helpers = set(funcs) - test_names
        callers = {t.name for t in ast.walk(tree) if isinstance(t, ast.FunctionDef) and t.name in test_names
                   for n in ast.walk(t) if isinstance(n, ast.Name) and n.id in helpers}
        if len(users | callers) > 1:
            problems.append(f"'{name}' kullanıcı adı birden fazla testte kaydediliyor; ikinci kayıt 409 döner "
                            f"(her test için uuid ile benzersiz kullanıcı adı üret)")
    return problems


def backend_module_name(context: Optional[Dict[str, Any]]) -> Optional[str]:
    """Module stem of the backend .py file from code_under_test or generated_files, if present."""
    context = context or {}
    candidates: List[str] = []
    code_under_test = context.get("code_under_test")
    if isinstance(code_under_test, dict):
        candidates.extend(str(p) for p in code_under_test.keys())
    generated_files = context.get("generated_files")
    if isinstance(generated_files, list):
        candidates.extend(str(p) for p in generated_files)

    py_files = []
    for raw in candidates:
        norm = raw.strip().replace("\\", "/")
        name = PurePosixPath(norm).name.lower()
        if not name.endswith(".py") or name.startswith("test_") or name.endswith("_test.py"):
            continue
        py_files.append(norm)

    if not py_files:
        return None
    preferred = next((p for p in py_files if PurePosixPath(p).stem.lower() in ("main", "app")
                      or PurePosixPath(p).stem.lower().startswith("backend")), py_files[0])
    return PurePosixPath(preferred).stem or None


def _imports_module(tree: ast.AST, module: str) -> bool:
    """True when the AST imports `module` (or a dotted package ending with `.{module}`)."""
    target = module.lower()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name.lower()
                if name == target or name.endswith(f".{target}"):
                    return True
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").lower()
            if mod == target or mod.endswith(f".{target}"):
                return True
    return False


def find_testclient_problems(code: str, context: Optional[Dict[str, Any]] = None) -> List[str]:
    """
    Rejects `TestClient("http://localhost:8000")` (a URL string instead of an ASGI app), and when
    a backend module is in context and the tests use TestClient / client HTTP calls, requires
    importing that backend module (`from <module> import app`).
    """
    tree = ast.parse(code)
    problems: List[str] = []
    uses_testclient = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = (
            node.func.id if isinstance(node.func, ast.Name)
            else node.func.attr if isinstance(node.func, ast.Attribute)
            else None
        )
        if func_name == "TestClient":
            uses_testclient = True
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                problems.append(
                    f"TestClient('{node.args[0].value}') geçersiz: URL yerine FastAPI uygulaması "
                    f"(client = TestClient(app)) geçilmelidir"
                )

    module = backend_module_name(context)
    if module and (uses_testclient or find_endpoint_calls(code)) and not _imports_module(tree, module):
        problems.append(
            f"Test dosyası backend modülünü ('{module}') içe aktarmıyor; "
            f"'from {module} import app' ve 'client = TestClient(app)' kullanın"
        )
    return problems


# Categories this agent does not write tests for but delivers with the specialist's prompt (S5-06)
DELEGATED_CATEGORIES = ("BACKEND", "FRONTEND", "DATABASE")


def task_category(task: Dict[str, Any]) -> str:
    """'BACKEND' for 'BACKEND', 'backend' or TaskCategory.BACKEND; '' when the task has none."""
    category = task.get("category")
    return str(getattr(category, "value", category) or "").strip().upper()


def _specialist_class(category: str):
    # Imported here: the specialist modules are only needed when a task is failed over to this agent
    if category == "BACKEND":
        from src.agents.backend_agent import BackendAgent
        return BackendAgent
    if category == "FRONTEND":
        from src.agents.frontend_agent import FrontendAgent
        return FrontendAgent
    from src.agents.database_agent import DatabaseAgent
    return DatabaseAgent


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", value or "").strip("_").lower()
    return slug or "generated"


class TestingAgent(BaseAgent):
    """Specialized Agent for Quality Assurance & Automated Testing."""

    __test__ = False  # not a test class, despite the name (keeps pytest collection quiet)

    def __init__(self, agent_id: str = None, name: str = "Automated Testing Agent", model_name: str = "deepseek-coder:6.7b",
                 use_ollama: Optional[bool] = None, ollama_host: Optional[str] = None, timeout: Optional[float] = None,
                 output_dir: Optional[str] = None, fallback_enabled: Optional[bool] = None,
                 llm_client: Optional[Callable[[str], str]] = None):
        profile = AgentCapabilityProfile(
            coding_score=85.0,
            reasoning_score=90.0,
            context_capacity=85.0,
            specialties=["testing", "pytest", "unit_testing", "integration_testing"]
        )
        super().__init__(agent_id=agent_id, name=name, model_name=model_name, capability_profile=profile)
        self.use_ollama = _env_flag("TESTING_AGENT_USE_OLLAMA", True) if use_ollama is None else use_ollama
        self.ollama_host = (ollama_host or os.getenv("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        self.timeout = float(timeout if timeout is not None else os.getenv("OLLAMA_TIMEOUT", "280"))  # 15 Dec: a longer test file took 158-181 s on the Testing PC
        self.output_dir = output_dir if output_dir is not None else (os.getenv("TESTING_AGENT_OUTPUT_DIR") or None)
        self.fallback_enabled = _env_flag("FALLBACK_ENABLED", True) if fallback_enabled is None else fallback_enabled
        try:
            self.max_validation_retries = max(0, int(os.getenv("TESTING_AGENT_VALIDATION_RETRIES", "1")))
        except ValueError:
            self.max_validation_retries = 1
        # Injectable for tests; defaults to a real HTTP call to Ollama
        self.llm_client = llm_client or self._call_ollama
        self._injected_llm_client = llm_client

    def _process(self, task: Dict[str, Any], logs: List[str]) -> Dict[str, Any]:
        category = task_category(task)
        if category in DELEGATED_CATEGORIES:
            return self._process_as_specialist(category, task, logs)
        filename = self._target_filename(task)
        if self.output_dir:
            # Fail before spending model time if the payload asks for an unsafe path
            resolve_safe_output_path(self.output_dir, filename)

        if not self.use_ollama:
            logs.append(f"[{self.name}] Ollama disabled (TESTING_AGENT_USE_OLLAMA=false); returning template suite.")
            return self._template_result(filename, generation_mode="template")

        endpoints = contract_endpoints(task.get("context_artifacts"))
        schemas = endpoint_body_schemas(task.get("context_artifacts")) if endpoints else {}
        prompt = self.build_prompt(task)
        total_attempts = 1 + self.max_validation_retries
        logs.append(f"[{self.name}] Sending test generation prompt to local Ollama model '{self.model_name}'...")
        for attempt in range(1, total_attempts + 1):
            try:
                raw = self.llm_client(prompt)
            except OllamaCallError as exc:
                if not self.fallback_enabled:
                    raise
                logs.append(f"[{self.name}] Ollama unavailable ({exc.error_type}): {exc}. Using labelled fallback template.")
                return self._template_result(filename, generation_mode="fallback", fallback_reason=exc.error_type)

            code = None
            try:
                code = extract_python_code(raw)
                code, imports_added = add_missing_imports(code)
                if imports_added:
                    logs.append(f"[{self.name}] Eksik içe aktarmalar eklendi: {', '.join(imports_added)}")
                code, imports_dropped = drop_unused_backend_imports(
                    code, backend_defined_names(task.get("context_artifacts")))
                if imports_dropped:
                    logs.append(f"[{self.name}] Kullanılmayan bozuk içe aktarma silindi: {'; '.join(imports_dropped)}")
                test_count, assertion_count = validate_test_code(
                    code, backend_defined_names(task.get("context_artifacts")))
                client_problems = find_testclient_problems(code, task.get("context_artifacts"))
                if client_problems:
                    raise ModelOutputError(
                        "Testler backend uygulamasını doğru içe aktarmıyor: " + "; ".join(client_problems))
                if endpoints:
                    off_contract = find_off_contract_calls(code, endpoints)
                    if off_contract:
                        raise ModelOutputError(
                            "Testler sözleşmede olmayan uç noktaları çağırıyor: " + ", ".join(off_contract))
                    # 11 Dec: a written specification defines its own error cases (400 for an empty title,
                    # 409 for a duplicate) that a valid-typed body can trigger; only the contract's own rules apply
                    wrong_expectations = [] if is_spec(task) else find_wrong_status_expectations(
                        code, schemas, auth=bool(auth_paths(endpoints)))
                    if wrong_expectations:
                        raise ModelOutputError(
                            "Testlerin durum kodu beklentisi sözleşmeye uymuyor: " + "; ".join(wrong_expectations))
                    auth_problems = find_auth_problems(code, endpoints, task_auth(task, endpoints))
                    if auth_problems:
                        raise ModelOutputError(
                            "Testler giriş akışına uymuyor (kayıt -> giriş -> Bearer token): " + "; ".join(auth_problems))
                    guesses = find_guesses(code, _status_assertions, task_auth(task, endpoints)["paths"])
                    if guesses and attempt == 1 < total_attempts:  # asked once more; its other tests still count
                        raise ModelOutputError("Testler tahmine dayanıyor: " + "; ".join(guesses))
            except ModelOutputError as exc:
                if attempt < total_attempts:
                    logs.append(f"[{self.name}] Test doğrulama hatası (deneme {attempt}/{total_attempts}): {exc} "
                                f"Düzeltilmiş testler yeniden isteniyor...")
                    prompt = self.build_retry_prompt(task, code or raw or "", str(exc))
                    continue
                raise
            break
        logs.append(f"[{self.name}] Model output validated: {test_count} test functions, {assertion_count} assertions"
                    + (f", all endpoint calls inside the shared contract ({len(endpoints)} endpoints)." if endpoints else "."))

        written_path = None
        if self.output_dir:
            target = resolve_safe_output_path(self.output_dir, filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(code + "\n", encoding="utf-8")
            written_path = str(target)
            logs.append(f"[{self.name}] Test file written to {written_path}")

        return {
            "files": [{"filename": filename, "content": code}],
            "test_files_generated": [filename],
            "test_function_count": test_count,
            "total_assertions": assertion_count,
            "model_used": self.model_name,
            "generation_mode": "ollama",
            "validation_retries": attempt - 1,
            "imports_added": imports_added,
            "contract_checked": bool(endpoints),
            "endpoints_called": sorted({f"{m} {p}" for m, p in find_endpoint_calls(code)}),
            "written_path": written_path,
            "status": "TEST_SUITE_GENERATED"
        }

    def _process_as_specialist(self, category: str, task: Dict[str, Any], logs: List[str]) -> Dict[str, Any]:
        """
        S5-06 (İrem's proposal, book club run): a BACKEND / FRONTEND / DATABASE task that was failed over to
        this agent gets that category's deliverable, not a test file. The specialist agent's prompt and
        validation run on this agent's model (and its injected client in tests); the files carry
        delegated_from so the run report shows who really wrote them.
        """
        specialist_cls = _specialist_class(category)
        specialist = specialist_cls(
            name=self.name,
            model_name=self.model_name,
            use_ollama=self.use_ollama,
            ollama_host=self.ollama_host,
            timeout=self.timeout,
            fallback_enabled=self.fallback_enabled,
            # an injected client (tests, benchmark) is reused; otherwise the specialist calls Ollama itself
            # with its own limits (a backend needs more output tokens than a test file)
            llm_client=self._injected_llm_client,
            **({"output_dir": ""} if category == "BACKEND" else {}),
        )
        logs.append(f"[{self.name}] '{task.get('task_id')}' bir {category} görevi: test yerine "
                    f"{specialist_cls.__name__} istemiyle {category.lower()} çıktısı üretiliyor ({self.model_name}).")
        result = specialist._process(task, logs)
        result["delegated_from"] = "TestingAgent"
        result["task_category"] = category
        return result

    def build_prompt(self, task: Dict[str, Any]) -> str:
        context = task.get("context_artifacts") or {}
        context_text = json.dumps(context, ensure_ascii=False, indent=2)[:6000] if context else "(yok)"
        module = backend_module_name(context)
        if module:
            import_rule = (
                f"- Import the FastAPI app from `{module}` and create an in-process TestClient "
                f"(NEVER pass a URL like TestClient(\"http://localhost:8000\")):\n"
                f"    from fastapi.testclient import TestClient\n"
                f"    from {module} import app\n"
                f"    client = TestClient(app)\n"
                f"- Import ONLY `app` from `{module}`. Helpers such as auth_headers do not exist there: define them\n"
                f"  in this test file (an import of a missing name stops the whole file with ImportError).\n"
            )
        else:
            import_rule = (
                "- If testing a FastAPI app, import `app` from the backend file (`from <backend_module> import app`) "
                "and use `client = TestClient(app)` (NEVER pass a URL string like `TestClient(\"http://localhost:8000\")`).\n"
            )
        return (
            "You are a senior QA engineer. Write a single self-contained Python pytest test file.\n"
            "Rules:\n"
            "- Reply with exactly one ```python code block and nothing else.\n"
            "- Define at least three test functions whose names start with test_; give each a different name\n"
            "  (a second def with the same name replaces the first, which then never runs).\n"
            "- Import every module you use at the top of the file (e.g. `import uuid` before uuid.uuid4()).\n"
            f"{import_rule}"
            "- Use plain assert statements; mock any network, database or file system access.\n"
            "- Cover the normal case, an invalid input case and an edge case.\n\n"
            f"Task title: {task.get('title', '')}\n"
            f"Task description: {task.get('description', '')}\n"
            f"Context artifacts from upstream agents:\n{context_text}\n"
            f"{self._contract_rules(task)}"
        )

    @staticmethod
    def _contract_rules(task: Dict[str, Any]) -> str:
        endpoints = contract_endpoints(task.get("context_artifacts"))
        if not endpoints:
            return ""
        schemas = endpoint_body_schemas(task.get("context_artifacts"))
        contract = (task.get("context_artifacts") or {}).get("shared_contract")
        contract = contract if isinstance(contract, dict) else {}
        stated = {}
        if is_spec(task):  # 12 Dec: the model guessed 204 for a delete and {"books": [...]} for a plain list
            for ep in ((task.get("context_artifacts") or {}).get("shared_contract") or {}).get("endpoints") or []:
                if isinstance(ep, dict):
                    stated[(str(ep.get("method") or "").upper(), str(ep.get("path") or "").strip())] = _stated_answer(ep)
        lines = []
        for m, p in endpoints:
            schema = schemas.get((m, p))
            if schema:
                example = example_body(contract, m, p, {f: schema["fields"].get(f, "any") for f in schema["fields"]
                                                       if f in schema["required"] or f != "id"}, sample_value)
                lines.append(f"  - {m} {p}  valid body: json={json.dumps(example, ensure_ascii=False)}{stated.get((m, p), '')}")
            else:
                lines.append(f"  - {m} {p}{stated.get((m, p), '')}")
        rules = (
            "\nAPI CONTRACT — the tests may call ONLY these endpoints (plus GET /health), with exactly this\n"
            "method and path; replace {param} parts with an id created earlier in the same test:\n"
            + "\n".join(lines) + "\n"
            "Do not invent other paths, versions (/api/v1/...) or methods.\n"
        )
        auth = task_auth(task, endpoints)
        paths = auth["paths"]
        unique = sign_up = token = ""
        domain = {k: s for k, s in schemas.items() if not (paths and _is_auth_or_public(k[1], paths))}
        if schemas and is_spec(task):
            rules += (
                "STATUS CODES AND BODIES: follow the API SPECIFICATION in the task description exactly - the\n"
                "success status it gives (e.g. 201 on create; where it gives none, the status in (200, 201, 204)\n"
                "written above: never guess one), each error case it lists with its status and\n"
                "error body, and the response shape of lists (e.g. data['books'] and data['count']).\n"
                "Use a unique value (uuid) in each created record so a duplicate check does not fail other tests.\n"
                "Each test creates the records it checks itself (e.g. add 3 records before expecting a list of 3);\n"
                "never rely on records another test made, and compare error messages exactly as the document writes them.\n"
            )
        elif schemas:
            rules += (
                "STATUS CODES:\n"
                "- A valid request sends EVERY field of the valid body above with the same value types;\n"
                "  assert r.status_code in (200, 201).\n"
            )
            if any(s["required"] for s in domain.values()) or not domain:
                rules += (
                    "- The only invalid request the contract defines is a body that LEAVES OUT a required field\n"
                    "  (or sends a text where a number is expected); FastAPI answers it with 422:\n"
                    "  assert r.status_code == 422.\n"
                )
            else:
                rules += (
                    "- Every body field of these endpoints is optional: leaving a field out still answers 200.\n"
                    "  The only body that answers 422 is a text where a number is expected.\n"
                )
            rules += (
                "- Never expect 400/422 for empty strings, negative numbers, past dates or unknown ids:\n"
                "  the contract does not forbid them, so the backend answers 200.\n"
            )
        if paths:
            register_path, login_path = paths
            identity, secret = auth["identity"], auth["password"]
            unique = "'user_' + uuid.uuid4().hex[:8]" + (" + '@example.com'" if "mail" in identity or "posta" in identity else "")
            sign_up = ", ".join(x for x in (f"'{identity}': {identity}", f"'{secret}': 'secret123'",
                                            sign_up_fields(contract, auth, sample_value)) if x)
            # 12 Dec: the document's own answer ({"accessToken": ...}, {"data": {"token": ...}})
            token = "".join(f"[{x!r}]" for x in auth.get("token") or [])
            token = f"data{token}" if token else "(data.get('token') or data.get('access_token'))"
            shared = (task.get("context_artifacts") or {}).get("shared_contract")
            roles = (shared.get("roles") if isinstance(shared, dict) else None) or {}
            rules += (
                "AUTH — this API needs a logged-in user. Every endpoint except "
                f"{register_path}, {login_path} and /health answers 401 without a token.\n"
                "Put this helper at the top of the file and call it in every test that uses those endpoints:\n"
                "    import uuid\n"
                "    def auth_headers():\n"
                f"        {identity} = {unique}  # a new user per test: a second sign-up answers 409\n"
                f"        r = client.post('{register_path}', json={{{sign_up}}})\n"
                f"        assert r.status_code in (200, 201)  # sign-up answers {auth['status']}\n"
                f"        data = client.post('{login_path}', json={{'{identity}': {identity}, '{secret}': 'secret123'}}).json()\n"
                f"        return {{'Authorization': 'Bearer ' + {token}}}\n"
                "- Send headers=headers (headers = auth_headers()) on EVERY other request.\n"
                "- The only auth error test: the same request without headers answers 401.\n"
            )
            if roles.get("only") and roles.get("assign") != "sent":  # 12 Dec: "only admins can add books"
                chief = ("ADMIN = auth_headers()  # the first user who signs up is the " + roles["name"] if roles["assign"] == "first" else
                         f"ADMIN = {{'Authorization': 'Bearer ' + client.post('{login_path}', json={{'{identity}': '{roles['seed']['identity']}', "
                         f"'{secret}': '{roles['seed']['password']}'}}).json(){token[4:] if token.startswith('data[') else '[' + repr('token') + ']'}}}")
                rules += ("ROLES — right after the helper, outside every test, write:\n"
                          f"    {chief}\n"
                          "- Send headers=ADMIN (not auth_headers()) to: " + ", ".join(f"{x['method']} {x['path']}" for x in roles["only"])
                          + f". Any other user gets {roles['status']} there.\n")
            rules += LOGIN_RULE.format(identity=identity, password=secret)
        return rules + RULES + example_tests(contract, lambda m, p: (schemas.get((m, p)) or {}).get("fields"), sample_value, auth,
                                             unique, sign_up, token)

    def build_retry_prompt(self, task: Dict[str, Any], previous_output: str, error: str) -> str:
        """Follow-up prompt asking the model to fix a rejected reply (e.g. calls outside the contract)."""
        snippet = (previous_output or "").strip()[:2500]
        return (
            f"{self.build_prompt(task)}\n"
            "IMPORTANT — your previous reply was REJECTED:\n"
            f"- Reason: {error}\n"
            "- Rewrite the complete test file inside exactly one ```python block, fixing this.\n"
            f"Previous rejected output:\n```python\n{snippet}\n```\n"
        )

    def _target_filename(self, task: Dict[str, Any]) -> str:
        context = task.get("context_artifacts") or {}
        requested = task.get("output_filename") or context.get("output_filename")
        if requested:
            return str(requested)
        return f"test_{_safe_slug(task.get('task_id', 'generated'))}.py"

    def _template_result(self, filename: str, generation_mode: str, fallback_reason: Optional[str] = None) -> Dict[str, Any]:
        result = {
            "test_files_generated": [filename],
            "total_assertions": 0,
            "model_used": None,
            "generation_mode": generation_mode,
            "status": "TEST_SUITE_TEMPLATE" if generation_mode == "template" else "TEST_SUITE_FALLBACK"
        }
        if fallback_reason:
            result["fallback_reason"] = fallback_reason
        return result

    def _call_ollama(self, prompt: str) -> str:
        """POSTs the prompt to Ollama /api/generate and returns the 'response' text."""
        # 12 Dec: Ollama reads 4096 tokens unless told otherwise and drops the start of a longer prompt (the rules,
        # the document); a test file for a document with many endpoints was cut at 1024 tokens
        num_predict = 1800
        num_ctx = 4096 if len(prompt) / 3 + num_predict <= 4096 else 8192
        body = json.dumps({
            "model": self.model_name,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.1, "seed": 42, "num_predict": num_predict, "num_ctx": num_ctx}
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

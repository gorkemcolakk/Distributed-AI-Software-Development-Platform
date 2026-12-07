"""
S5-06 (Berat İnan), event run findings for validate_test_code:
1. 'from backend_task_be_1 import app, auth_headers' -> ImportError, 8 tests never ran: every name imported
   from the backend must be defined there, otherwise the model is asked again.
2. test_cancel_attendance was defined twice, so one never ran: two test_ functions with the same name
   are rejected.

The backend is the Master's real skeleton (src/master/scaffold.py) for an event contract, with the stubs
filled the way the Backend agent does; the agent sees its first 1500 characters, like in a run. No Ollama.
"""

import importlib.util
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.testing_agent import (
    ModelOutputError,
    TestingAgent,
    backend_defined_names,
    find_duplicate_tests,
    top_level_names,
    validate_test_code,
)
from src.master import generated_tests, scaffold

CONTRACT = {
    "entities": [{"name": "Event", "table": "events", "fields": [
        {"name": "title", "type": "text"}, {"name": "capacity", "type": "integer"}]}],
    "endpoints": [
        {"method": "POST", "path": "/register", "request": ["username", "password"], "response": "User"},
        {"method": "POST", "path": "/login", "request": ["username", "password"], "response": "token"},
        {"method": "POST", "path": "/events", "request": ["title", "capacity"], "response": "Event"},
        {"method": "GET", "path": "/events", "request": [], "response": "list of Event"},
    ],
}


def filled_backend() -> str:
    code = scaffold.backend_skeleton(CONTRACT)
    stub = '    raise HTTPException(501, "not implemented")'
    bodies = {
        "# TODO: POST /events": "    current_user(authorization)\n    return insert('events', body.model_dump())",
        "# TODO: GET /events": "    current_user(authorization)\n    return query('SELECT * FROM events')",
    }
    for todo, body in bodies.items():
        pattern = re.compile(r"(    " + re.escape(todo) + r"(?: -> [^\n]*)?\n)" + re.escape(stub))
        code = pattern.sub(lambda m: m.group(1) + body, code, count=1)
    assert "501" not in code.split("# ---- endpoints")[1]
    return code


BACKEND = filled_backend()
MODULE = "backend_task_be_1"
CONTEXT = {"shared_contract": CONTRACT,
           "code_under_test": {f"backend/{MODULE}.py": BACKEND[:1500] + "\n# ... (truncated)"}}
TASK = {"task_id": "task-qa-events", "title": "API tests", "description": "Test the event API.",
        "category": "TESTING", "context_artifacts": CONTEXT}

HELPER = '''
def auth_headers():
    username = "user_" + uuid.uuid4().hex[:8]
    assert client.post("/register", json={"username": username, "password": "pw"}).status_code in (200, 201)
    data = client.post("/login", json={"username": username, "password": "pw"}).json()
    return {"Authorization": "Bearer " + data["token"]}
'''

# Like the event run: a helper imported from the backend, and one test name defined twice
WRONG_IMPORT = f'''
import uuid
from fastapi.testclient import TestClient
from {MODULE} import app, auth_headers

client = TestClient(app)

def test_create_event():
    r = client.post("/events", json={{"title": "Party", "capacity": 10}}, headers=auth_headers())
    assert r.status_code in (200, 201)

def test_list_events():
    assert client.get("/events", headers=auth_headers()).status_code == 200

def test_events_need_a_token():
    assert client.get("/events").status_code == 401
'''

DUPLICATE = f'''
import uuid
from fastapi.testclient import TestClient
from {MODULE} import app

client = TestClient(app)
{HELPER}
def test_create_event():
    r = client.post("/events", json={{"title": "Party", "capacity": 10}}, headers=auth_headers())
    assert r.status_code in (200, 201)

def test_list_events():
    assert client.get("/events", headers=auth_headers()).status_code == 200

def test_list_events():
    assert client.get("/events").status_code == 401
'''

FIXED = f'''
import uuid
from fastapi.testclient import TestClient
from {MODULE} import app

client = TestClient(app)
{HELPER}
def test_create_event():
    r = client.post("/events", json={{"title": "Party", "capacity": 10}}, headers=auth_headers())
    assert r.status_code in (200, 201)

def test_list_events():
    headers = auth_headers()
    client.post("/events", json={{"title": "Talk", "capacity": 5}}, headers=headers)
    assert len(client.get("/events", headers=headers).json()) >= 1

def test_events_need_a_token():
    assert client.get("/events").status_code == 401
'''


def scripted(*replies):
    calls = []

    def client(prompt):
        calls.append(prompt)
        return "```python\n" + replies[min(len(calls), len(replies)) - 1] + "\n```"

    client.calls = calls
    return client


class TestBackendNames(unittest.TestCase):

    def test_top_level_names_cover_defs_classes_assignments_and_imports(self):
        names = top_level_names("import os, json as j\nfrom x import (a, b as c)\napp = 1\nX: int = 2\n"
                                "def f():\n    inner = 3\nclass K:\n    pass\nasync def g(): pass\n")
        self.assertTrue({"os", "j", "a", "c", "app", "X", "f", "K", "g"} <= names)
        self.assertNotIn("inner", names)

    def test_skeleton_names_are_found_beyond_the_excerpt(self):
        names = backend_defined_names(CONTEXT)[MODULE]
        for name in ("app", "insert", "query", "current_user", "register", "login", "post_events"):
            self.assertIn(name, names)
        self.assertNotIn("auth_headers", names)

    def test_other_cut_files_are_not_judged(self):
        context = {"code_under_test": {"backend/api.py": "from fastapi import FastAPI\napp = FastAPI()\n"
                                                         "# ... (truncated)"}}
        self.assertIsNone(backend_defined_names(context)["api"])

    def test_complete_file_is_judged(self):
        context = {"code_under_test": {"main.py": "from fastapi import FastAPI\napp = FastAPI()\n"}}
        self.assertEqual(backend_defined_names(context)["main"], {"FastAPI", "app"})


class TestValidateTestCode(unittest.TestCase):

    def test_helper_imported_from_backend_is_rejected(self):
        with self.assertRaises(ModelOutputError) as ctx:
            validate_test_code(WRONG_IMPORT, backend_defined_names(CONTEXT))
        self.assertIn("auth_headers", str(ctx.exception))
        self.assertIn(f"'{MODULE}' içinde yok", str(ctx.exception))

    def test_same_test_name_twice_is_rejected(self):
        with self.assertRaises(ModelOutputError) as ctx:
            validate_test_code(DUPLICATE)
        self.assertIn("test_list_events (2 kez)", str(ctx.exception))

    def test_duplicates_inside_a_class_and_helpers_are_handled(self):
        import ast
        code = ("class TestA:\n    def test_x(self):\n        pass\n    def test_x(self):\n        pass\n"
                "class TestB:\n    def test_x(self):\n        pass\n"
                "def helper():\n    pass\ndef helper():\n    pass\n")
        self.assertEqual(find_duplicate_tests(ast.parse(code)), ["TestA.test_x (2 kez)"])

    def test_fixed_file_is_accepted(self):
        self.assertEqual(validate_test_code(FIXED, backend_defined_names(CONTEXT)), (3, 3 + 1))

    def test_without_backend_names_imports_are_not_judged(self):
        self.assertEqual(validate_test_code(WRONG_IMPORT)[0], 3)


class TestAgentRetries(unittest.TestCase):

    def test_prompt_says_import_only_app_and_unique_names(self):
        prompt = TestingAgent(use_ollama=True, llm_client=scripted(FIXED)).build_prompt(TASK)
        self.assertIn(f"Import ONLY `app` from `{MODULE}`", prompt)
        self.assertIn("give each a different name", prompt)

    def test_import_error_reply_is_retried_then_accepted(self):
        client = scripted(WRONG_IMPORT, FIXED)
        result = TestingAgent(use_ollama=True, llm_client=client).execute_task(TASK)
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        self.assertEqual(result.output_artifacts["validation_retries"], 1)
        self.assertIn("auth_headers", client.calls[1])

    def test_duplicate_reply_is_retried_then_accepted(self):
        client = scripted(DUPLICATE, FIXED)
        result = TestingAgent(use_ollama=True, llm_client=client).execute_task(TASK)
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        self.assertIn("test_list_events (2 kez)", client.calls[1])


@unittest.skipUnless(importlib.util.find_spec("pytest"), "pytest is needed to run generated tests")
class TestEndToEnd(unittest.TestCase):
    """What the event run saw: the import error stops every test, the duplicate hides one."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="s5-06-import-")
        self.ws = Path(self.tmp)
        (self.ws / f"{MODULE}.py").write_text(BACKEND, encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tests(self, code):
        (self.ws / "test_api.py").write_text(code, encoding="utf-8")
        return generated_tests.run_generated_tests(self.ws)

    def test_import_error_runs_no_test(self):
        result = self.run_tests(WRONG_IMPORT)
        self.assertEqual(result["passed"], 0)
        self.assertGreaterEqual(result["errors"], 1)

    def test_duplicate_name_runs_only_one_of_them(self):
        result = self.run_tests(DUPLICATE)
        self.assertEqual(result["total"], 2)  # 3 defs, 2 collected

    def test_fixed_file_runs_and_passes_all(self):
        result = self.run_tests(FIXED)
        self.assertEqual(result["status"], "PASSED", result.get("cases"))
        self.assertEqual(result["total"], 3)


if __name__ == "__main__":
    unittest.main()

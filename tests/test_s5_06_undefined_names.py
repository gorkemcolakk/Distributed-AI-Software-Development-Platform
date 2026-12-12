"""
S5-06 (Berat İnan), meeting room run-670c8f37: the generated tests used uuid.uuid4() without `import uuid`,
so 0/3 passed with NameError.

Now a name that is used but never bound in the test file is either a missing standard import, which the
agent adds without another model call, or the file is rejected by validate_test_code and the model is
asked again. The backend is the Master's real skeleton (src/master/scaffold.py) for a meeting room
contract. No Ollama.
"""

import ast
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
    add_missing_imports,
    find_undefined_names,
    validate_test_code,
)
from src.master import generated_tests, scaffold

CONTRACT = {
    "entities": [{"name": "Room", "table": "rooms", "fields": [
        {"name": "name", "type": "text"}, {"name": "seats", "type": "integer"}]}],
    "endpoints": [
        {"method": "POST", "path": "/register", "request": ["username", "password"], "response": "User"},
        {"method": "POST", "path": "/login", "request": ["username", "password"], "response": "token"},
        {"method": "POST", "path": "/rooms", "request": ["name", "seats"], "response": "Room"},
        {"method": "GET", "path": "/rooms", "request": [], "response": "list of Room"},
    ],
}


def filled_backend() -> str:
    code = scaffold.backend_skeleton(CONTRACT)
    stub = '    raise HTTPException(501, "not implemented")'
    bodies = {
        "# TODO: POST /rooms": "    current_user(authorization)\n    return insert('rooms', body.model_dump())",
        "# TODO: GET /rooms": "    current_user(authorization)\n    return query('SELECT * FROM rooms')",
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
TASK = {"task_id": "task-qa-rooms", "title": "API tests", "description": "Test the meeting room API.",
        "category": "TESTING", "context_artifacts": CONTEXT}

# Like run-670c8f37: uuid is used in the helper, but never imported
NO_UUID_IMPORT = f'''from fastapi.testclient import TestClient
from {MODULE} import app

client = TestClient(app)


def auth_headers():
    username = "user_" + uuid.uuid4().hex[:8]
    assert client.post("/register", json={{"username": username, "password": "pw"}}).status_code in (200, 201)
    data = client.post("/login", json={{"username": username, "password": "pw"}}).json()
    return {{"Authorization": "Bearer " + data["token"]}}


def test_create_room():
    r = client.post("/rooms", json={{"name": "Blue", "seats": 8}}, headers=auth_headers())
    assert r.status_code in (200, 201)


def test_list_rooms():
    headers = auth_headers()
    client.post("/rooms", json={{"name": "Red", "seats": 4}}, headers=headers)
    assert len(client.get("/rooms", headers=headers).json()) >= 1


def test_rooms_need_a_token():
    assert client.get("/rooms").status_code == 401
'''

# A helper that is called but never written: no import can fix it
UNDEFINED_HELPER = f'''import uuid
from fastapi.testclient import TestClient
from {MODULE} import app

client = TestClient(app)


def test_create_room():
    r = client.post("/rooms", json={{"name": "Blue", "seats": 8}}, headers=make_auth_headers())
    assert r.status_code in (200, 201)


def test_list_rooms():
    assert client.get("/rooms", headers=make_auth_headers()).status_code == 200


def test_rooms_need_a_token():
    assert client.get("/rooms").status_code == 401
'''


def scripted(*replies):
    calls = []

    def client(prompt):
        calls.append(prompt)
        return "```python\n" + replies[min(len(calls), len(replies)) - 1] + "\n```"

    client.calls = calls
    return client


class TestFindUndefinedNames(unittest.TestCase):

    def test_the_run_670c8f37_file(self):
        self.assertEqual(find_undefined_names(ast.parse(NO_UUID_IMPORT)), ["uuid"])

    def test_bound_names_are_not_reported(self):
        code = ("import json as j\nfrom os import path\nX = 1\n"
                "def f(a, *args, b=2, **kw):\n    for i in range(a):\n        pass\n"
                "    with open('x') as fh:\n        pass\n"
                "    try:\n        pass\n    except ValueError as err:\n        print(err)\n"
                "    total = [k for k in kw]\n    return j, path, X, i, fh, args, b, total, len\n"
                "class K:\n    pass\nlambda q: q\n")
        self.assertEqual(find_undefined_names(ast.parse(code)), [])

    def test_star_import_reports_nothing(self):
        self.assertEqual(find_undefined_names(ast.parse("from x import *\nprint(anything)\n")), [])

    def test_first_use_order(self):
        self.assertEqual(find_undefined_names(ast.parse("a = b + c\nd = c + e\n")), ["b", "c", "e"])


class TestAddMissingImports(unittest.TestCase):

    def test_uuid_is_added_and_the_file_validates(self):
        fixed, added = add_missing_imports(NO_UUID_IMPORT)
        self.assertEqual(added, ["import uuid"])
        self.assertTrue(fixed.startswith("import uuid\n"))
        self.assertEqual(validate_test_code(fixed)[0], 3)

    def test_imports_go_after_docstring_and_future(self):
        code = '"""doc"""\nfrom __future__ import annotations\n\ndef test_x():\n    assert json.dumps(1)\n'
        fixed, added = add_missing_imports(code)
        self.assertEqual(added, ["import json"])
        self.assertEqual(fixed.splitlines()[:3], ['"""doc"""', "from __future__ import annotations", "import json"])
        self.assertEqual(find_undefined_names(ast.parse(fixed)), [])

    def test_datetime_class_or_module(self):
        self.assertEqual(add_missing_imports("def test_x():\n    assert datetime.now()\n")[1],
                         ["from datetime import datetime"])
        self.assertEqual(add_missing_imports("def test_x():\n    assert datetime.date.today()\n")[1],
                         ["import datetime"])

    def test_several_known_names(self):
        code = "def test_x():\n    c = TestClient(app)\n    with pytest.raises(KeyError):\n        {}['a']\n"
        _, added = add_missing_imports(code)
        self.assertEqual(added, ["from fastapi.testclient import TestClient", "import pytest"])

    def test_unknown_names_and_broken_code_are_left_alone(self):
        self.assertEqual(add_missing_imports(UNDEFINED_HELPER), (UNDEFINED_HELPER, []))
        self.assertEqual(add_missing_imports("def broken(:\n"), ("def broken(:\n", []))


class TestValidateRejectsUndefined(unittest.TestCase):

    def test_missing_import_without_fix_is_rejected(self):
        with self.assertRaises(ModelOutputError) as ctx:
            validate_test_code(NO_UUID_IMPORT)
        self.assertIn("uuid", str(ctx.exception))
        self.assertIn("NameError", str(ctx.exception))

    def test_undefined_helper_is_rejected(self):
        with self.assertRaises(ModelOutputError) as ctx:
            validate_test_code(UNDEFINED_HELPER)
        self.assertIn("make_auth_headers", str(ctx.exception))


class TestAgent(unittest.TestCase):

    def test_missing_uuid_is_fixed_without_a_second_call(self):
        client = scripted(NO_UUID_IMPORT)
        result = TestingAgent(use_ollama=True, llm_client=client).execute_task(TASK)
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        self.assertEqual(len(client.calls), 1)
        art = result.output_artifacts
        self.assertEqual(art["imports_added"], ["import uuid"])
        self.assertEqual(art["validation_retries"], 0)
        self.assertTrue(art["files"][0]["content"].startswith("import uuid\n"))

    def test_undefined_helper_is_retried(self):
        client = scripted(UNDEFINED_HELPER, NO_UUID_IMPORT)
        result = TestingAgent(use_ollama=True, llm_client=client).execute_task(TASK)
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        self.assertEqual(result.output_artifacts["validation_retries"], 1)
        self.assertIn("make_auth_headers", client.calls[1])

    def test_prompt_asks_for_imports(self):
        prompt = TestingAgent(use_ollama=True, llm_client=scripted(NO_UUID_IMPORT)).build_prompt(TASK)
        self.assertIn("Import every module you use", prompt)


@unittest.skipUnless(importlib.util.find_spec("pytest"), "pytest is needed to run generated tests")
class TestEndToEnd(unittest.TestCase):
    """run-670c8f37: without the import the tests that use uuid fail with NameError; with it all pass."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="s5-06-names-")
        self.ws = Path(self.tmp)
        (self.ws / f"{MODULE}.py").write_text(BACKEND, encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tests(self, code):
        (self.ws / "test_api.py").write_text(code, encoding="utf-8")
        return generated_tests.run_generated_tests(self.ws)

    def test_without_import_the_uuid_tests_fail_with_name_error(self):
        result = self.run_tests(NO_UUID_IMPORT)
        self.assertEqual((result["passed"], result["total"]), (1, 3))  # only the no-token test does not call uuid
        self.assertTrue(any("NameError" in (c.get("message") or "") for c in result["cases"]))

    def test_with_the_added_import_all_pass(self):
        fixed, _ = add_missing_imports(NO_UUID_IMPORT)
        result = self.run_tests(fixed)
        self.assertEqual(result["status"], "PASSED", result.get("cases"))
        self.assertEqual(result["total"], 3)


if __name__ == "__main__":
    unittest.main()

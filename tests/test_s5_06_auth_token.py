"""
S5-06 (Berat İnan), 3 Dec finding: the Testing agent must call protected endpoints with a token
(register -> login -> Authorization: Bearer). In the recipe run 1/6 and in the event run 1/7 generated
tests passed: they called the endpoints without logging in (401), expected 200 from sign-up (201),
reused one username (409) and expected 422 for a missing field of the skeleton's optional body (200).

The backend here is the Master's real skeleton (src/master/scaffold.py) for a recipe contract, with the
stubs filled the way the Backend agent does (current_user on every endpoint). No Ollama.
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
    TestingAgent,
    auth_paths,
    contract_endpoints,
    endpoint_body_schemas,
    find_auth_problems,
    find_wrong_status_expectations,
)
from src.master import generated_tests, scaffold

CONTRACT = {
    "entities": [{"name": "Recipe", "table": "recipes", "fields": [
        {"name": "title", "type": "text"}, {"name": "minutes", "type": "integer"},
        {"name": "ingredients", "type": "text"}]}],
    "endpoints": [
        {"method": "POST", "path": "/register", "request": ["username", "password"], "response": "User"},
        {"method": "POST", "path": "/login", "request": ["username", "password"], "response": "token"},
        {"method": "POST", "path": "/recipes", "request": ["title", "minutes", "ingredients"], "response": "Recipe"},
        {"method": "GET", "path": "/recipes", "request": [], "response": "list of Recipe"},
        {"method": "GET", "path": "/recipes/{recipe_id}", "request": [], "response": "Recipe"},
    ],
}


def filled_backend() -> str:
    """The skeleton with its stubs filled like the Backend agent does: every endpoint needs a user."""
    code = scaffold.backend_skeleton(CONTRACT)
    stub = '    raise HTTPException(501, "not implemented")'
    bodies = {
        "# TODO: POST /recipes": ("    current_user(authorization)\n"
                                  "    return insert('recipes', body.model_dump())"),
        "# TODO: GET /recipes/{recipe_id}": ("    current_user(authorization)\n"
                                             "    rows = query('SELECT * FROM recipes WHERE id = ?', (recipe_id,))\n"
                                             "    if not rows:\n"
                                             "        raise HTTPException(404, 'tarif yok')\n"
                                             "    return rows[0]"),
        "# TODO: GET /recipes": ("    current_user(authorization)\n"
                                 "    return query('SELECT * FROM recipes')"),
    }
    for todo, body in bodies.items():
        # the TODO line ends with the contract's response type (" -> Recipe"); match the whole line
        pattern = re.compile(r"(    " + re.escape(todo) + r"(?: -> [^\n]*)?\n)" + re.escape(stub))
        code = pattern.sub(lambda m: m.group(1) + body, code, count=1)
    assert "501" not in code.split("# ---- endpoints")[1]
    return code


BACKEND = filled_backend()
# What the orchestrator sends: the first 1500 characters (only the plumbing of the skeleton)
CONTEXT = {"shared_contract": CONTRACT, "code_under_test": {"backend/main.py": BACKEND[:1500] + "\n# ... (truncated)"}}
TASK = {"task_id": "task-qa-recipes", "title": "API tests", "description": "Test the recipe API.",
        "category": "TESTING", "context_artifacts": CONTEXT}

# Like the 3 Dec run: no login, sign-up == 200, one username for two tests, 422 for a missing optional field
WRONG = '''
from fastapi.testclient import TestClient
from main import app

client = TestClient(app)

def test_register():
    r = client.post("/register", json={"username": "chef", "password": "pw"})
    assert r.status_code == 200

def test_login():
    client.post("/register", json={"username": "chef", "password": "pw"})
    r = client.post("/login", json={"username": "chef", "password": "pw"})
    assert r.status_code == 200

def test_create_recipe():
    r = client.post("/recipes", json={"title": "Soup", "minutes": 20, "ingredients": "water"})
    assert r.status_code in (200, 201)

def test_list_recipes():
    assert client.get("/recipes").status_code == 200

def test_get_recipe():
    rid = client.post("/recipes", json={"title": "Tea", "minutes": 5, "ingredients": "tea"}).json()["id"]
    assert client.get(f"/recipes/{rid}").status_code == 200

def test_invalid_recipe():
    r = client.post("/recipes", json={"title": "No minutes"})
    assert r.status_code == 422
'''

FIXED = '''
import uuid
from fastapi.testclient import TestClient
from main import app

client = TestClient(app)

def auth_headers():
    username = "user_" + uuid.uuid4().hex[:8]
    r = client.post("/register", json={"username": username, "password": "secret123"})
    assert r.status_code in (200, 201)
    data = client.post("/login", json={"username": username, "password": "secret123"}).json()
    return {"Authorization": "Bearer " + (data.get("token") or data.get("access_token"))}

def test_register_and_login():
    username = "user_" + uuid.uuid4().hex[:8]
    assert client.post("/register", json={"username": username, "password": "pw"}).status_code in (200, 201)
    r = client.post("/login", json={"username": username, "password": "pw"})
    assert r.status_code == 200 and r.json()["token"]

def test_create_and_get_recipe():
    headers = auth_headers()
    r = client.post("/recipes", json={"title": "Soup", "minutes": 20, "ingredients": "water"}, headers=headers)
    assert r.status_code in (200, 201)
    rid = r.json()["id"]
    assert client.get(f"/recipes/{rid}", headers=headers).json()["title"] == "Soup"

def test_list_recipes():
    headers = auth_headers()
    client.post("/recipes", json={"title": "Tea", "minutes": 5, "ingredients": "tea"}, headers=headers)
    r = client.get("/recipes", headers=headers)
    assert r.status_code == 200 and len(r.json()) >= 1

def test_recipes_need_a_token():
    assert client.get("/recipes").status_code == 401

def test_wrong_type_is_422():
    r = client.post("/recipes", json={"title": "X", "minutes": "abc", "ingredients": "y"}, headers=auth_headers())
    assert r.status_code == 422
'''


def scripted(*replies):
    calls = []

    def client(prompt):
        calls.append(prompt)
        return "```python\n" + replies[min(len(calls), len(replies)) - 1] + "\n```"

    client.calls = calls
    return client


class TestAuthDetection(unittest.TestCase):

    def test_auth_paths_from_contract(self):
        self.assertEqual(auth_paths(contract_endpoints({"shared_contract": CONTRACT})), ("/register", "/login"))
        self.assertIsNone(auth_paths([("POST", "/books"), ("GET", "/books")]))

    def test_skeleton_bodies_are_optional_even_beyond_the_excerpt(self):
        schemas = endpoint_body_schemas(CONTEXT)
        self.assertEqual(schemas[("POST", "/recipes")]["required"], [])
        self.assertEqual(schemas[("POST", "/recipes")]["fields"]["minutes"], "number")
        self.assertEqual(schemas[("POST", "/register")]["required"], ["username", "password"])


class TestAuthValidation(unittest.TestCase):

    def setUp(self):
        self.endpoints = contract_endpoints(CONTEXT)

    def test_the_3_december_tests_are_rejected(self):
        problems = " | ".join(find_auth_problems(WRONG, self.endpoints))
        self.assertIn("test_create_recipe: POST /recipes token olmadan", problems)
        self.assertIn("test_list_recipes: GET /recipes token olmadan", problems)
        self.assertIn("test_register: POST /register 201 döner", problems)
        self.assertIn("'chef' kullanıcı adı birden fazla testte", problems)
        wrong = find_wrong_status_expectations(WRONG, endpoint_body_schemas(CONTEXT), auth=True)
        self.assertEqual(len(wrong), 1)
        self.assertIn("test_invalid_recipe", wrong[0])
        self.assertIn("tüm alanlar opsiyonel", wrong[0])

    def test_fixed_tests_are_accepted(self):
        self.assertEqual(find_auth_problems(FIXED, self.endpoints), [])
        self.assertEqual(find_wrong_status_expectations(FIXED, endpoint_body_schemas(CONTEXT), auth=True), [])

    def test_token_without_login_and_login_without_register(self):
        no_login = 'def test_x():\n    assert client.get("/recipes", headers={"Authorization": "Bearer x"}).status_code == 200\n'
        self.assertIn("hiçbir test giriş yapmıyor", " ".join(find_auth_problems(no_login, self.endpoints)))
        no_register = ('def test_x():\n    t = client.post("/login", json={"username": "a", "password": "b"}).json()["token"]\n'
                       '    assert client.get("/recipes", headers={"Authorization": "Bearer " + t}).status_code == 200\n')
        self.assertIn("önce kaydedilmiyor", " ".join(find_auth_problems(no_register, self.endpoints)))

    def test_client_level_headers_count_as_authenticated(self):
        code = ('import uuid\n'
                'def setup_module():\n'
                '    u = "u" + uuid.uuid4().hex\n'
                '    client.post("/register", json={"username": u, "password": "p"})\n'
                '    client.headers.update({"Authorization": "Bearer " + client.post("/login", json={"username": u, "password": "p"}).json()["token"]})\n'
                'def test_list():\n    assert client.get("/recipes").status_code == 200\n')
        self.assertEqual(find_auth_problems(code, self.endpoints), [])

    def test_contract_without_auth_is_not_checked(self):
        self.assertEqual(find_auth_problems(WRONG, [("POST", "/recipes"), ("GET", "/recipes")]), [])


class TestAgentAuthFlow(unittest.TestCase):

    def test_prompt_explains_the_flow(self):
        prompt = TestingAgent(use_ollama=True, llm_client=scripted(FIXED)).build_prompt(TASK)
        self.assertIn("AUTH — this API needs a logged-in user", prompt)
        self.assertIn("uuid.uuid4().hex[:8]", prompt)
        self.assertIn("'Bearer ' + (data.get('token') or data.get('access_token'))", prompt)
        self.assertIn("Every body field of these endpoints is optional", prompt)

    def test_wrong_reply_is_retried_with_the_reasons(self):
        client = scripted(WRONG, FIXED)
        result = TestingAgent(use_ollama=True, llm_client=client).execute_task(TASK)
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        self.assertEqual(result.output_artifacts["validation_retries"], 1)
        self.assertIn("REJECTED", client.calls[1])

    def test_wrong_reply_twice_fails_the_task(self):
        result = TestingAgent(use_ollama=True, llm_client=scripted(WRONG)).execute_task(TASK)
        self.assertEqual(result.status, "FAILED")


@unittest.skipUnless(importlib.util.find_spec("pytest"), "pytest is needed to run generated tests")
class TestEndToEndAgainstSkeletonBackend(unittest.TestCase):
    """The rules match the real backend: the wrong tests fail like on 3 Dec, the accepted ones pass."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="s5-06-auth-")
        self.ws = Path(self.tmp)
        (self.ws / "main.py").write_text(BACKEND, encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tests(self, code):
        (self.ws / "test_api.py").write_text(code, encoding="utf-8")
        return generated_tests.run_generated_tests(self.ws)

    def test_wrong_tests_mostly_fail(self):
        result = self.run_tests(WRONG)
        self.assertEqual(result["total"], 6)
        self.assertEqual(result["passed"], 1, result.get("cases"))  # only test_login passes, as in the 1/6 run

    def test_accepted_tests_all_pass(self):
        result = self.run_tests(FIXED)
        self.assertEqual(result["status"], "PASSED", result.get("cases"))
        self.assertEqual((result["passed"], result["total"]), (5, 5))


if __name__ == "__main__":
    unittest.main()

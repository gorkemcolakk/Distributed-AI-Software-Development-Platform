"""
S5 (İrem Yılmaz, #74): BackendAgent with the Master skeleton and category-aware failover.

- The skeleton returned (filled) by the model is accepted as backend code.
- Forbidden libraries are caught when they are imported or used, not when a comment names them.
- A DATABASE / FRONTEND / TESTING task handed to the backend worker produces .sql / .html / test_*.py.
- The skeleton prompt does not ask for a separate tokens table (the skeleton keeps the token on users).
- Backend prompts (both skeleton and standalone) forbid hardcoded dates and require dynamic date expressions.
Fake model client only; no Ollama, no network.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents import backend_agent
from src.agents.backend_agent import BackendAgent, ModelOutputError, validate_backend_code
from src.master import scaffold

CONTRACT = {
    "entities": [{"name": "User", "table": "users", "fields": ["username", "password"]},
                 {"name": "Pet", "table": "pets", "fields": ["name", "species"]}],
    "endpoints": [{"method": "POST", "path": "/register"}, {"method": "POST", "path": "/login"},
                  {"method": "POST", "path": "/pets", "request": ["name", "species"]},
                  {"method": "GET", "path": "/pets"}]}


def run(category, answer, description="x"):
    agent = BackendAgent(llm_client=lambda prompt: answer, use_ollama=True)
    with patch.object(backend_agent, "_is_ollama_reachable", return_value=True):
        result = agent.execute_task({"task_id": "t-1", "title": "T", "category": category,
                                     "description": description, "dependencies": []})
    out = result.output_artifacts
    return out.get("synthesis_mode"), [f["filename"] for f in out.get("files", [])]


class TestBackendAgentFailover(unittest.TestCase):

    def test_filled_skeleton_is_accepted(self):
        skeleton = scaffold.backend_skeleton(CONTRACT)
        mode, files = run("BACKEND", "```python\n" + skeleton + "\n```", "BACKEND SKELETON\n" + skeleton)
        self.assertEqual(mode, "ollama_inference")
        self.assertEqual(files, ["backend_t_1.py"])

    def test_forbidden_libraries_only_when_really_used(self):
        validate_backend_code("# no sqlalchemy, no OAuth2PasswordBearer here\nimport sqlite3\n")
        for code in ("from sqlalchemy import create_engine\n",
                     "import sqlalchemy.orm\n",
                     "from fastapi.security import OAuth2PasswordRequestForm\n",
                     "import fastapi.security as s\nx = s.OAuth2PasswordBearer\n"):
            with self.subTest(code=code), self.assertRaises(ModelOutputError):
                validate_backend_code(code)

    def test_other_categories_produce_their_own_file_type(self):
        mode, files = run("DATABASE", "```sql\nCREATE TABLE IF NOT EXISTS pets (id INTEGER PRIMARY KEY);\n```")
        self.assertEqual((mode, files), ("ollama_inference", ["database/schema_t_1.sql"]))
        mode, files = run("FRONTEND", "```html\n<html><body>x</body></html>\n```")
        self.assertEqual((mode, files), ("ollama_inference", ["ui_t_1.html"]))
        mode, files = run("TESTING", "```python\ndef test_a():\n    assert True\n```")
        self.assertEqual((mode, files), ("ollama_inference", ["test_t_1.py"]))

    def test_sql_with_check_falls_back_to_labelled_sql(self):
        mode, files = run("DATABASE", "```sql\nCREATE TABLE t (a INTEGER CHECK (a > 0));\n```")
        self.assertEqual((mode, files), ("safe_fallback", ["database/schema_t_1.sql"]))

    def test_skeleton_prompt_keeps_the_token_on_users(self):
        skeleton = scaffold.backend_skeleton(CONTRACT)
        prompt = BackendAgent(use_ollama=False)._build_prompt(
            {"task_id": "t", "category": "BACKEND", "description": "BACKEND SKELETON\n" + skeleton})
        self.assertIn("Do NOT add a separate tokens table", prompt)
        self.assertIn("`insert`, `query` and `current_user`", prompt)
    
    def test_prompts_forbid_hardcoded_dates_and_require_dynamic_dates(self):
        skeleton = scaffold.backend_skeleton(CONTRACT)
        agent = BackendAgent(use_ollama=False)
        skeleton_prompt = agent._build_prompt(
            {"task_id": "t-skel", "category": "BACKEND", "description": "BACKEND SKELETON\n" + skeleton}
        )
        standalone_prompt = agent._build_prompt(
            {"task_id": "t-full", "category": "BACKEND", "description": "Manage pet adoption dates"}
        )
        for prompt in (skeleton_prompt, standalone_prompt):
            self.assertIn("DYNAMIC DATES", prompt)
            self.assertIn("datetime", prompt)
            self.assertIn("timedelta", prompt)
            self.assertIn("CURRENT_TIMESTAMP", prompt)

    def test_testing_prompt_includes_backend_import_testclient_and_auth_helper(self):
        agent = BackendAgent(use_ollama=False)
        prompt = agent._build_prompt({
            "task_id": "t-qa",
            "title": "API tests",
            "category": "TESTING",
            "description": "Test the pets API.",
            "context_artifacts": {
                "shared_contract": CONTRACT,
                "code_under_test": {"backend_t_1.py": "from fastapi import FastAPI\napp = FastAPI()\n"},
            },
        })
        self.assertIn("from backend_t_1 import app", prompt)
        self.assertIn("client = TestClient(app)", prompt)
        self.assertIn("def auth_headers():", prompt)
        self.assertIn("Bearer", prompt)

    def test_testing_task_rejects_url_testclient_and_missing_import_then_retries(self):
        bad_reply = '''```python
from fastapi.testclient import TestClient
client = TestClient("http://localhost:8000")

def test_pets():
    assert client.get("/pets").status_code == 200
```'''
        good_reply = '''```python
import uuid
from fastapi.testclient import TestClient
from backend_t_1 import app

client = TestClient(app)

def auth_headers():
    username = "user_" + uuid.uuid4().hex[:8]
    r = client.post("/register", json={"username": username, "password": "secret123"})
    assert r.status_code in (200, 201)
    data = client.post("/login", json={"username": username, "password": "secret123"}).json()
    return {"Authorization": "Bearer " + (data.get("token") or data.get("access_token"))}

def test_create_and_list_pets():
    headers = auth_headers()
    r = client.post("/pets", json={"name": "Boncuk", "species": "cat"}, headers=headers)
    assert r.status_code in (200, 201)
    assert client.get("/pets", headers=headers).status_code == 200
```'''
        prompts = []
        replies = [bad_reply, good_reply]

        def fake_llm(prompt):
            prompts.append(prompt)
            return replies[min(len(prompts) - 1, len(replies) - 1)]

        agent = BackendAgent(llm_client=fake_llm, use_ollama=True)
        result = agent.execute_task({
            "task_id": "t-qa",
            "title": "API tests",
            "category": "TESTING",
            "description": "Test pets API",
            "dependencies": [],
            "context_artifacts": {
                "shared_contract": CONTRACT,
                "code_under_test": {"backend_t_1.py": "from fastapi import FastAPI\napp = FastAPI()\n"},
            },
        })
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        self.assertEqual(len(prompts), 2)
        self.assertIn("TestClient('http://localhost:8000') geçersiz", prompts[1])
        self.assertIn("backend_t_1", prompts[1])
        out = result.output_artifacts
        self.assertEqual(out["synthesis_mode"], "ollama_inference")
        self.assertEqual(out["delegated_to"], "TestingAgent")
        self.assertEqual(out["validation_retries"], 1)
        self.assertIn("from backend_t_1 import app", out["generated_code"])

    def test_testing_template_keeps_its_fallback_label(self):
        """When Ollama does not answer, TestingAgent returns its labelled template; the delegated result must
        stay labelled so the Master's remote fallback guard (#63) does not accept it as model output."""
        from src.agents.testing_agent import OllamaCallError as TestingOllamaCallError
        from src.master.orchestrator import FALLBACK_MODES, _generation_mode

        def no_ollama(prompt):
            raise TestingOllamaCallError("connection refused", error_type="CONNECTION_REFUSED")

        agent = BackendAgent(llm_client=no_ollama, use_ollama=True)
        result = agent.execute_task({
            "task_id": "t-qa", "title": "API tests", "category": "TESTING", "description": "Test pets API",
            "dependencies": [], "context_artifacts": {"shared_contract": CONTRACT},
        })
        self.assertEqual(result.status, "SUCCESS", result.error_message)  # a labelled template, not a crash
        out = result.output_artifacts
        self.assertEqual(out["synthesis_mode"], "safe_fallback")
        self.assertIn("CONNECTION_REFUSED", out["fallback_reason"])
        self.assertIn(_generation_mode(result), FALLBACK_MODES)
        self.assertTrue(out["files"][0]["filename"].startswith("test_"))

    def test_page_task_uses_4096_num_predict_while_backend_keeps_2048(self):
        """FRONTEND (page) tasks must send num_predict=4096 to Ollama so HTML is not truncated at 2048 tokens."""
        import io
        import json

        captured_bodies = []

        def fake_urlopen(req, timeout=None):
            payload = json.loads(req.data.decode("utf-8"))
            captured_bodies.append(payload)
            prompt_text = payload.get("prompt", "")
            if "Turkish web page" in prompt_text:
                reply = "```html\n<!DOCTYPE html><html lang=\"tr\"><head><meta charset=\"utf-8\"><title>Kitap</title></head><body><h1>Kitap</h1></body></html>\n```"
            else:
                reply = "```python\nfrom fastapi import FastAPI\napp = FastAPI()\n@app.get('/health')\ndef h():\n    return {'status': 'HEALTHY'}\n```"
            raw = json.dumps({"response": reply}).encode("utf-8")
            resp = io.BytesIO(raw)
            resp.__enter__ = lambda s=resp: s
            resp.__exit__ = lambda *args: False
            return resp

        env_clean = {k: v for k, v in os.environ.items() if k not in ("BACKEND_NUM_PREDICT", "OLLAMA_NUM_PREDICT")}
        with patch.dict(os.environ, env_clean, clear=True), \
                patch.object(backend_agent, "_is_ollama_reachable", return_value=True), \
                patch("urllib.request.urlopen", side_effect=fake_urlopen):
            agent = BackendAgent(use_ollama=True, fallback_enabled=False)

            fe_res = agent.execute_task({
                "task_id": "t-fe-1",
                "title": "Arayüz",
                "category": "FRONTEND",
                "description": "Kitap kulübü sayfası",
                "dependencies": [],
            })
            be_res = agent.execute_task({
                "task_id": "t-be-1",
                "title": "API",
                "category": "BACKEND",
                "description": "Kitap kulübü API",
                "dependencies": [],
            })

        self.assertEqual(fe_res.status, "SUCCESS", fe_res.error_message)
        self.assertEqual(be_res.status, "SUCCESS", be_res.error_message)
        self.assertEqual(len(captured_bodies), 2)
        self.assertEqual(captured_bodies[0]["options"]["num_predict"], 4096)
        self.assertEqual(captured_bodies[1]["options"]["num_predict"], 2048)
        self.assertIn("num_predict=4096", " ".join(fe_res.logs))
        self.assertIn("num_predict=2048", " ".join(be_res.logs))


if __name__ == "__main__":
    unittest.main()

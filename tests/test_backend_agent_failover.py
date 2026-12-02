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


if __name__ == "__main__":
    unittest.main()

"""
S5 (Eren Görkem Çolak, 3 Dec): fixes from the 2 Dec joint distributed test.
- recipe run: schema.sql had no recipes.user_id -> every GET answered 500; the skeleton now adds missing
  contract columns (and user_id on domain tables) with ALTER TABLE.
- recipe run: the model dropped "password": hashed from the skeleton's /register while users.password was
  NOT NULL -> sign up answered 500; the Master now writes its plumbing back into the backend file.
- event run: the planner dropped the "attend" action; the planning prompt maps every action to an endpoint.
No network, no Ollama, no real state.db.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.master import scaffold, smoke_test
from src.master.analyzer import PROMPT
from src.master.orchestrator import SKELETON_HEADER, restore_backend_plumbing
from tests.test_backend_skeleton import CONTRACT, SCHEMA, filled, workspace

# What the recipe run's Database agent did: the domain table without user_id (and without species)
SCHEMA_WITHOUT_USER_ID = """CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY NOT NULL,
username TEXT NOT NULL UNIQUE, password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pets (id INTEGER PRIMARY KEY NOT NULL, name TEXT NOT NULL);
"""

REGISTER_LINE = '{"username": c.username, "email": c.email, "password_hash": hashed, "password": hashed}'


def broken_register(code):
    """The 2 Dec edit: the model removed the plain password column from the skeleton's insert."""
    assert REGISTER_LINE in code
    return code.replace(REGISTER_LINE, '{"username": c.username, "email": c.email, "password_hash": hashed}')


def hash_dropped(code):
    """A worse edit: the model removed the hash itself, so no one can log in after signing up."""
    assert REGISTER_LINE in code
    return code.replace(REGISTER_LINE, '{"username": c.username, "email": c.email, "password": hashed}')


class TestMissingColumns(unittest.TestCase):

    def test_contract_columns_and_user_id_are_listed(self):
        cols = scaffold._contract_columns({"entities": [
            {"table": "users", "fields": [{"name": "username"}]},
            {"table": "recipes", "fields": [{"name": "id", "type": "integer"}, {"name": "title"},
                                            {"name": "minutes", "type": "integer"}]}]})
        self.assertEqual(cols["recipes"], {"title": "TEXT", "minutes": "INTEGER", "user_id": "INTEGER"})
        self.assertNotIn("user_id", cols["users"])

    def test_schema_without_user_id_still_passes_the_user_flow(self):
        code = filled(scaffold.backend_skeleton(CONTRACT))
        with workspace({"backend.py": code, "database/schema.sql": SCHEMA_WITHOUT_USER_ID,
                        "index.html": "<html></html>"}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertEqual(result["status"], "PASSED", result)

    def test_skeleton_imports_dates(self):
        code = scaffold.backend_skeleton(CONTRACT)
        self.assertIn("from datetime import date, datetime, timedelta, timezone", code)
        compile(code, "backend.py", "exec")


class TestRestorePlumbing(unittest.TestCase):

    def test_dropped_not_null_column_no_longer_breaks_sign_up(self):
        # Since 4 Dec the plumbing's insert() fills NOT NULL columns the row leaves out, so the 2 Dec edit
        # (users.password left out) signs up fine even before the Master writes its plumbing back.
        skeleton = scaffold.backend_skeleton(CONTRACT)
        files = {"database/schema.sql": SCHEMA, "index.html": "<html></html>",
                 "backend.py": broken_register(filled(skeleton))}
        with workspace(files) as ws:
            self.assertEqual(smoke_test.run_smoke_test(ws, CONTRACT)["status"], "PASSED")

    def test_broken_register_fails_and_restored_file_passes(self):
        skeleton = scaffold.backend_skeleton(CONTRACT)
        broken = hash_dropped(filled(skeleton))
        files = {"database/schema.sql": SCHEMA, "index.html": "<html></html>"}
        with workspace(dict(files, **{"backend.py": broken})) as ws:
            self.assertEqual(smoke_test.run_smoke_test(ws, CONTRACT)["status"], "FAILED")
        restored = scaffold.restore_plumbing(broken, skeleton)
        self.assertIn(REGISTER_LINE, restored)
        self.assertIn("return insert('pets'", restored)  # the model's endpoint logic is kept
        with workspace(dict(files, **{"backend.py": restored})) as ws:
            self.assertEqual(smoke_test.run_smoke_test(ws, CONTRACT)["status"], "PASSED")

    def test_untouched_or_unmarked_files_are_left_alone(self):
        skeleton = scaffold.backend_skeleton(CONTRACT)
        self.assertIsNone(scaffold.restore_plumbing(filled(skeleton), skeleton))
        self.assertIsNone(scaffold.restore_plumbing("from fastapi import FastAPI\napp = FastAPI()\n", skeleton))
        self.assertIsNone(scaffold.restore_plumbing(filled(skeleton).replace("\n", "\r\n"), skeleton))

    def test_model_imports_and_helpers_survive_and_removed_imports_come_back(self):
        skeleton = scaffold.backend_skeleton(CONTRACT)
        code = broken_register(filled(skeleton))
        code = code.replace("import secrets\n", "import secrets\nimport json\n")
        code = code.replace("from fastapi.responses import FileResponse, HTMLResponse\n", "")
        code = code.replace("_init_db()\n", "_init_db()\n\n\ndef slug(text):\n    return json.dumps(text)\n", 1)
        restored = scaffold.restore_plumbing(code, skeleton)
        self.assertIn("import json", restored)
        self.assertIn("def slug(text):", restored)
        self.assertIn("from fastapi.responses import FileResponse, HTMLResponse", restored)
        self.assertIn(REGISTER_LINE, restored)
        compile(restored, "backend.py", "exec")

    def test_orchestrator_uses_the_skeleton_it_sent(self):
        skeleton = scaffold.backend_skeleton(CONTRACT)
        task = {"description": f"Implement the API.\n\n{SKELETON_HEADER}\n```python\n{skeleton}\n```"}
        files = [{"filename": "backend.py", "content": broken_register(filled(skeleton))},
                 {"filename": "notes.md", "content": "x"}]
        self.assertEqual(restore_backend_plumbing(task, files), ["backend.py"])
        self.assertIn(REGISTER_LINE, files[0]["content"])
        self.assertEqual(restore_backend_plumbing({"description": "no skeleton"}, files), [])


class TestPlannerActions(unittest.TestCase):

    def test_prompt_asks_for_an_endpoint_per_action_and_user_id(self):
        text = PROMPT.format(max_tasks=10, title="Etkinlik", requirement="etkinliğe katıl")
        self.assertIn("Every action verb in the requirement", text)
        self.assertIn("POST /events/{id}/attend", text)
        self.assertIn("have a user_id field", text)


if __name__ == "__main__":
    unittest.main()

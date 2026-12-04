"""
S5 (Eren Görkem Çolak, 30 Nov): the Master builds the backend plumbing from the shared contract and
the model only fills the endpoint logic; sign up / log in are always one /register + /login pair; a
smoke repair that makes the app worse is rolled back. Fixtures come from the 30 Nov veterinary run.
No network, no Ollama, no real state.db.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.base_agent import AgentCapabilityProfile, AgentStatus, BaseAgent, TaskResult
from src.master import scaffold, smoke_test
from src.master.analyzer import RequirementsAnalyzer
from src.master.capability_eval import CapabilityEvaluator
from src.master.orchestrator import MasterOrchestrator, _smoke_failures, _smoke_score

CONTRACT = {
    "entities": [
        {"name": "User", "table": "users", "fields": [{"name": "username", "type": "text"},
                                                      {"name": "password", "type": "text"}]},
        {"name": "Pet", "table": "pets", "fields": [{"name": "user_id", "type": "integer"},
                                                    {"name": "name", "type": "text"},
                                                    {"name": "species", "type": "text"}]}],
    "endpoints": [
        {"method": "POST", "path": "/register", "request": ["username", "password"]},
        {"method": "POST", "path": "/login", "request": ["username", "password"], "response": "token"},
        {"method": "POST", "path": "/pets", "request": ["name", "species"]},
        {"method": "GET", "path": "/pets"}]}

# What the Database agent wrote in the veterinary run (password NOT NULL, foreign keys)
SCHEMA = """CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY NOT NULL, username TEXT NOT NULL UNIQUE,
password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pets (id INTEGER PRIMARY KEY NOT NULL, user_id INTEGER NOT NULL, name TEXT NOT NULL,
species TEXT NOT NULL, FOREIGN KEY (user_id) REFERENCES users (id));
"""

STUB = '    raise HTTPException(501, "not implemented")\n'


def filled(code):
    """The skeleton with its stubs replaced the way the rule asks (helpers only)."""
    code = code.replace("def post_pets(body: Body_post_pets, authorization: Optional[str] = Header(None)):\n"
                        "    # TODO: POST /pets\n" + STUB,
                        "def post_pets(body: Body_post_pets, authorization: Optional[str] = Header(None)):\n"
                        "    user = current_user(authorization)\n"
                        "    return insert('pets', {'user_id': user['id'], 'name': body.name, 'species': body.species})\n")
    return code.replace("def get_pets(authorization: Optional[str] = Header(None)):\n"
                        "    # TODO: GET /pets\n" + STUB,
                        "def get_pets(authorization: Optional[str] = Header(None)):\n"
                        "    user = current_user(authorization)\n"
                        "    return query('SELECT * FROM pets WHERE user_id = ?', (user['id'],))\n")


def workspace(files):
    tmp = tempfile.TemporaryDirectory()
    for name, text in files.items():
        path = Path(tmp.name) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp


class TestSkeleton(unittest.TestCase):

    def test_plumbing_works_with_the_real_schema_and_stubs_are_marked(self):
        code = scaffold.backend_skeleton(CONTRACT)
        compile(code, "backend.py", "exec")
        self.assertEqual(code.count("HTTPException(501"), 2)  # POST /pets, GET /pets; auth is not a stub
        with workspace({"backend.py": code, "database/schema.sql": SCHEMA, "index.html": "<html></html>"}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertEqual(result["flow"], {"registered": True, "logged_in": True, "token": True})
        ok = {(c["method"], c["path"]): c["ok"] for c in result["checks"]}
        self.assertTrue(ok[("GET", "/")])
        self.assertFalse(ok[("POST", "/pets")])  # 501 until the model fills it

    def test_filled_skeleton_passes_the_whole_user_flow(self):
        code = filled(scaffold.backend_skeleton(CONTRACT))
        self.assertNotIn("HTTPException(501", code)
        with workspace({"backend.py": code, "database/schema.sql": SCHEMA, "index.html": "<html></html>"}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertEqual(result["status"], "PASSED", result)

    def test_skeleton_without_schema_or_contract_still_starts(self):
        for contract in (None, {"endpoints": [{"method": "GET", "path": "/items/{item_id}"}]}):
            with self.subTest(contract=contract):
                code = scaffold.backend_skeleton(contract)
                compile(code, "backend.py", "exec")
                with workspace({"backend.py": code}) as ws:
                    result = smoke_test.run_smoke_test(ws, contract or {})
                self.assertNotIn("başlamadı", str(result.get("reason")))

    def test_backend_task_gets_the_skeleton_in_its_description(self):
        seen = []

        class Recorder(BaseAgent):
            def __init__(self):
                super().__init__(agent_id="be", name="Be", model_name="be:1b",
                                 capability_profile=AgentCapabilityProfile(90, 90, 90, ["backend"]))

            def execute_task(self, task):
                seen.append(task)
                self.status = AgentStatus.IDLE
                return TaskResult(task_id=task["task_id"], agent_id="be", status="SUCCESS",
                                  output_artifacts={"files": [{"filename": "b.py", "content": "x = 1"}]},
                                  logs=[], execution_time_seconds=0.0)

        evaluator = CapabilityEvaluator()
        evaluator.register_agent(Recorder())
        orch = MasterOrchestrator(evaluator=evaluator, persist=False)
        orch.analyzer.decompose = lambda text, title: {
            "requirement_id": "r", "project_title": title, "raw_requirement": text, "total_tasks": 1,
            "shared_contract": CONTRACT,
            "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND",
                       "description": "Pets API for the vet", "dependencies": [], "required_specialty": "backend"}]}
        orch.process_requirement("pets", "Pets")
        self.assertIn("BACKEND SKELETON", seen[0]["description"])
        self.assertIn("def post_pets(", seen[0]["description"])


class TestCanonicalAuth(unittest.TestCase):

    def test_alternative_auth_routes_fold_into_register_and_login(self):
        contract = RequirementsAnalyzer.normalize_contract({
            "entities": [{"name": "User", "table": "users", "fields": ["username", "password"]},
                         {"name": "Book", "table": "books", "fields": ["title"]}],
            "endpoints": [{"method": "POST", "path": "/users", "request": ["username", "password"]},
                          {"method": "POST", "path": "/users/login", "request": ["username", "password"]},
                          {"method": "GET", "path": "/books"}]})
        self.assertEqual([(e["method"], e["path"]) for e in contract["endpoints"]],
                         [("GET", "/books"), ("POST", "/register"), ("POST", "/login")])

    def test_up_to_five_entities(self):
        contract = RequirementsAnalyzer.normalize_contract({
            "entities": [{"name": f"E{i}", "table": f"t{i}", "fields": ["a"]} for i in range(7)]})
        self.assertEqual(len(contract["entities"]), 5)


class Writer(BaseAgent):
    """Backend agent double: answers the run and then each repair round with the next code in `codes`."""

    def __init__(self, codes):
        super().__init__(agent_id="be", name="Be", model_name="be:1b",
                         capability_profile=AgentCapabilityProfile(90, 90, 90, ["backend"]))
        self.codes, self.tasks = list(codes), []

    def execute_task(self, task):
        self.tasks.append(task["task_id"])
        self.status = AgentStatus.IDLE
        code = self.codes[min(len(self.tasks) - 1, len(self.codes) - 1)]
        return TaskResult(task_id=task["task_id"], agent_id="be", status="SUCCESS",
                          output_artifacts={"files": [{"filename": "backend_task_be_1.py", "content": code}],
                                            "generation_mode": "ollama"},
                          logs=[], execution_time_seconds=0.0)


def run_repair(codes, rounds="2"):
    tmp = tempfile.TemporaryDirectory()
    evaluator = CapabilityEvaluator()
    agent = Writer(codes)
    evaluator.register_agent(agent)
    orch = MasterOrchestrator(evaluator=evaluator, persist=False, write_artifacts=True, workspace_root=tmp.name)
    orch.analyzer.decompose = lambda text, title: {
        "requirement_id": "r", "project_title": title, "raw_requirement": text, "total_tasks": 1,
        "shared_contract": CONTRACT,
        "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND",
                   "description": "Pets API for the vet", "dependencies": [], "required_specialty": "backend"}]}
    # MASTER_SAFETY_NET off: these tests are about the agent's repair rounds (tests/test_reliable_apps.py
    # covers what the Master does after them)
    with patch.dict(os.environ, {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "true",
                                 "MASTER_SMOKE_REPAIR_ROUNDS": rounds, "MASTER_SAFETY_NET": "false",
                                 "MASTER_PAGE_BROWSER_CHECK": "false"}):
        report = orch.process_requirement("pets", "Pets")
    return report, agent, tmp


class TestRepairKeepsTheBest(unittest.TestCase):

    def test_repair_that_breaks_the_app_is_rolled_back(self):
        half = scaffold.backend_skeleton(CONTRACT)               # auth works, pets are 501
        broken = half.replace("from fastapi.middleware.cors import CORSMiddleware\n", "")  # 30 Nov repair
        report, agent, tmp = run_repair([half, broken, broken])
        with tmp:
            repair = report["smoke_test"]["repair"]
            self.assertEqual([r["outcome"] for r in repair["rounds"]], ["reverted (not better)"] * 2)
            self.assertEqual(repair["outcome"], "still failing")
            on_disk = (Path(report["workspace_path"]) / "backend_task_be_1.py").read_text(encoding="utf-8")
            self.assertEqual(on_disk, scaffold.ensure_main_block(half))  # the better first version stays (+ start block)
            self.assertEqual(agent.tasks, ["task-be-1", "task-be-1-fix1", "task-be-1-fix2"])

    def test_second_round_can_finish_the_job(self):
        half = scaffold.backend_skeleton(CONTRACT)
        report, _agent, tmp = run_repair([half.replace("import secrets\n", ""), half, filled(half)])
        with tmp:
            repair = report["smoke_test"]["repair"]
            self.assertEqual(report["smoke_test"]["status"], "PASSED", report["smoke_test"])
            self.assertEqual(repair["outcome"], "fixed")
            self.assertEqual([r["outcome"] for r in repair["rounds"]], ["kept (better)", "kept (better)"])

    def test_start_up_error_is_shown_first(self):
        failing = {"status": "FAILED", "reason": "uygulama başlamadı: NameError: name 'CORSMiddleware' is not defined",
                   "checks": []}
        self.assertEqual(_smoke_score(failing), -1)
        self.assertIn("CORSMiddleware", _smoke_failures(failing)[0])
        self.assertEqual(_smoke_score({"status": "FAILED", "checks": [{"ok": True}, {"ok": False}]}), 1)


if __name__ == "__main__":
    unittest.main()

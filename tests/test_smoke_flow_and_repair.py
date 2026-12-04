"""
S5 (Eren Görkem Çolak, 29 Nov): the smoke test follows a real user and a failed smoke test is sent back
to the backend agent once.

Flow: register -> log in (token) -> requests with Authorization: Bearer -> create -> list, sample bodies
typed from the contract's entities, 422 on a POST with the contract's own fields is a failure, and GET /
must serve the page when the run produced one. Small hand-written backends stand in for generated code;
no network, no Ollama, no real state.db.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.base_agent import AgentCapabilityProfile, AgentStatus, BaseAgent, TaskResult
from src.master import smoke_test
from src.master.capability_eval import CapabilityEvaluator
from src.master.orchestrator import MasterOrchestrator

HEADER = '''
import hashlib, secrets, sqlite3
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()
db = sqlite3.connect("app.db", check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT, token TEXT)")
db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, title TEXT, date TEXT, price REAL)")

class Auth(BaseModel):
    username: str
    password: str

class Event(BaseModel):
    title: str
    date: str
    price: float

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/register", status_code=201)
def register(a: Auth):
    db.execute("INSERT OR IGNORE INTO users (username, password_hash) VALUES (?, ?)",
               (a.username, hashlib.sha256(a.password.encode()).hexdigest()))
    return {"username": a.username}

def user_for(authorization):
    token = (authorization or "").replace("Bearer ", "")
    row = db.execute("SELECT id FROM users WHERE token = ? AND token IS NOT NULL", (token,)).fetchone()
    if not row:
        raise HTTPException(401, "bad token")
    return row[0]
'''

LOGIN_WITH_TOKEN = '''
@app.post("/login")
def login(a: Auth):
    row = db.execute("SELECT id, password_hash FROM users WHERE username = ?", (a.username,)).fetchone()
    if not row or row[1] != hashlib.sha256(a.password.encode()).hexdigest():
        raise HTTPException(401, "bad credentials")
    token = secrets.token_hex(8)
    db.execute("UPDATE users SET token = ? WHERE id = ?", (token, row[0]))
    return {"token": token}
'''

LOGIN_WITHOUT_TOKEN = '''
@app.post("/login")
def login(a: Auth):
    return {"username": a.username, "password_hash": "x"}  # 26 Nov: the user, not a token
'''

EVENTS = '''
@app.post("/events", status_code=201)
def add(e: Event, authorization: Optional[str] = Header(None)):
    user_for(authorization)
    cur = db.execute("INSERT INTO events (title, date, price) VALUES (?, ?, ?)", (e.title, e.date, e.price))
    return {"id": cur.lastrowid, **e.model_dump()}

@app.get("/events")
def events():
    return [{"id": r[0], "title": r[1]} for r in db.execute("SELECT id, title FROM events")]
'''

PAGE_ROUTE = '''
@app.get("/")
def page():
    return FileResponse(next(Path(__file__).parent.glob("*.html")))
'''

CONTRACT = {
    "entities": [{"name": "Event", "table": "events", "fields": [
        {"name": "title", "type": "text"}, {"name": "date", "type": "date"}, {"name": "price", "type": "decimal"}]}],
    "endpoints": [  # deliberately not in flow order
        {"method": "GET", "path": "/events"},
        {"method": "POST", "path": "/events", "request": ["title", "date", "price"]},
        {"method": "POST", "path": "/login", "request": ["username", "password"]},
        {"method": "POST", "path": "/register", "request": ["username", "password"]},
    ]}


def workspace(files):
    tmp = tempfile.TemporaryDirectory()
    for name, text in files.items():
        (Path(tmp.name) / name).write_text(text, encoding="utf-8")
    return tmp


def failing(result):
    return {(c["method"], c["path"]): c["error"] for c in result["checks"] if not c["ok"]}


class TestSmokeFlow(unittest.TestCase):

    def test_real_flow_passes_and_sends_the_token(self):
        with workspace({"backend.py": HEADER + LOGIN_WITH_TOKEN + EVENTS}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertEqual(result["status"], "PASSED", result)
        self.assertEqual(result["flow"], {"registered": True, "logged_in": True, "token": True})
        order = [(c["method"], c["path"]) for c in result["checks"]]
        self.assertEqual(order[:3], [("GET", "/health"), ("POST", "/register"), ("POST", "/login")])
        self.assertLess(order.index(("POST", "/events")), order.index(("GET", "/events")))

    def test_login_without_a_token_fails(self):
        with workspace({"backend.py": HEADER + LOGIN_WITHOUT_TOKEN + EVENTS}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(failing(result)[("POST", "/login")], "giriş token dönmedi")

    def test_token_the_backend_rejects_fails(self):
        rejecting = HEADER + LOGIN_WITH_TOKEN + EVENTS.replace("user_for(authorization)", "raise HTTPException(401)")
        with workspace({"backend.py": rejecting}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertIn("token'ı kabul edilmedi", failing(result)[("POST", "/events")])

    def test_post_with_the_contract_fields_rejected_with_422_fails(self):
        strict = (HEADER + LOGIN_WITH_TOKEN + EVENTS).replace("class Event(BaseModel):\n    title: str\n    date: str\n    price: float\n",
                                "class Event(BaseModel):\n    title: str\n    date: str\n    price: float\n    venue: str\n")
        with workspace({"backend.py": strict}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertIn("422", failing(result)[("POST", "/events")])

    def test_get_with_422_is_only_a_note(self):
        needs_query = HEADER + LOGIN_WITH_TOKEN + EVENTS.replace("def events():", "def events(q: str):")
        with workspace({"backend.py": needs_query}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        check = next(c for c in result["checks"] if (c["method"], c["path"]) == ("GET", "/events"))
        self.assertTrue(check["ok"])
        self.assertIn("422", check["note"])

    def test_page_must_be_served_when_the_run_has_one(self):
        page = "<!DOCTYPE html><html><body>Etkinlikler</body></html>"
        with workspace({"backend.py": HEADER + LOGIN_WITH_TOKEN + EVENTS, "index.html": page}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertIn("sayfa sunulmuyor", failing(result)[("GET", "/")])
        with workspace({"backend.py": HEADER + LOGIN_WITH_TOKEN + EVENTS + PAGE_ROUTE, "index.html": page}) as ws:
            result = smoke_test.run_smoke_test(ws, CONTRACT)
        self.assertEqual(result["status"], "PASSED", result)


class BackendWriter(BaseAgent):
    """Writes a broken backend first; on the repair task (task id ...-fix1) writes the good one."""

    def __init__(self, broken, good):
        profile = AgentCapabilityProfile(coding_score=90, reasoning_score=90, context_capacity=90,
                                         specialties=["backend"])
        super().__init__(agent_id="be", name="Be", model_name="be:1b", capability_profile=profile)
        self.broken, self.good, self.tasks = broken, good, []

    def execute_task(self, task):
        self.tasks.append(task)
        self.status = AgentStatus.IDLE
        code = self.good if task["task_id"].endswith("-fix1") and self.good else self.broken
        return TaskResult(task_id=task["task_id"], agent_id=self.agent_id, status="SUCCESS",
                          output_artifacts={"files": [{"filename": "backend_task_be_1.py", "content": code}],
                                            "generation_mode": "ollama"},
                          logs=[], execution_time_seconds=0.0)


def run_with(agent, env):
    tmp = tempfile.TemporaryDirectory()
    evaluator = CapabilityEvaluator()
    evaluator.register_agent(agent)
    orch = MasterOrchestrator(evaluator=evaluator, persist=False, write_artifacts=True, workspace_root=tmp.name)
    orch.analyzer.decompose = lambda text, title: {
        "requirement_id": "req-smoke", "project_title": title, "raw_requirement": text, "total_tasks": 1,
        "shared_contract": CONTRACT,
        "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND", "description": "Events API",
                   "dependencies": [], "required_specialty": "backend"}]}
    # MASTER_SAFETY_NET off unless a test turns it on: these tests are about the agent's repair round
    with patch.dict(os.environ, dict({"MASTER_SAFETY_NET": "false", "MASTER_PAGE_BROWSER_CHECK": "false"}, **env)):
        report = orch.process_requirement("events", "Events")
    return report, tmp


class TestSmokeRepair(unittest.TestCase):

    def test_failed_smoke_test_is_sent_back_and_the_fix_is_kept(self):
        agent = BackendWriter(HEADER + LOGIN_WITHOUT_TOKEN + EVENTS, HEADER + LOGIN_WITH_TOKEN + EVENTS)
        report, tmp = run_with(agent, {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "true"})
        with tmp:
            smoke = report["smoke_test"]
            self.assertEqual(smoke["status"], "PASSED", smoke)
            self.assertEqual(smoke["repair"]["outcome"], "fixed")
            self.assertEqual(smoke["repair"]["before"]["status"], "FAILED")
            fix = agent.tasks[-1]
            self.assertEqual(fix["task_id"], "task-be-1-fix1")  # new id: workers replay cached task ids
            self.assertIn("giriş token dönmedi", fix["description"])
            self.assertIn("password_hash", fix["description"])  # the old file is shown to the model
            on_disk = (Path(report["workspace_path"]) / "backend_task_be_1.py").read_text(encoding="utf-8")
            self.assertIn("secrets.token_hex", on_disk)

    def test_repair_that_does_not_help_is_reported(self):
        agent = BackendWriter(HEADER + LOGIN_WITHOUT_TOKEN + EVENTS, None)
        report, tmp = run_with(agent, {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "true"})
        with tmp:
            self.assertEqual(report["smoke_test"]["status"], "FAILED")
            self.assertEqual(report["smoke_test"]["repair"]["outcome"], "still failing")

    def test_repair_can_be_switched_off(self):
        agent = BackendWriter(HEADER + LOGIN_WITHOUT_TOKEN + EVENTS, HEADER + LOGIN_WITH_TOKEN + EVENTS)
        report, tmp = run_with(agent, {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "false"})
        with tmp:
            self.assertEqual(report["smoke_test"]["status"], "FAILED")
            self.assertNotIn("repair", report["smoke_test"])
            self.assertEqual(len(agent.tasks), 1)


if __name__ == "__main__":
    unittest.main()

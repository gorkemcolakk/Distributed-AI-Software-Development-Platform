"""
S5-06 (Berat İnan), İrem's proposal: the Testing Agent produces output by task['category'].

In the book club run the BACKEND task was failed over to the Testing Agent, which wrote a pytest file,
so the app had no backend. Now a BACKEND / FRONTEND / DATABASE task gets that category's deliverable
(the specialist agent's prompt and validation on the Testing Agent's model); TESTING is unchanged.
No Ollama: model replies are scripted, templates are used where Ollama is switched off.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.base_agent import AgentCapabilityProfile, BaseAgent, TaskCategory
from src.agents.testing_agent import TestingAgent, task_category
from src.master.capability_eval import CapabilityEvaluator
from src.master.orchestrator import MasterOrchestrator

BOOK_CLUB_BACKEND = '''```python
import sqlite3
from typing import Optional
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI()
db = sqlite3.connect("app.db", check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY, title TEXT, author TEXT)")

class Book(BaseModel):
    id: Optional[int] = None
    title: str
    author: str

@app.get("/health")
def health():
    return {"status": "HEALTHY"}

@app.post("/books")
def add_book(book: Book):
    cur = db.execute("INSERT INTO books (title, author) VALUES (?, ?)", (book.title, book.author))
    db.commit()
    return {"id": cur.lastrowid, "title": book.title, "author": book.author}

@app.get("/books")
def list_books():
    return [{"id": r[0], "title": r[1], "author": r[2]} for r in db.execute("SELECT * FROM books")]
```'''

TEST_REPLY = '''```python
def test_a():
    assert 1 + 1 == 2

def test_b():
    assert "a".upper() == "A"
```'''


def scripted(reply):
    calls = []

    def client(prompt):
        calls.append(prompt)
        return reply

    client.calls = calls
    return client


def task(category, task_id="task-be-1", title="Book club API"):
    return {"task_id": task_id, "title": title, "description": "Book club: members add and list books.",
            "category": category, "context_artifacts": {}}


class TestCategoryDetection(unittest.TestCase):

    def test_string_enum_and_missing(self):
        self.assertEqual(task_category({"category": "backend"}), "BACKEND")
        self.assertEqual(task_category({"category": TaskCategory.FRONTEND}), "FRONTEND")
        self.assertEqual(task_category({}), "")


class TestTestingAgentOutputByCategory(unittest.TestCase):

    def test_backend_task_gets_a_fastapi_backend_not_tests(self):
        client = scripted(BOOK_CLUB_BACKEND)
        result = TestingAgent(use_ollama=True, llm_client=client).execute_task(task("BACKEND"))
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        art = result.output_artifacts
        self.assertEqual(art["status"], "BACKEND_API_GENERATED")
        self.assertEqual(art["delegated_from"], "TestingAgent")
        self.assertEqual(art["model_used"], "deepseek-coder:6.7b")
        self.assertIn("POST /books", art["endpoints_created"])
        filename = art["files"][0]["filename"]
        self.assertTrue(filename.startswith("backend_") and filename.endswith(".py"), filename)
        self.assertIn("FastAPI()", art["files"][0]["content"])
        self.assertNotIn("test_files_generated", art)
        # the backend prompt was used, not the QA prompt
        self.assertIn("Backend Software Architect", client.calls[0])
        self.assertNotIn("senior QA engineer", client.calls[0])

    def test_enum_category_is_recognised(self):
        result = TestingAgent(use_ollama=True, llm_client=scripted(BOOK_CLUB_BACKEND)).execute_task(
            task(TaskCategory.BACKEND))
        self.assertEqual(result.output_artifacts["status"], "BACKEND_API_GENERATED")

    def test_backend_without_ollama_falls_back_to_the_backend_template(self):
        result = TestingAgent(use_ollama=False).execute_task(task("BACKEND"))
        self.assertEqual(result.status, "SUCCESS")
        art = result.output_artifacts
        self.assertEqual(art["synthesis_mode"], "safe_fallback")
        self.assertIn("FastAPI", art["files"][0]["content"])

    def test_frontend_task_gets_a_page(self):
        result = TestingAgent(use_ollama=False).execute_task(task("FRONTEND", "task-fe-1", "Book club page"))
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        names = [f.get("filename") or f.get("path") for f in result.output_artifacts["files"]]
        self.assertTrue(any(str(n).endswith(".html") for n in names), names)

    def test_database_task_gets_sql(self):
        result = TestingAgent(use_ollama=False).execute_task(task("DATABASE", "task-db-1", "Book club schema"))
        self.assertEqual(result.status, "SUCCESS", result.error_message)
        names = [f.get("filename") or f.get("path") for f in result.output_artifacts["files"]]
        self.assertTrue(any(str(n).endswith(".sql") for n in names), names)

    def test_testing_task_still_writes_tests(self):
        client = scripted(TEST_REPLY)
        result = TestingAgent(use_ollama=True, llm_client=client).execute_task(task("TESTING", "task-qa-1", "API tests"))
        self.assertEqual(result.output_artifacts["status"], "TEST_SUITE_GENERATED")
        self.assertIn("senior QA engineer", client.calls[0])

    def test_task_without_category_still_writes_tests(self):
        result = TestingAgent(use_ollama=True, llm_client=scripted(TEST_REPLY)).execute_task(
            {"task_id": "t", "title": "tests", "description": "d"})
        self.assertEqual(result.output_artifacts["status"], "TEST_SUITE_GENERATED")


class FailingBackend(BaseAgent):
    """The backend worker of the book club run: its model failed every time."""

    def __init__(self):
        super().__init__(agent_id="agent-backend", name="Backend Agent", model_name="qwen2.5-coder:7b",
                         capability_profile=AgentCapabilityProfile(96, 88, 84, ["backend", "fastapi"]))

    def _process(self, task, logs):
        raise RuntimeError("model timed out")


class TestBookClubFailover(unittest.TestCase):

    def test_backend_task_failed_over_to_testing_agent_produces_a_backend(self):
        evaluator = CapabilityEvaluator()
        testing = TestingAgent(agent_id="agent-testing", use_ollama=True, llm_client=scripted(BOOK_CLUB_BACKEND))
        for agent in (FailingBackend(), testing):
            evaluator.register_agent(agent)
        orch = MasterOrchestrator(evaluator=evaluator, persist=False, write_artifacts=False)
        tasks = [{"task_id": "task-be-1", "title": "Book club API", "category": "BACKEND",
                  "description": "Members add and list books.", "dependencies": [], "required_specialty": "backend"}]
        orch.analyzer.decompose = lambda text, title: {
            "requirement_id": "req-book-club", "project_title": title, "raw_requirement": text,
            "total_tasks": 1, "tasks": tasks}

        report = orch.process_requirement("Book club", "Book club")
        record = report["task_assignments"][0]
        self.assertEqual(record["status"], "COMPLETED", record.get("reason"))
        self.assertEqual(record["assigned_agent"], testing.name)
        self.assertEqual(record["attempted_agents"][-1], testing.name)
        self.assertIn("Backend Agent", record["attempted_agents"])


if __name__ == "__main__":
    unittest.main()

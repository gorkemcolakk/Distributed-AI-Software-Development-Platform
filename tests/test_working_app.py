"""
S5 (Eren Görkem Çolak, 3 Dec): the delivered app must work for a person, not only for the API smoke test.
The 2 Dec library run's page sent {registerUsername, registerPassword} to /register (422), loaded the book
list without the token (401 on every load) and never called POST /loans; the zip had no way to start the
app and missed the Master's repaired backend. Fixtures come from that run. No network, no Ollama.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from master_agent_projesi import run_export
from src.agents.base_agent import AgentCapabilityProfile, AgentStatus, BaseAgent, TaskResult
from src.master import page_scaffold, scaffold, smoke_test
from src.master.analyzer import PROMPT, RequirementsAnalyzer
from src.master.capability_eval import CapabilityEvaluator
from src.master.orchestrator import MasterOrchestrator, run_note

CONTRACT = {
    "entities": [
        {"name": "Kitap", "table": "books", "fields": [{"name": "title"}, {"name": "author"}]},
        {"name": "Ödünç", "table": "loans", "fields": [{"name": "user_id", "type": "integer"},
                                                       {"name": "book_id", "type": "integer"}]}],
    "endpoints": [
        {"method": "POST", "path": "/register", "request": ["username", "password"]},
        {"method": "POST", "path": "/login", "request": ["username", "password"], "response": "token"},
        {"method": "POST", "path": "/books", "request": ["title", "author"]},
        {"method": "GET", "path": "/books"},
        {"method": "POST", "path": "/loans", "request": ["book_id"]},
        {"method": "GET", "path": "/loans"}]}

# The parts of the 2 Dec page that broke it
BROKEN_PAGE = """<!DOCTYPE html><html><head><title>Kütüphane</title></head><body><main>
<script>
async function login(username, password) {
  const r = await fetch('/login', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                   body: JSON.stringify({ username, password })});
}
async function register(registerUsername, registerPassword) {
  const r = await fetch('/register', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                      body: JSON.stringify({ registerUsername, registerPassword })});
}
async function loadBooks() { const r = await fetch('/books'); }
</script></main></body></html>"""

GOOD_PAGE = """<!DOCTYPE html><html><head><title>Kütüphane</title></head><body><main>
<script>
const h = () => ({'Content-Type': 'application/json', 'Authorization': 'Bearer ' + localStorage.getItem('token')});
fetch('/register', {method: 'POST', headers: h(), body: JSON.stringify({ username: u, password: p })});
fetch('/login', {method: 'POST', headers: h(), body: JSON.stringify({ username: u, password: p })});
fetch('/books', {headers: h()}); fetch('/books', {method: 'POST', headers: h(), body: JSON.stringify(b)});
fetch('/loans', {headers: h()}); fetch('/loans', {method: 'POST', headers: h(), body: JSON.stringify(l)});
</script></main></body></html>"""


def filled_backend():
    code = scaffold.backend_skeleton(CONTRACT)
    stub = '    raise HTTPException(501, "not implemented")\n'
    bodies = {
        "post_books": "    user = current_user(authorization)\n    return insert('books', {'title': body.title, 'author': body.author, 'user_id': user['id']})\n",
        "get_books": "    current_user(authorization)\n    return query('SELECT * FROM books')\n",
        "post_loans": "    user = current_user(authorization)\n    return insert('loans', {'book_id': body.book_id, 'user_id': user['id']})\n",
        "get_loans": "    user = current_user(authorization)\n    return query('SELECT * FROM loans WHERE user_id = ?', (user['id'],))\n",
    }
    for func, body in bodies.items():
        start = code.index(f"def {func}(")
        cut = code.index(stub, start)
        code = code[:cut] + body + code[cut + len(stub):]
    return code


class TestCheckPage(unittest.TestCase):

    def test_the_2_dec_page_problems_are_found(self):
        problems = page_scaffold.check_page(BROKEN_PAGE, CONTRACT)
        text = " | ".join(problems)
        self.assertIn("registerUsername", text)
        self.assertIn("Authorization", text)
        self.assertIn("POST /loans", text)
        self.assertNotIn("/login isteği", text)  # login sent the right keys

    def test_usable_page_has_no_problems(self):
        self.assertEqual(page_scaffold.check_page(GOOD_PAGE, CONTRACT), [])

    def test_missing_page(self):
        self.assertEqual(page_scaffold.check_page(None, CONTRACT), ["sayfa yok"])


class TestMasterPage(unittest.TestCase):

    def test_page_embeds_the_contract_and_the_auth_flow(self):
        page = page_scaffold.page_skeleton(CONTRACT, "Kütüphane <Ödünç>")
        self.assertIn("<title>Kütüphane &lt;Ödünç&gt;</title>", page)
        self.assertIn('"path": "/loans"', page)
        self.assertIn('headers["Authorization"] = "Bearer " + token', page)
        self.assertIn('api("POST", "/register", { username:', page)
        self.assertNotIn("__CONTRACT__", page)

    def test_contract_text_cannot_close_the_script(self):
        contract = {"endpoints": [{"method": "GET", "path": "/x", "description": "</script><b>"}]}
        page = page_scaffold.page_skeleton(contract, "T")
        self.assertEqual(page.count("</script>"), 1)

    def test_backend_serves_index_html_first(self):
        files = {"backend.py": filled_backend(), "ui_task_fe_1.html": "<html>ajan</html>",
                 "index.html": page_scaffold.page_skeleton(CONTRACT, "Kütüphane")}
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                Path(tmp, name).write_text(text, encoding="utf-8")
            result = smoke_test.run_smoke_test(Path(tmp), CONTRACT)
        self.assertEqual(result["status"], "PASSED", result)


class TestStartAndZip(unittest.TestCase):

    def test_main_block_is_added_once(self):
        code = scaffold.ensure_main_block(filled_backend())
        self.assertIn('if __name__ == "__main__"', code)
        self.assertEqual(scaffold.ensure_main_block(code), code)
        self.assertEqual(scaffold.ensure_main_block("x = 1\n"), "x = 1\n")  # not a FastAPI app
        compile(code, "backend.py", "exec")

    def test_run_note_names_the_backend_and_tests(self):
        note = run_note("Kütüphane", "backend_task_be_1.py", ["test_task_qa_1.py"])
        self.assertIn("python backend_task_be_1.py", note)
        self.assertIn("http://127.0.0.1:8000", note)
        self.assertIn("python -m pytest test_task_qa_1.py", note)

    def test_zip_takes_files_from_disk_without_runtime_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "backend.py").write_text("repaired", encoding="utf-8")
            Path(tmp, "app.db").write_bytes(b"x")
            Path(tmp, "__pycache__").mkdir()
            Path(tmp, "__pycache__", "b.pyc").write_bytes(b"x")
            Path(tmp, "database").mkdir()
            Path(tmp, "database", "schema.sql").write_text("CREATE TABLE t (id INTEGER);", encoding="utf-8")
            rows = run_export.workspace_files(tmp)
        self.assertEqual(sorted(r["file"] for r in rows), ["backend.py", "database/schema.sql"])
        self.assertEqual(rows[0]["content"], "repaired")
        self.assertEqual(run_export.workspace_files(None), [])


class FakeAgent(BaseAgent):
    def __init__(self, name, specialty, files):
        super().__init__(agent_id=name.lower(), name=name, model_name="fake:1b",
                         capability_profile=AgentCapabilityProfile(90, 90, 90, [specialty]))
        self.files = files

    def execute_task(self, task):
        self.status = AgentStatus.IDLE
        return TaskResult(task_id=task["task_id"], agent_id=self.agent_id, status="SUCCESS",
                          output_artifacts={"files": [{"filename": n, "content": c} for n, c in self.files.items()],
                                            "generation_mode": "ollama"},
                          logs=[], execution_time_seconds=0.0)


class TestRunDeliversAWorkingPage(unittest.TestCase):

    def run_engine(self, page):
        evaluator = CapabilityEvaluator()
        evaluator.register_agent(FakeAgent("Be", "backend", {"backend_task_be_1.py": filled_backend()}))
        evaluator.register_agent(FakeAgent("Fe", "frontend", {"ui_task_fe_1.html": page}))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        orch = MasterOrchestrator(evaluator=evaluator, persist=False, write_artifacts=True, workspace_root=tmp.name)
        orch.analyzer.decompose = lambda text, title: {
            "requirement_id": "r", "project_title": title, "raw_requirement": text, "total_tasks": 2,
            "shared_contract": CONTRACT,
            "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND", "description": "api",
                       "dependencies": [], "required_specialty": "backend"},
                      {"task_id": "task-fe-1", "title": "Sayfa", "category": "FRONTEND", "description": "page",
                       "dependencies": [], "required_specialty": "frontend"}]}
        with patch.dict(os.environ, {"MASTER_SMOKE_TEST": "false"}):
            report = orch.process_requirement("Kütüphane", "Kütüphane")
        return report, Path(report["workspace_path"])

    def test_broken_agent_page_gets_the_master_page_and_a_run_note(self):
        report, ws = self.run_engine(BROKEN_PAGE)
        self.assertEqual(report["page_check"]["source"], "master")
        self.assertTrue((ws / "index.html").exists())
        self.assertTrue((ws / "ui_task_fe_1.html").exists())  # the agent's page stays
        self.assertIn("python backend_task_be_1.py", (ws / "NASIL_CALISTIRILIR.md").read_text(encoding="utf-8"))

    def test_usable_agent_page_is_kept(self):
        report, ws = self.run_engine(GOOD_PAGE)
        self.assertEqual(report["page_check"]["source"], "agent")
        self.assertFalse((ws / "index.html").exists())


class TestPlannerRules(unittest.TestCase):

    def test_prompt_asks_for_link_tables_and_my_list(self):
        text = PROMPT.format(max_tasks=10, title="t", requirement="r")
        self.assertIn("lists\n  the logged-in user's own rows", text)
        self.assertIn("user_id is never a request field", text)

    def test_user_id_is_removed_from_requests_and_users(self):
        contract = RequirementsAnalyzer.normalize_contract({
            "entities": [{"name": "User", "table": "users", "fields": ["username", "user_id"]},
                         {"name": "Event", "table": "events", "fields": ["title", "user_id"]}],
            "endpoints": [{"method": "POST", "path": "/events/{id}/attend", "request": ["user_id", "note"]}]})
        users = next(e for e in contract["entities"] if e["table"] == "users")
        events = next(e for e in contract["entities"] if e["table"] == "events")
        self.assertEqual([f["name"] for f in users["fields"]], ["username"])
        self.assertIn("user_id", [f["name"] for f in events["fields"]])
        attend = next(ep for ep in contract["endpoints"] if ep["path"].endswith("/attend"))
        self.assertEqual(attend["request"], ["note"])


if __name__ == "__main__":
    unittest.main()

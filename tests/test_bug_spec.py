"""
S5 (17 Dec): what the instructor's bug reporting specification showed the Master missed.

The agents' backend of run-8cad62e7 answered 200 instead of 201, crashed when search and severity were given
together ("WHERE ... WHERE") and when severity was left out, and listed the recent bugs by severity; the smoke
test saw none of it because the document's request example ("1. Open the login page. 2. ...") looked like a
heading and cut the endpoint's text. The test file imported a module that does not exist; the page searched
with ?name= and wrote names with innerHTML. These tests use a short document in the same shape.
"""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from src.agents.testing_agent import drop_unused_backend_imports, validate_test_code, ModelOutputError
from src.master import analyzer, contract_completion, page_scaffold, scaffold, spec_reader
from src.master.orchestrator import repair_test_imports

SPEC = """Issue Tracker Specification

1. Introduction
A small web application to record issues and search them. No authentication is required.

2. Data
Table issues: id, title (max 120), details (max 1000), level (required; one of: urgent, major, minor).

3. Interface Requirements (REST API)
All requests and responses use JSON.

3.1 Report an issue POST /api/issues
Request body:
{ "title": "Save button does nothing", "details": "1. Open the form. 2. Type a title. 3. Click Save. Nothing happens.", "level": "urgent" }

Case Status Response body
Saved 201 Created { "id": 4, "title": "Save button does nothing", "details": "1. Open the form. ...", "level": "urgent", "created_at": "2026-12-10T10:15:00Z" }
Empty title 400 Bad Request { "error": "Title cannot be empty." }
Title too long 400 Bad Request { "error": "Title must be 120 characters or fewer." }
Empty details 400 Bad Request { "error": "Details cannot be empty." }
Level missing or not one of the three values 400 Bad Request { "error": "Please choose a level." }
Duplicate title 409 Conflict { "error": "An issue with this title already exists." }

3.2 Search issues GET /api/issues?search=<text>&level=<level>
- search is optional. When given, it is trimmed and matched as a case-insensitive "contains" on the issue title.
- level is optional. When given, it must be one of urgent, major, minor; otherwise the response is 400 Bad Request
with { "error": "Level must be one of: urgent, major, minor." }.
- When both are given, both conditions must match.
- Response 200 OK, sorted by level (urgent, major, minor) and then alphabetically by title:
{ "count": 1, "issues": [ { "id": 4, "title": "Save button does nothing", "details": "...", "level": "urgent", "created_at": "2026-12-10T10:15:00Z" } ] }

3.3 Recent issues GET /api/issues/recent
- Response 200 OK: the 5 most recently reported issues, newest first, in the same format as 3.2.

4. Out of Scope
- Editing or deleting issues
"""


def _contract():
    return contract_completion.complete_contract({}, SPEC, "Issue Tracker")


def _endpoint(contract, method, path):
    return next(e for e in contract["endpoints"] if e["method"] == method and e["path"] == path)


class SpecReadingTests(unittest.TestCase):
    def test_numbered_steps_inside_the_request_example_are_not_a_heading(self):
        post = next(e for e in spec_reader.read_spec(SPEC)["endpoints"] if e["method"] == "POST")
        self.assertEqual(post["status"], 201)
        self.assertEqual(post["request"], ["title", "details", "level"])
        self.assertIn("created_at", post["response_fields"])

    def test_list_order_by_level_then_title_and_search_on_the_title(self):
        get = _endpoint(_contract(), "GET", "/api/issues")
        self.assertEqual(get["rank"], {"field": "level", "values": ["urgent", "major", "minor"]})
        self.assertEqual(get["order"], "main")
        self.assertEqual(get["search_on"], "main")
        self.assertEqual(get["envelope"]["list"], "issues")

    def test_recent_list_is_newest_first_in_the_same_envelope(self):
        recent = _endpoint(_contract(), "GET", "/api/issues/recent")
        self.assertEqual((recent["order"], recent["limit"]), ("newest", 5))
        self.assertEqual(recent["envelope"]["list"], "issues")

    def test_missing_level_uses_the_documents_message(self):
        rules = [r for r in _contract()["checks"] if r["field"] == "level"]
        self.assertTrue(rules)
        self.assertTrue(all(r["message"] == "Please choose a level." for r in rules), rules)


class MasterBackendTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        folder = Path(tempfile.mkdtemp())  # like the other app tests: Windows keeps app.db open until exit
        path = folder / "backend.py"
        path.write_text(scaffold.complete_backend(_contract()), encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, cwd)
        spec = importlib.util.spec_from_file_location(f"issue_backend_{id(self)}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.client = TestClient(module.app, raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def add(self, title, level, details="d"):
        return self.client.post("/api/issues", json={"title": title, "details": details, "level": level})

    def test_save_trims_every_text_and_answers_201(self):
        resp = self.add("  Crash  ", "major", details="  Closes.  ")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual((resp.json()["title"], resp.json()["details"]), ("Crash", "Closes."))

    def test_missing_level_is_400_with_the_documents_message(self):
        resp = self.client.post("/api/issues", json={"title": "A", "details": "d"})
        self.assertEqual((resp.status_code, resp.json()), (400, {"error": "Please choose a level."}))

    def test_combined_search_order_and_bad_filter(self):
        for title, level in (("Save fails", "minor"), ("Save button does nothing", "urgent"), ("Login slow", "urgent"),
                             ("Zebra", "major")):
            self.assertEqual(self.add(title, level).status_code, 201)
        self.add("Other", "minor", details="the save page")  # 'save' only in the details: not a match
        both = self.client.get("/api/issues", params={"search": " SAVE ", "level": "urgent"}).json()
        self.assertEqual([i["title"] for i in both["issues"]], ["Save button does nothing"])
        every = self.client.get("/api/issues").json()["issues"]
        self.assertEqual([i["level"] for i in every], ["urgent", "urgent", "major", "minor", "minor"])
        self.assertEqual([i["title"] for i in every][:2], ["Login slow", "Save button does nothing"])
        bad = self.client.get("/api/issues", params={"level": "huge"})
        self.assertEqual((bad.status_code, bad.json()), (400, {"error": "Level must be one of: urgent, major, minor."}))
        recent = self.client.get("/api/issues/recent").json()["issues"]
        self.assertEqual(recent[0]["title"], "Other")


class TestFileRepairTests(unittest.TestCase):
    BACKEND = {"code_under_test": {"backend_task_be_1.py": "from fastapi import FastAPI\napp = FastAPI()\n"}}
    TEST = ("from fastapi.testclient import TestClient\nfrom backend_task_be_1 import app\n"
            "from backend_task_be_1.models import Bug\n\nclient = TestClient(app)\n\n"
            "def test_list():\n    assert client.get('/api/bugs').status_code == 200\n")

    def test_unused_import_of_a_missing_submodule_is_removed(self):
        from src.agents.testing_agent import backend_defined_names
        code, removed = drop_unused_backend_imports(self.TEST, backend_defined_names(self.BACKEND))
        self.assertEqual(removed, ["from backend_task_be_1.models import Bug"])
        self.assertNotIn("models", code)
        validate_test_code(code, backend_defined_names(self.BACKEND))

    def test_a_used_one_is_kept_and_rejected(self):
        from src.agents.testing_agent import backend_defined_names
        used = self.TEST + "\ndef test_model():\n    assert Bug\n"
        code, removed = drop_unused_backend_imports(used, backend_defined_names(self.BACKEND))
        self.assertEqual(removed, [])
        with self.assertRaises(ModelOutputError):
            validate_test_code(code, backend_defined_names(self.BACKEND))

    def test_master_repairs_the_file_before_it_is_written(self):
        files = [{"filename": "test_task_qa_1.py", "content": self.TEST}]
        changes = repair_test_imports("TESTING", files, self.BACKEND)
        self.assertTrue(changes)
        self.assertNotIn("models", files[0]["content"])
        self.assertEqual(repair_test_imports("BACKEND", files, self.BACKEND), [])


class PageChecksTests(unittest.TestCase):
    def test_wrong_query_name_and_raw_html_are_found(self):
        page = ("<html><body><script>fetch('/api/issues?title=' + q).then(r => r.json()).then(d => {"
                "list.innerHTML += `<li>${d.title}</li>`; });"
                "fetch('/api/issues', {method: 'POST', body: JSON.stringify({title: t})});"
                "fetch('/api/issues/recent');</script></body></html>")
        problems = page_scaffold.spec_page_problems(page, _contract())
        self.assertTrue(any("?title=" in p and "?search=" in p for p in problems), problems)
        self.assertTrue(any("innerHTML" in p for p in problems), problems)

    def test_plain_text_page_with_the_right_query_passes(self):
        page = ("<script>fetch('/api/issues?search=' + q + '&level=' + l).then(r => r.json()).then(d => {"
                "list.innerHTML = ''; li.textContent = d.title; });</script>")
        self.assertEqual(page_scaffold.spec_page_problems(page, _contract()), [])

    def test_masters_own_page_has_no_problems(self):
        contract = _contract()
        self.assertEqual(page_scaffold.check_page(page_scaffold.page_skeleton(contract, "Issue Tracker", SPEC), contract), [])


class PlannerTextTests(unittest.TestCase):
    def test_a_long_pdf_text_is_condensed_before_it_is_cut(self):
        words = "\n\n\n\n\n".join(f"word{i}" for i in range(2800))  # PDF: one word per line, blank lines
        text = SPEC.replace("4. Out of Scope", words + "\n\n4. Out of Scope")
        self.assertGreater(len(text), analyzer.max_requirement_chars())
        planned = analyzer.planner_text(text)
        self.assertLessEqual(len(planned), analyzer.max_requirement_chars())
        self.assertIn("word2799", planned)  # the end survived: blank lines were removed, not the text

    def test_a_short_requirement_is_unchanged(self):
        self.assertEqual(analyzer.planner_text("Kitap ekle\n\nlistele"), "Kitap ekle\n\nlistele")


if __name__ == "__main__":
    unittest.main()

"""
S5 (11 Dec): a written specification is built as it is written.

The instructor's sample brief (an SRS for a two-page library app) states its endpoints, status codes, error
bodies, screens and messages, says there is no login and lists what is out of scope. The Master used to add
sign-up / log-in, extra fields, borrowing and deleting (words from the out-of-scope list), and a Turkish page.
These tests use a synthetic brief in the same style (not the instructor's text).
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from src.master import contract_completion as cc
from src.master import document_reader as dr
from src.master import page_scaffold, scaffold, smoke_test, spec_page, spec_reader
from src.master.analyzer import RequirementsAnalyzer

SPEC = """--- Ekli belge: notes_spec.pdf ---
Software  Requirements  Specification
Simple  Recipe  Box  System  (SRB)
1. Introduction
The system lets a cook save recipe names and search for them. It has exactly two pages: Add Recipe and
Find Recipes. There are no user roles or logins.
2. Users
One kind of user. No authentication is required.
3. Functional Requirements
FR-1 Both pages show a navigation bar; the current page is highlighted.
FR-2 Saving shows "Recipe saved." and a list of the 5 newest recipes.
4. Data
Table recipes: id, name (max 120 characters, unique, case-insensitive), created_at.
5. API
5.1 Add a recipe
POST /api/recipes
Request body: { "name": "Lentil Soup" }
Case Status Response body
Saved 201 Created { "id": 4, "name": "Lentil Soup", "created_at": "2026-12-10T10:15:00Z" }
Empty name 400 Bad Request { "error": "Recipe name cannot be empty." }
Name too long 400 Bad Request { "error": "Recipe name must be 120 characters or fewer." }
Duplicate name 409 Conflict { "error": "This recipe already exists." }
5.2 Find recipes
GET /api/recipes?search=<text>
- Response 200 OK, sorted by name: { "count": 1, "recipes": [ { "id": 4, "name": "Lentil Soup", "created_at": "2026-12-10T10:15:00Z" } ] }
5.3 Newest recipes
GET /api/recipes/newest
- Response 200 OK: the 5 newest recipes, in the same format as 5.2.
6. Out of Scope
The following are not part of this version:
- User accounts, login, or roles
- Editing or deleting recipes
- Ingredients, ratings, authors or any field other than the name
- Borrowing or sharing recipes
--- Belge sonu ---"""

PLANNER = {  # what qwen2.5:7b answered for a brief like this (paths without /api, a Turkish label)
    "kind": "data",
    "entities": [{"name": "Recipe", "table": "recipes", "label": "Tarifler", "visibility": "shared",
                  "fields": [{"name": "id", "type": "integer"}, {"name": "name", "type": "text"},
                             {"name": "author", "type": "text"}]}],
    "endpoints": [{"method": "POST", "path": "/recipes", "description": "add a recipe", "request": ["name"]},
                  {"method": "GET", "path": "/recipes", "description": "search recipes", "request": ["name"]},
                  {"method": "GET", "path": "/recipes/newest", "description": "newest recipes"},
                  {"method": "POST", "path": "/register", "request": ["username", "password"]},
                  {"method": "POST", "path": "/login", "request": ["username", "password"]}],
    "rules": ["a recipe with the same name already exists (409)", "recipe name cannot be empty (400)"],
}

GOOD_ENDPOINTS = {
    "post_api_recipes": (
        "    name = (body.name or '').strip()\n"
        "    if not name:\n"
        "        raise HTTPException(400, 'Recipe name cannot be empty.')\n"
        "    if len(name) > 120:\n"
        "        raise HTTPException(400, 'Recipe name must be 120 characters or fewer.')\n"
        "    if query('SELECT id FROM recipes WHERE lower(name) = lower(?)', (name,)):\n"
        "        raise HTTPException(409, 'This recipe already exists.')\n"
        "    row = insert('recipes', {'name': name, 'created_at': datetime.now(timezone.utc).isoformat()})\n"
        "    return {'id': row['id'], 'name': row['name'], 'created_at': row['created_at']}\n"),
    "get_api_recipes": (
        "    rows = query('SELECT id, name, created_at FROM recipes WHERE lower(name) LIKE ? ORDER BY lower(name)',\n"
        "                 ('%' + (search or '').strip().lower() + '%',))\n"
        "    return {'count': len(rows), 'recipes': rows}\n"),
    "get_api_recipes_newest": (
        "    rows = query('SELECT id, name, created_at FROM recipes ORDER BY id DESC LIMIT 5')\n"
        "    return {'count': len(rows), 'recipes': rows}\n"),
}


def fill(code, bodies):
    import re
    for name, body in bodies.items():
        code = re.sub(r"(def " + name + r"\(.*?\):\n)    # TODO.*?\n    raise HTTPException\(501, \"not implemented\"\)\n",
                      lambda m: m.group(1) + body, code, flags=re.S)
    return code


def contract():
    normalized = RequirementsAnalyzer.normalize_contract(PLANNER)
    return cc.complete_contract(normalized, SPEC, "Simple Recipe Box System")


class SpecReaderTest(unittest.TestCase):
    def test_reads_endpoints_statuses_shapes_and_errors(self):
        spec = spec_reader.read_spec(SPEC)
        self.assertTrue(spec["is_spec"])
        self.assertEqual([(e["method"], e["path"]) for e in spec["endpoints"]],
                         [("POST", "/api/recipes"), ("GET", "/api/recipes"), ("GET", "/api/recipes/newest")])
        post, search, newest = spec["endpoints"]
        self.assertEqual(post["status"], 201)
        self.assertEqual(post["errors"], [400, 409])
        self.assertEqual(post["request"], ["name"])
        self.assertEqual(search["query"], ["search"])
        self.assertEqual(search["envelope"], {"list": "recipes", "count": "count"})
        self.assertEqual(newest["envelope"], search["envelope"])  # "in the same format as 5.2"
        self.assertEqual(newest["response_fields"], ["id", "name", "created_at"])
        self.assertEqual(spec["error_key"], "error")
        self.assertTrue(spec["no_auth"])
        self.assertEqual(spec["lang"], "en")

    def test_reads_the_documents_error_messages(self):
        post = spec_reader.read_spec(SPEC)["endpoints"][0]
        self.assertEqual(post["messages"], [
            {"status": 400, "case": "Empty name", "message": "Recipe name cannot be empty.", "kind": "empty"},
            {"status": 400, "case": "Name too long", "message": "Recipe name must be 120 characters or fewer.",
             "kind": "too_long", "limit": 120},
            {"status": 409, "case": "Duplicate name", "message": "This recipe already exists.", "kind": "duplicate"}])

    def test_out_of_scope_words_are_removed(self):
        scope = spec_reader.scope_text(SPEC)
        self.assertNotIn("Borrowing", scope)
        self.assertNotIn("deleting", scope)
        self.assertIn("POST /api/recipes", scope)

    def test_no_login_and_language_in_short_requests(self):
        self.assertTrue(spec_reader.says_no_auth("Giriş yapmadan herkesin kullanabileceği bir not defteri"))
        self.assertTrue(spec_reader.says_no_auth("A to-do app. No login is needed."))
        self.assertTrue(spec_reader.says_no_auth("Görev takibi.\nKapsam dışı:\n- Kullanıcı girişi\n2. Ekran"))
        self.assertFalse(spec_reader.says_no_auth("Kullanıcılar kayıt olup giriş yapsın, kitap ödünç alsın."))
        self.assertFalse(spec_reader.says_no_auth("Users sign up and log in to post recipes."))
        self.assertEqual(spec_reader.language("Kütüphane sistemi istiyorum"), "tr")
        self.assertEqual(spec_reader.language("A simple to-do app for the team"), "en")
        self.assertFalse(spec_reader.read_spec("kütüphane uygulaması, kitap ekle ve listele")["is_spec"])

    def test_condensed_joins_pdf_word_lines(self):
        text = "The\n\nsystem\n\nlets staff\n\nrecord titles.\n\n1. Next\n- item"
        self.assertEqual(spec_reader.condensed(text), "The system lets staff record titles.\n\n1. Next\n- item")

    def test_brief_typed_into_the_box_is_read_the_same_way(self):
        typed = SPEC.split("\n", 1)[1].rsplit("\n", 1)[0]  # pasted into the box, no attachment
        self.assertEqual(dr.requirement_title(typed, []), "Simple Recipe Box System")
        normalized = RequirementsAnalyzer.normalize_contract(PLANNER)
        from_box = cc.complete_contract(normalized, dr.compose_requirement(typed, []), "Simple Recipe Box System")
        self.assertEqual(from_box, contract())
        self.assertEqual(dr.requirement_title("Kütüphane sistemi istiyorum, kitap ekle", []),
                         "Kütüphane sistemi istiyorum, kitap ekle")

    def test_english_document_title(self):
        doc = dr.DocumentText(name="notes_spec.pdf", kind="pdf", text=SPEC.split("\n", 1)[1], pages=1)
        self.assertEqual(dr.requirement_title("", [doc]), "Simple Recipe Box System")


class SpecContractTest(unittest.TestCase):
    def test_contract_is_exactly_the_documented_api(self):
        c = contract()
        self.assertTrue(c["spec"])
        self.assertEqual(c["lang"], "en")
        self.assertEqual(c["error_key"], "error")
        self.assertEqual([(e["method"], e["path"]) for e in c["endpoints"]],
                         [("POST", "/api/recipes"), ("GET", "/api/recipes"), ("GET", "/api/recipes/newest")])
        self.assertEqual(c["endpoints"][1]["request"], ["search"])
        self.assertEqual(c["endpoints"][0]["status"], 201)
        entity = c["entities"][0]
        self.assertEqual([f["name"] for f in entity["fields"]], ["id", "name", "created_at"])  # no author, no user_id
        self.assertEqual(entity["label"], "Recipes")
        self.assertEqual(len(c["entities"]), 1)  # no users, no loans
        self.assertEqual(c["rules"], PLANNER["rules"])

    def test_contract_without_planner_answer(self):
        c = cc.complete_contract({}, SPEC, "x")
        self.assertEqual([(e["method"], e["path"]) for e in c["endpoints"]],
                         [("POST", "/api/recipes"), ("GET", "/api/recipes"), ("GET", "/api/recipes/newest")])

    def test_agents_context_has_no_document_excerpts(self):
        c = contract()
        self.assertTrue(all(ep.get("spec") for ep in c["endpoints"]))
        stripped = cc.strip_spec_details(c)
        self.assertFalse(any(ep.get("spec") for ep in stripped["endpoints"]))
        self.assertTrue(all(ep.get("spec") for ep in c["endpoints"]))  # the input is not changed

    def test_typed_request_without_login_has_no_sign_in(self):
        planner = {"entities": [{"name": "Note", "table": "notes", "fields": [{"name": "content"}]}],
                   "endpoints": [{"method": "POST", "path": "/notes", "request": ["content"]},
                                 {"method": "GET", "path": "/notes"}]}
        c = cc.complete_contract(RequirementsAnalyzer.normalize_contract(planner),
                                 "Giriş yapmadan herkesin kullanabileceği bir not defteri istiyorum.", "Not defteri")
        paths = [e["path"] for e in c["endpoints"]]
        self.assertNotIn("/register", paths)
        self.assertNotIn("/login", paths)
        self.assertNotIn("spec", c)

    def test_typed_request_with_users_keeps_sign_in(self):
        planner = {"entities": [{"name": "Book", "table": "books", "fields": [{"name": "title"}]}],
                   "endpoints": [{"method": "POST", "path": "/books", "request": ["title"]},
                                 {"method": "GET", "path": "/books"}]}
        c = cc.complete_contract(RequirementsAnalyzer.normalize_contract(planner),
                                 "Kütüphane: kullanıcılar kayıt olup giriş yapsın, kitap ödünç alıp iade etsin.", "")
        paths = [e["path"] for e in c["endpoints"]]
        self.assertIn("/register", paths)
        self.assertIn("/login", paths)


class TypedRequestTest(unittest.TestCase):
    """11 Dec: a short typed request is also built as asked: sign-in, fields and language only as written."""

    def test_sign_in_only_when_the_request_needs_it(self):
        needs = ["Kütüphane: kullanıcılar kayıt olup giriş yapsın", "Kitap ödünç sistemi", "Veteriner randevu sistemi",
                 "Kafe sipariş sistemi", "Etkinliklere katılım", "Görevlerimi takip edeyim", "Kişisel harcama takibi",
                 "A to-do app where each user sees their own tasks", "Members log in and post recipes"]
        plain = ["Yapılacaklar listesi: görev ekle, sil", "Not defteri, not ekle ve ara", "Ürün stok takip sistemi",
                 "Gelir gider takibi, veri girişi kolay olsun", "Ürünlerimizi listeleyen katalog", "Hesap makinesi",
                 "A simple to-do app; tasks listed in alphabetical order", "Giriş yapmadan kitap ödünç alınsın"]
        for text in needs:
            self.assertTrue(spec_reader.wants_auth(text), text)
        for text in plain:
            self.assertFalse(spec_reader.wants_auth(text), text)

    def english_todo(self):
        planner = {"entities": [{"name": "Task", "table": "tasks", "label": "Görevler",
                                 "fields": [{"name": "title", "type": "text"}, {"name": "completed", "type": "integer"}]}],
                   "endpoints": [{"method": "POST", "path": "/tasks", "request": ["title"]},
                                 {"method": "GET", "path": "/tasks", "request": ["title"]},
                                 {"method": "PUT", "path": "/tasks/{id}", "request": ["completed"]},
                                 {"method": "DELETE", "path": "/tasks/{id}"}]}
        return cc.complete_contract(RequirementsAnalyzer.normalize_contract(planner),
                                    "A simple to-do app where I can add tasks, mark them as done and delete them.",
                                    "To-do")

    def test_english_request_gets_an_english_app_without_extras(self):
        c = self.english_todo()
        self.assertEqual(c["lang"], "en")
        self.assertNotIn("spec", c)
        paths = [f"{e['method']} {e['path']}" for e in c["endpoints"]]
        self.assertNotIn("POST /register", paths)
        self.assertIn("POST /tasks/{id}/complete", paths)
        task = next(e for e in c["entities"] if e["table"] == "tasks")
        self.assertEqual(task["label"], "Tasks")
        self.assertNotIn("due_date", [f["name"] for f in task["fields"]])  # not asked for
        html = page_scaffold.page_skeleton(c, "To-do")
        self.assertIn('<html lang="en">', html)
        data = json.loads(html.split("const APP = ", 1)[1].split(";\nconst T", 1)[0])
        self.assertEqual(data["views"][0]["list"], "/tasks")  # the list with its buttons under the form
        self.assertEqual(data["values"]["tamamlandı"], "done")
        self.assertEqual(page_scaffold.ui_brief(c), "")  # no Turkish screen plan for the agent

    def test_english_request_answers_in_english(self):
        c = self.english_todo()
        code = scaffold.complete_backend(c)
        self.assertNotIn("def register(", code)
        folder = Path(tempfile.mkdtemp())
        (folder / "backend.py").write_text(code, encoding="utf-8")
        result = smoke_test.run_smoke_test(folder, c)
        self.assertEqual(result["status"], "PASSED", result)
        cwd = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, cwd)
        spec = importlib.util.spec_from_file_location(f"en_backend_{id(self)}", folder / "backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        from fastapi.testclient import TestClient
        client = TestClient(module.app)
        self.assertEqual(client.post("/tasks", json={"title": " "}).json()["detail"], "title cannot be empty")
        self.assertEqual(client.delete("/tasks/99").json()["detail"], "Task not found")

    def test_english_frontend_prompt(self):
        from src.agents.frontend_agent import FrontendAgent
        task = {"title": "UI", "description": "page", "context_artifacts": {"shared_contract": self.english_todo()}}
        prompt = FrontendAgent.__new__(FrontendAgent).build_prompt(task)
        self.assertIn('<html lang="en">', prompt)
        self.assertIn("the user's requirement", prompt)
        self.assertIn("MUST LOAD", prompt)

    def test_turkish_request_keeps_the_turkish_app(self):
        planner = {"entities": [{"name": "Book", "table": "books", "fields": [{"name": "title"}]}],
                   "endpoints": [{"method": "POST", "path": "/books", "request": ["title"]},
                                 {"method": "GET", "path": "/books"}]}
        c = cc.complete_contract(RequirementsAnalyzer.normalize_contract(planner), "Kitap listesi: kitap ekle", "Kitap")
        self.assertEqual(c["lang"], "tr")
        self.assertIn('<html lang="tr">', page_scaffold.page_skeleton(c, "Kitap"))
        from src.agents.frontend_agent import FrontendAgent
        task = {"context_artifacts": {"shared_contract": c}}
        self.assertIsNone(FrontendAgent.spec_language(task))


class SpecRulesTest(unittest.TestCase):
    def test_task_rules_follow_the_specification(self):
        c = contract()
        tasks = RequirementsAnalyzer._tool_rules(RequirementsAnalyzer.normalize_tasks(
            RequirementsAnalyzer._default_tasks()), c)
        by = {t["category"]: t["description"] for t in tasks}
        self.assertIn("SPECIFICATION", by["BACKEND"])
        self.assertNotIn("/register", by["BACKEND"])
        self.assertIn("in English", by["FRONTEND"])
        self.assertNotIn("Turkish", by["FRONTEND"])
        self.assertIn("API SPECIFICATION", by["TESTING"])

    def test_orchestrator_gives_the_document_to_the_builders(self):
        from src.agents.base_agent import TaskCategory
        from src.master.orchestrator import API_SPEC_HEADER, SPEC_HEADER, spec_block
        c = contract()
        self.assertIn(SPEC_HEADER, spec_block(TaskCategory.BACKEND, c, SPEC))
        self.assertIn("Recipe saved.", spec_block(TaskCategory.FRONTEND, c, SPEC))
        qa = spec_block(TaskCategory.TESTING, c, SPEC)
        self.assertIn(API_SPEC_HEADER, qa)
        self.assertIn("This recipe already exists.", qa)
        self.assertNotIn("Out of Scope", qa)
        self.assertEqual(spec_block(TaskCategory.DATABASE, c, SPEC), "")
        self.assertEqual(spec_block(TaskCategory.BACKEND, {"endpoints": []}, SPEC), "")

    def test_frontend_prompt_speaks_the_documents_language(self):
        from src.agents.frontend_agent import FrontendAgent
        task = {"title": "UI", "description": "SPECIFICATION ...",
                "context_artifacts": {"shared_contract": cc.strip_spec_details(contract())}}
        prompt = FrontendAgent.__new__(FrontendAgent).build_prompt(task)
        self.assertIn('<html lang="en">', prompt)
        self.assertIn("every visible text is English", prompt)
        self.assertNotIn("Giriş Yap", prompt)
        self.assertIn("textContent", prompt)

    def test_testing_agent_accepts_documented_error_cases(self):
        from src.agents.testing_agent import TestingAgent, is_spec
        task = {"context_artifacts": {"shared_contract": cc.strip_spec_details(contract())}}
        self.assertTrue(is_spec(task))
        self.assertIn("API SPECIFICATION", TestingAgent._contract_rules(task))
        self.assertNotIn("Never expect 400/422 for empty strings", TestingAgent._contract_rules(task))

    def test_backend_agent_database_prompt_has_no_users_table(self):
        from src.agents.backend_agent import BackendAgent
        task = {"category": "DATABASE", "title": "Schema", "description": "tables",
                "context_artifacts": {"shared_contract": cc.strip_spec_details(contract())}}
        prompt = BackendAgent.__new__(BackendAgent)._build_prompt(task)
        self.assertIn("no users or tokens tables", prompt)


class SpecBackendTest(unittest.TestCase):
    def setUp(self):
        self.contract = contract()

    def load(self, code):
        folder = Path(tempfile.mkdtemp())
        (folder / "backend.py").write_text(code, encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, cwd)
        spec = importlib.util.spec_from_file_location(f"spec_backend_{id(self)}", folder / "backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        from fastapi.testclient import TestClient
        return module, TestClient(module.app)

    def test_skeleton_uses_the_documents_error_body_and_has_no_sign_in(self):
        code = scaffold.backend_skeleton(self.contract)
        self.assertIn('@app.post("/api/recipes", status_code=201)', code)
        self.assertIn("# SPEC: 5.1 Add a recipe", code)
        self.assertNotIn("def register(", code)
        self.assertNotIn("CREATE TABLE IF NOT EXISTS users", code)
        compact = scaffold.model_skeleton(self.contract)
        self.assertIn("There is no login", compact)
        self.assertIn("ERROR_KEY = 'error'", compact)
        module, client = self.load(fill(code, GOOD_ENDPOINTS))
        self.assertEqual(client.post("/api/recipes", json={"name": "Soup"}).status_code, 201)
        r = client.post("/api/recipes", json={"name": "  "})
        self.assertEqual((r.status_code, r.json()), (400, {"error": "Recipe name cannot be empty."}))
        self.assertEqual(client.post("/api/recipes", content=b"{bad").status_code, 400)
        self.assertEqual(client.get("/api/recipes?search=sou").json()["count"], 1)
        tables = {row[0] for row in module.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("users", tables)
        self.assertEqual(set(module.db.execute("SELECT * FROM recipes").fetchone().keys()),
                         {"id", "name", "created_at"})

    def test_safety_net_answers_in_the_documents_shape(self):
        module, client = self.load(scaffold.complete_backend(self.contract))
        r = client.post("/api/recipes", json={"name": " Soup "})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["name"], "Soup")
        r = client.post("/api/recipes", json={"name": "soup"})
        self.assertEqual((r.status_code, r.json()), (409, {"error": "This recipe already exists."}))
        r = client.post("/api/recipes", json={"name": ""})
        self.assertEqual((r.status_code, r.json()), (400, {"error": "Recipe name cannot be empty."}))
        r = client.post("/api/recipes", json={"name": "x" * 121})
        self.assertEqual((r.status_code, r.json()), (400, {"error": "Recipe name must be 120 characters or fewer."}))
        self.assertEqual(client.post("/api/recipes", json={"name": "y" * 120}).status_code, 201)
        body = client.get("/api/recipes/newest").json()
        self.assertEqual(body["count"], 2)
        self.assertEqual(sorted(r["name"] for r in body["recipes"]), ["Soup", "y" * 120])

    def test_smoke_test_checks_the_documents_statuses_and_shapes(self):
        good = Path(tempfile.mkdtemp())
        (good / "backend.py").write_text(fill(scaffold.backend_skeleton(self.contract), GOOD_ENDPOINTS), encoding="utf-8")
        result = smoke_test.run_smoke_test(good, self.contract)
        self.assertEqual(result["status"], "PASSED", result)

        sloppy = dict(GOOD_ENDPOINTS)
        sloppy["post_api_recipes"] = ("    row = insert('recipes', {'name': body.name})\n"
                                      "    return row\n")
        sloppy["get_api_recipes"] = "    return query('SELECT * FROM recipes')\n"
        code = fill(scaffold.backend_skeleton(self.contract), sloppy).replace(
            '@app.post("/api/recipes", status_code=201)', '@app.post("/api/recipes")')
        bad = Path(tempfile.mkdtemp())
        (bad / "backend.py").write_text(code, encoding="utf-8")
        result = smoke_test.run_smoke_test(bad, self.contract)
        errors = " | ".join(c.get("error") or "" for c in result["checks"] if not c["ok"])
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("201", errors)
        self.assertIn("biçimde değil", errors)

        worded = dict(GOOD_ENDPOINTS)
        worded["post_api_recipes"] = GOOD_ENDPOINTS["post_api_recipes"].replace(
            "'This recipe already exists.'", "'Duplicate'").replace("    if len(name) > 120:\n", "    if False:\n")
        other = Path(tempfile.mkdtemp())
        (other / "backend.py").write_text(fill(scaffold.backend_skeleton(self.contract), worded), encoding="utf-8")
        result = smoke_test.run_smoke_test(other, self.contract)
        errors = " | ".join(c.get("error") or "" for c in result["checks"] if not c["ok"])
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("This recipe already exists.", errors)  # the message the document gives
        self.assertIn("121 karakterlik name kabul edildi", errors)


class SpecPageTest(unittest.TestCase):
    def test_master_page_follows_the_document(self):
        c = contract()
        html = page_scaffold.page_skeleton(c, "Simple Recipe Box System")
        self.assertIn('<html lang="en">', html)
        self.assertNotIn("Giriş", html)
        data = json.loads(html.split("const APP = ", 1)[1].split(";\nconst T", 1)[0])
        kinds = [(v["kind"], v["path"]) for v in data["views"]]
        self.assertEqual(kinds, [("add", "/api/recipes"), ("search", "/api/recipes")])
        self.assertEqual(data["views"][0]["list"], "/api/recipes/newest")
        self.assertEqual(data["views"][0]["saved"], "Recipe saved.")
        self.assertEqual(data["views"][1]["none"], "No recipes found.")
        self.assertEqual(data["envelopes"]["/api/recipes"], {"list": "recipes", "count": "count"})
        self.assertNotIn(".innerHTML = row", html)
        self.assertEqual(page_scaffold.check_page(html, c), [])

    def test_typed_request_keeps_the_usual_page(self):
        html = page_scaffold.page_skeleton({"endpoints": [{"method": "GET", "path": "/books"}]}, "Kütüphane")
        self.assertIn('<html lang="tr">', html)


if __name__ == "__main__":
    unittest.main()

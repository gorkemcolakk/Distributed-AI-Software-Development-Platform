"""
S5 (12 Dec): requirement documents written in many ways. For each one the Master's own backend must answer with the
document's addresses, statuses, messages and rules, and the smoke test must notice a backend that does not.
"""
import importlib.util
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from src.agents.frontend_agent import FrontendAgent
from src.agents.testing_agent import TestingAgent, find_auth_problems, task_auth
from src.agents.api_contract import contract_endpoints
from src.master import browser_check, page_scaffold, scaffold, smoke_test, spec_reader
from src.master.contract_completion import complete_contract, fallback_contract
from tests import spec_documents as docs


class SpecCase(unittest.TestCase):
    def contract(self, text):
        return complete_contract({}, text, text.strip().splitlines()[0].strip("# ")[:40])

    def folder(self, contract, change=None):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        code = scaffold.complete_backend(contract)
        if change:
            changed = code
            for old, new in change:
                self.assertIn(old, changed)
                changed = changed.replace(old, new)
            code = changed
        (folder / "backend.py").write_text(code, encoding="utf-8")
        return folder

    def client(self, contract):
        folder = self.folder(contract)
        spec = importlib.util.spec_from_file_location("app_" + folder.name.replace("-", "_"), folder / "backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.addCleanup(module.db.close)
        return TestClient(module.app, raise_server_exceptions=False)

    def say(self, client, method, path, status, body=None, token=None, answer=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        got = client.request(method, path, json=body, headers=headers)
        self.assertEqual(got.status_code, status, f"{method} {path} {body}: {got.text}")
        if answer is not None:
            self.assertEqual(got.json(), answer)
        return got.json() if got.content else None


class MasterBackendPerDocument(SpecCase):
    def test_every_document_passes_its_own_smoke_test(self):
        for name in [n for n in dir(docs) if n.isupper()]:
            with self.subTest(document=name):
                contract = self.contract(getattr(docs, name))
                result = smoke_test.run_smoke_test(self.folder(contract), contract)
                self.assertEqual(result["status"], "PASSED", [c for c in result["checks"] if not c["ok"]])

    def test_endpoints_in_a_table(self):
        c = self.client(self.contract(docs.ENDPOINT_TABLE))
        self.say(c, "POST", "/api/products", 201, {"name": "Pen", "quantity": 3, "category": "office"})
        self.say(c, "POST", "/api/products", 400, {"name": "", "quantity": 3}, answer={"error": "Name is required."})
        self.say(c, "POST", "/api/products", 400, {"name": "Ink", "quantity": -1},
                 answer={"error": "Quantity cannot be negative."})
        self.say(c, "GET", "/api/products/9", 404, answer={"error": "Product not found."})

    def test_base_url_is_part_of_every_address(self):
        c = self.client(self.contract(docs.BASE_URL))
        self.say(c, "POST", "/api/v1/movies", 201, {"title": "Alien", "year": 1979},
                 answer={"id": 1, "title": "Alien", "year": 1979})
        self.say(c, "DELETE", "/api/v1/movies/1", 204)
        self.assertIn("Movie not found", str(self.say(c, "DELETE", "/api/v1/movies/1", 404)))

    def test_value_rules_in_sentences(self):
        c = self.client(self.contract(docs.RATING_RULES))
        self.say(c, "POST", "/api/reviews", 400, {"book": "Dune", "rating": 9, "comment": "x"},
                 answer={"error": "Rating must be between 1 and 5."})
        self.say(c, "POST", "/api/reviews", 400, {"book": " ", "rating": 3}, answer={"error": "Book is required."})
        self.say(c, "POST", "/api/reviews", 201, {"book": "Dune", "rating": 5, "comment": ""})

    def test_turkish_rules_answer_with_the_documents_sentences(self):
        c = self.client(self.contract(docs.TURKISH_RULES))
        event = {"baslik": "Konser", "kapasite": 100, "tur": "müzik", "tarih": "2099-01-10"}
        self.assertIs(self.say(c, "POST", "/api/etkinlikler", 201, event)["aktif"], True)
        for change, message in (({"kapasite": 900}, "Kapasite 1 ile 500 arasında olmalıdır."),
                                ({"tur": "opera"}, "Tür şunlardan biri olmalı: müzik, spor, tiyatro."),
                                ({"tarih": "2020-01-01"}, "Geçmiş tarih seçilemez."),
                                ({"baslik": " "}, "Başlık zorunludur.")):
            self.say(c, "POST", "/api/etkinlikler", 400, dict(event, **change), answer={"hata": message})

    def test_filters_summary_and_partial_update(self):
        c = self.client(self.contract(docs.FILTER_AND_STATS))
        self.say(c, "POST", "/tasks", 201, {"title": "Write", "priority": "high"})
        self.say(c, "POST", "/tasks", 201, {"title": "Two", "priority": "low"})
        self.assertEqual(self.say(c, "PATCH", "/tasks/1", 200, {"status": "done"})["title"], "Write")
        self.assertEqual([t["title"] for t in self.say(c, "GET", "/tasks?status=todo", 200)], ["Two"])
        self.say(c, "GET", "/tasks/stats", 200, answer={"total": 2, "done": 1, "todo": 1})

    def test_field_table_rules_filters_and_unique_values(self):
        c = self.client(self.contract(docs.FIELD_TABLE))
        book = {"title": "Dune", "author": "H", "price": 10, "genre": "fiction", "isbn": "1"}
        self.say(c, "POST", "/books", 201, book)
        self.say(c, "POST", "/books", 400, dict(book, title="Emma"))  # isbn is unique
        self.say(c, "POST", "/books", 400, dict(book, isbn="2", price=0))
        self.say(c, "POST", "/books", 400, dict(book, isbn="2", genre="cook"))
        self.assertEqual(self.say(c, "GET", "/books?min_price=11", 200), [])
        self.assertEqual(len(self.say(c, "GET", "/books?genre=fiction&min_price=5", 200)), 1)
        self.assertEqual(self.say(c, "PUT", "/books/1", 200, dict(book, title="Dune 2"))["title"], "Dune 2")

    def test_unique_field_answers_with_the_documents_duplicate_message(self):
        text = ("Recipe Box. No login.\nPOST /api/recipes\nRequest: { \"name\": \"Soup\" }\n"
                "Success 201 Created { \"id\": 1, \"name\": \"Soup\" }\n"
                "Duplicate 409 Conflict { \"error\": \"This recipe already exists.\" }\n"
                "GET /api/recipes\n200 OK { \"recipes\": [ { \"id\": 1, \"name\": \"Soup\" } ] }\n"
                "The recipe name is unique.\n")
        c = self.client(self.contract(text))
        self.say(c, "POST", "/api/recipes", 201, {"name": "Soup"})
        self.say(c, "POST", "/api/recipes", 409, {"name": "soup"}, answer={"error": "This recipe already exists."})

    def test_a_big_document_with_linked_tables(self):
        c = self.client(self.contract(docs.CLINIC))
        self.say(c, "POST", "/api/doctors", 201, {"name": "Dr. Kaya", "speciality": "Cardiology"})
        self.say(c, "POST", "/api/patients", 201, {"name": "Ali", "phone": "555"})
        self.say(c, "POST", "/api/rooms", 201, {"number": "101"})
        visit = {"doctor_id": 1, "patient_id": 1, "room_id": 1, "date": "2099-12-20", "time": "10:00"}
        self.say(c, "POST", "/api/appointments", 201, visit)
        self.say(c, "POST", "/api/appointments", 409, visit,
                 answer={"error": "The doctor already has an appointment at this time."})
        self.say(c, "POST", "/api/appointments", 404, dict(visit, doctor_id=7), answer={"error": "Doctor not found."})
        self.assertEqual(self.say(c, "POST", "/api/appointments/1/cancel", 200)["status"], "cancelled")


class SignInAsTheDocumentSays(SpecCase):
    def test_email_sign_in_and_private_totals(self):
        c = self.client(self.contract(docs.EMAIL_SIGN_IN))
        who = {"email": "a@b.com", "password": "secret1"}
        self.say(c, "POST", "/api/auth/register", 201, who, answer={"id": 1, "email": "a@b.com"})
        self.say(c, "POST", "/api/auth/register", 409, who, answer={"error": "Email is already registered."})
        self.say(c, "POST", "/api/auth/login", 401, dict(who, password="bad"),
                 answer={"error": "Invalid email or password."})
        token = self.say(c, "POST", "/api/auth/login", 200, who)["token"]
        lunch = {"title": "Lunch", "amount": 12.5, "date": "2026-12-10"}
        self.say(c, "GET", "/api/expenses", 401)
        self.say(c, "POST", "/api/expenses", 201, lunch, token)
        self.assertEqual(self.say(c, "GET", "/api/expenses", 200, token=token)["total"], 12.5)

    def test_parola_is_a_password_field_and_the_limit_is_per_user(self):
        contract = self.contract(docs.TURKISH_SIGN_IN)
        self.assertEqual(contract["auth"]["password"], "parola")
        c = self.client(contract)
        who = {"ad": "Ali", "eposta": "a@x.com", "parola": "gizli123"}
        self.say(c, "POST", "/api/kayit", 400, dict(who, parola="123"),
                 answer={"hata": "Parola en az 6 karakter olmalıdır."})
        self.say(c, "POST", "/api/kayit", 201, who, answer={"id": 1, "ad": "Ali", "eposta": "a@x.com"})
        token = self.say(c, "POST", "/api/giris", 200, {"eposta": "a@x.com", "parola": "gizli123"})["token"]
        visit = {"hizmet": "Kesim", "tarih": "2099-01-05", "saat": "10:00"}
        for hour in ("10:00", "11:00"):
            self.say(c, "POST", "/api/randevular", 201, dict(visit, saat=hour), token)
        self.say(c, "POST", "/api/randevular", 409, dict(visit, saat="12:00"), token,
                 answer={"hata": "Bir kullanıcının aynı anda en fazla 2 aktif randevusu olabilir."})
        self.say(c, "POST", "/api/randevular", 400, dict(visit, tarih="2020-01-05"), token)

    def test_wrapped_answers_borrow_limit_and_logout(self):
        c = self.client(self.contract(docs.LIBRARY_LIMIT))
        who = {"name": "Ali", "email": "ali@x.com", "password": "12345678"}
        self.say(c, "POST", "/api/auth/signup", 201, who, answer={"message": "Account created."})
        token = self.say(c, "POST", "/api/auth/login", 200, who)["access_token"]
        for n in range(4):
            self.assertIs(self.say(c, "POST", "/api/books", 201, {"title": f"B{n}", "author": "H"}, token)["success"], True)
        for n in (1, 2, 3):
            self.say(c, "POST", f"/api/books/{n}/borrow", 201, token=token)
        self.say(c, "POST", "/api/books/4/borrow", 409, token=token,
                 answer={"success": False, "message": "You cannot borrow more than 3 books."})
        self.say(c, "POST", "/api/books/1/return", 200, token=token)
        self.say(c, "POST", "/api/books/4/borrow", 201, token=token)
        page = self.say(c, "GET", "/api/books?page=2&limit=3", 200, token=token)
        self.assertEqual((page["total"], page["page"], len(page["data"])), (4, 2, 1))
        self.say(c, "POST", "/api/auth/logout", 200, token=token, answer={"message": "Bye."})
        self.say(c, "GET", "/api/loans", 401, token=token)

    def test_password_typed_twice_and_list_fields(self):
        c = self.client(self.contract(docs.PASSWORD_TWICE))
        who = {"username": "ali", "password": "secret12", "password_confirm": "secret12"}
        self.say(c, "POST", "/api/v1/users/register", 400, dict(who, password_confirm="x"),
                 answer={"detail": "Passwords do not match."})
        self.say(c, "POST", "/api/v1/users/register", 201, who)
        token = self.say(c, "POST", "/api/v1/users/login", 200, who)["access_token"]
        soup = {"name": "Soup", "minutes": 20, "vegan": True, "tags": ["hot", "easy"]}
        self.say(c, "POST", "/api/v1/recipes", 201, soup, token, answer=dict(soup, id=1))
        self.say(c, "GET", "/api/v1/recipes/1", 200, token=token, answer=dict(soup, id=1))
        other = dict(who, username="veli")
        self.say(c, "POST", "/api/v1/users/register", 201, other)
        second = self.say(c, "POST", "/api/v1/users/login", 200, other)["access_token"]
        self.assertEqual(self.say(c, "GET", "/api/v1/recipes", 200, token=second)["items"], [])  # only their own

    def test_public_list_and_protected_write(self):
        c = self.client(self.contract(docs.PUBLIC_LIST))
        self.say(c, "GET", "/api/posts", 200, answer=[])
        post = {"title": "T", "content": "C"}
        self.say(c, "POST", "/api/posts", 401, post, answer={"error": "Authentication required."})
        got = c.post("/api/posts", json=post, headers={"Authorization": "public"})
        self.assertEqual(got.status_code, 401)  # "public" is no password into the protected endpoints

    def test_sign_in_described_without_addresses(self):
        c = self.client(self.contract(docs.SIGN_IN_WITHOUT_ADDRESS))
        who = {"username": "ali", "password": "123456"}
        self.say(c, "POST", "/api/register", 400, dict(who, password="123"),
                 answer={"error": "Passwords must be at least 6 characters long."})
        self.say(c, "POST", "/api/register", 201, who)
        token = self.say(c, "POST", "/api/login", 200, who)["token"]
        self.say(c, "POST", "/api/tasks", 201, {"title": "Milk"}, token,
                 answer={"id": 1, "title": "Milk", "done": False})


class SmokeTestNoticesBrokenRules(SpecCase):
    def failures(self, text, change):
        contract = self.contract(text)
        result = smoke_test.run_smoke_test(self.folder(contract, change), contract)
        self.assertEqual(result["status"], "FAILED")
        return " | ".join(str(c["error"]) for c in result["checks"] if not c["ok"])

    def test_a_value_rule_that_is_not_checked(self):
        said = self.failures(docs.RATING_RULES, [('high = rule.get("min"), rule.get("max")', 'high = None, None')])
        self.assertIn("Rating must be between 1 and 5.", said)

    def test_a_limit_that_is_not_checked(self):
        self.assertIn("sınır uygulanmıyor", self.failures(docs.LIBRARY_LIMIT, [('if cap and user is not None', 'if False and user is not None')]))
        self.assertIn("sınır uygulanmıyor", self.failures(docs.TURKISH_SIGN_IN, [('if cap and user is not None', 'if False and user is not None')]))

    def test_a_list_everybody_should_read(self):
        said = self.failures(docs.PUBLIC_LIST, [("authorization or M_PUBLIC", "authorization")])
        self.assertIn("herkese açık", said)


class PlainRequirements(SpecCase):
    """The box without any endpoint: rules are read there too, and nothing is invented."""

    def test_rules_from_plain_sentences(self):
        c = fallback_contract("I need a stock tracking app without login. Add products with name, price and stock. "
                              "Price must be positive. Stock cannot be negative.", "Stock")
        self.assertFalse(c.get("spec"))
        self.assertEqual({(r["field"], r.get("min")) for r in c["checks"]}, {("price", 0), ("stock", 0)})

    def test_no_rule_without_a_sentence(self):
        c = fallback_contract("Yapılacaklar listesi uygulaması, görev ekleyip silebileyim", "Yapılacaklar")
        self.assertFalse(c.get("checks"))
        self.assertFalse(c.get("limits"))

    def test_giris_olmasin_means_no_sign_in(self):
        self.assertTrue(spec_reader.says_no_auth("Film puanlama uygulaması. Giriş olmasın."))
        self.assertFalse(spec_reader.says_no_auth("Kullanıcılar giriş yapsın ve film puanlasın."))


class PagesAndAgentsUseTheDocumentsSignIn(SpecCase):
    def test_the_masters_page_signs_in_with_the_documents_fields(self):
        contract = self.contract(docs.TURKISH_SIGN_IN)
        html = page_scaffold.page_skeleton(contract, "Randevu", docs.TURKISH_SIGN_IN)
        for text in ('"/api/kayit"', '"/api/giris"', '"parola"', '"eposta"', "Bearer"):
            self.assertIn(text, html)
        self.assertEqual(page_scaffold.check_page(html, contract), [])
        broken = "<html><body><script>fetch('/api/randevular')</script></body></html>"
        self.assertTrue(any("/api/giris" in p for p in page_scaffold.check_page(broken, contract)))

    def test_testing_agent_helper_uses_email_and_parola(self):
        contract = self.contract(docs.TURKISH_SIGN_IN)
        task = {"task_id": "qa", "title": "t", "description": "d", "context_artifacts": {"shared_contract": contract}}
        prompt = TestingAgent().build_prompt(task)
        self.assertIn("client.post('/api/kayit'", prompt)
        self.assertIn("'parola': 'secret123'", prompt)
        self.assertIn("'@example.com'", prompt)
        endpoints = contract_endpoints(task["context_artifacts"])
        code = ("def test_a():\n    r = client.get('/api/randevular')\n    assert r.status_code == 200\n")
        self.assertTrue(find_auth_problems(code, endpoints, task_auth(task, endpoints)))

    def test_frontend_retry_names_the_documents_addresses(self):
        contract = self.contract(docs.EMAIL_SIGN_IN)
        task = {"context_artifacts": {"shared_contract": contract}}
        said = FrontendAgent._page_fix_message(task, ["sayfa /api/auth/login çağırmıyor (kullanıcı giriş yapamaz)"])
        self.assertIn("fetch('/api/auth/register'", said)
        self.assertIn("{email, password}", said)


class BrowserFallback(unittest.TestCase):
    def test_the_other_browser_is_tried(self):
        """11 Dec: Edge 159 prints nothing with --dump-dom, so every page check was skipped."""
        with mock.patch.dict(os.environ, {"MASTER_BROWSER_PATH": "C:/x.exe"}):
            self.assertEqual(browser_check.other_browsers("C:/x.exe"), [])
        with mock.patch.dict(os.environ, {"MASTER_BROWSER_PATH": ""}), \
                mock.patch.object(browser_check.shutil, "which", side_effect=lambda n: "/usr/bin/chrome" if "chrome" in n else None):
            others = browser_check.other_browsers("/usr/bin/msedge")
        self.assertTrue(any("chrome" in o.lower() for o in others))
        self.assertNotIn("/usr/bin/msedge", others)


if __name__ == "__main__":
    unittest.main()

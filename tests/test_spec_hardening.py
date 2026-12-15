"""
S5 (12 Dec): requirement documents written in many ways. For each one the Master's own backend must answer with the
document's addresses, statuses, messages and rules, and the smoke test must notice a backend that does not.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from src.agents.frontend_agent import FrontendAgent
from src.agents.testing_agent import TestingAgent, _status_assertions, find_auth_problems, task_auth
from src.agents.testing_patterns import find_guesses
from src.master.generated_tests import run_generated_tests
from src.agents.api_contract import contract_endpoints
from src.master.spec_reader import scope_text
from src.master import browser_check, page_scaffold, scaffold, smoke_test, spec_reader
from src.master.page_scaffold import page_skeleton
from src.master.contract_completion import complete_contract, fallback_contract, strip_spec_details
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

    def test_an_openapi_file(self):
        contract = self.contract(docs.OPENAPI_FILE)
        self.assertEqual([(e["method"], e["path"]) for e in contract["endpoints"]],
                         [("GET", "/api/contacts"), ("POST", "/api/contacts"), ("DELETE", "/api/contacts/{id}")])
        c = self.client(contract)
        self.say(c, "POST", "/api/contacts", 400, {"name": ""}, answer={"error": "Name is required."})
        person = {"name": "Ali", "phone": "1", "email": "a@x.com"}
        self.say(c, "POST", "/api/contacts", 201, person, answer={"id": 1, **person})
        self.say(c, "DELETE", "/api/contacts/1", 204)
        self.say(c, "DELETE", "/api/contacts/1", 404, answer={"error": "Contact not found."})

    def test_records_under_a_record_and_their_average(self):
        c = self.client(self.contract(docs.STUDENT_GRADES))
        self.say(c, "POST", "/api/students", 201, {"name": "Ali", "number": "101"},
                 answer={"id": 1, "name": "Ali", "number": "101"})
        self.say(c, "POST", "/api/students", 409, {"name": "Veli", "number": "101"},
                 answer={"error": "Student number already exists."})
        first = self.say(c, "POST", "/api/students/1/grades", 201, {"course": "Math", "score": 80},
                         answer={"id": 1, "student_id": 1, "course": "Math", "score": 80})
        self.say(c, "POST", "/api/students/1/grades", 201, {"course": "Art", "score": 91})
        self.say(c, "POST", "/api/students/1/grades", 400, {"course": "Math", "score": 101},
                 answer={"error": "Score must be between 0 and 100."})
        self.say(c, "POST", "/api/students/7/grades", 404, {"course": "Math", "score": 80},
                 answer={"error": "Student not found."})
        self.assertIn(first, self.say(c, "GET", "/api/students/1/grades", 200))
        self.say(c, "GET", "/api/students/1/average", 200, answer={"average": 85.5})

    def test_orders_state_total_and_unknown_item(self):
        c = self.client(self.contract(docs.CAFE_ORDERS))
        self.say(c, "POST", "/menu", 201, {"name": "Latte", "price": 60})
        order = {"table_number": 4, "menu_id": 1, "quantity": 2}
        self.say(c, "POST", "/orders", 201, order, answer={"id": 1, **order, "total_price": 120.0, "status": "pending"})
        self.say(c, "POST", "/orders", 404, dict(order, menu_id=9), answer={"detail": "Menu item not found."})
        self.say(c, "PUT", "/orders/1/status", 400, {"status": "flying"})
        self.assertEqual(self.say(c, "PUT", "/orders/1/status", 200, {"status": "served"})["status"], "served")
        self.assertEqual(self.say(c, "GET", "/orders?status=pending", 200), [])
        self.assertEqual(len(self.say(c, "GET", "/orders?status=served", 200)), 1)

    def test_turkish_field_table_without_a_separator_line(self):
        c = self.client(self.contract(docs.TURKISH_TABLES))
        car = {"plaka": "34 A 1", "marka": "Fiat", "yil": 2020, "gunluk_ucret": 500.0}
        self.say(c, "POST", "/api/araclar", 201, car, answer={"id": 1, **car})
        self.say(c, "POST", "/api/araclar", 409, car, answer={"hata": "Plaka zaten kayıtlı."})
        other = dict(car, plaka="35 B 2")
        self.say(c, "POST", "/api/araclar", 400, dict(other, marka=""), answer={"hata": "Marka boş olamaz."})
        self.say(c, "POST", "/api/araclar", 400, dict(other, yil=1950), answer={"hata": "Yıl 1990 ile 2027 arasında olmalı."})
        self.say(c, "POST", "/api/araclar", 400, dict(other, gunluk_ucret=0),
                 answer={"hata": "Günlük ücret sıfırdan büyük olmalı."})
        self.say(c, "DELETE", "/api/araclar/8", 404, answer={"hata": "Araç bulunamadı"})

    def test_like_counter_and_random_record(self):
        c = self.client(self.contract(docs.QUOTES_IN_SENTENCES))
        self.say(c, "GET", "/quotes/random", 404)
        self.say(c, "POST", "/quotes", 201, {"text": "Be", "author": "W"},
                 answer={"id": 1, "text": "Be", "author": "W", "likes": 0})
        self.say(c, "POST", "/quotes", 400, {"text": "x" * 281, "author": "W"}, answer={"error": "Quote is too long."})
        self.say(c, "POST", "/quotes/1/like", 200)
        self.assertEqual(self.say(c, "POST", "/quotes/1/like", 200)["likes"], 2)
        self.assertEqual(self.say(c, "GET", "/quotes/random", 200)["text"], "Be")


    def test_done_flag_without_an_extra_status_column(self):
        c = self.client(self.contract(docs.TODO_WITH_RECENT))
        task = {"id": 1, "title": "Buy milk", "due_date": "2026-12-20", "done": False}
        self.say(c, "POST", "/api/tasks", 201, {"title": " Buy milk ", "due_date": "2026-12-20"}, answer=task)
        self.say(c, "POST", "/api/tasks", 409, {"title": "buy MILK"}, answer={"error": "This task already exists."})
        self.say(c, "POST", "/api/tasks", 400, {"title": "x" * 101}, answer={"error": "Task title must be at most 100 characters."})
        self.say(c, "PATCH", "/api/tasks/1/complete", 200, answer=dict(task, done=True))
        self.say(c, "GET", "/api/tasks/search?q=zz", 200, answer={"count": 0, "tasks": []})

    def test_turkish_stock(self):
        c = self.client(self.contract(docs.TURKISH_STOCK))
        self.say(c, "POST", "/api/urunler", 201, {"ad": "Kalem", "fiyat": 12.5, "stok": 100})
        self.say(c, "POST", "/api/urunler", 400, {"ad": "Silgi", "fiyat": 0, "stok": 1}, answer={"hata": "Fiyat sıfırdan büyük olmalıdır."})
        self.assertEqual(self.say(c, "PATCH", "/api/urunler/1/stok", 200, {"stok": 80})["stok"], 80)
        self.say(c, "PATCH", "/api/urunler/1/stok", 400, {"stok": -1}, answer={"hata": "Stok negatif olamaz."})
        self.say(c, "DELETE", "/api/urunler/1", 200, answer={"mesaj": "Ürün silindi."})

    def test_a_record_shown_with_the_records_under_it(self):
        c = self.client(self.contract(docs.BLOG_MARKDOWN))
        self.say(c, "POST", "/posts", 201, {"title": "A", "content": "b", "author": "c"})
        self.say(c, "POST", "/posts", 422, {"title": "A", "author": "c"}, answer={"detail": "Title and content are required."})
        comment = self.say(c, "POST", "/posts/1/comments", 201, {"name": "Bob", "text": "Nice"})
        self.assertEqual(self.say(c, "GET", "/posts/1", 200)["comments"], [comment])
        self.say(c, "DELETE", "/posts/1", 204)
        self.say(c, "GET", "/posts/1", 404, answer={"detail": "Post not found."})

    def test_fields_named_in_a_sentence(self):
        c = self.client(self.contract(docs.ONE_PARAGRAPH))
        self.say(c, "POST", "/notes", 201, {"title": "A", "body": "b"}, answer={"id": 1, "title": "A", "body": "b"})
        self.say(c, "POST", "/notes", 400, {"title": "", "body": "b"}, answer={"detail": "Title is required."})
        self.say(c, "POST", "/notes", 400, {"title": "x" * 61})
        self.say(c, "PUT", "/notes/1", 200, {"title": "B"}, answer={"id": 1, "title": "B", "body": "b"})

        def body(line):
            return spec_reader.read_endpoints(line + ", GET /zzz lists")[0]["request"]
        self.assertEqual(body("POST /books - add a book (title, author)"), ["title", "author"])
        self.assertEqual(body("POST /books (name: string, year: int)"), ["name", "year"])
        self.assertEqual(body("POST /books creates a book and returns it"), [])
        self.assertEqual(body("POST /books (admin only)"), [])

    def test_votes_are_counted_per_option(self):
        c = self.client(self.contract(docs.POLLS))
        poll = {"id": 1, "question": "Tea?", "options": ["Tea", "Coffee"], "votes": [0, 0]}
        self.say(c, "POST", "/api/polls", 201, {"question": "Tea?", "options": ["Tea", "Coffee"]}, answer=poll)
        self.say(c, "POST", "/api/polls/1/vote", 200, {"option": "Coffee"}, answer=dict(poll, votes=[0, 1]))
        self.say(c, "POST", "/api/polls/1/vote", 400, {"option": "Milk"}, answer={"error": "Unknown option."})
        self.say(c, "POST", "/api/polls/8/vote", 404, {"option": "Tea"}, answer={"error": "Poll not found."})

    def test_camel_case_names_stay_as_the_document_writes_them(self):
        contract = self.contract(docs.CAMEL_CASE)
        c = self.client(contract)
        book = {"bookTitle": "Dune", "authorName": "Herbert", "publishYear": 1965, "ISBN": "978"}
        self.say(c, "POST", "/api/books", 201, book, answer={"id": 1, **book, "isAvailable": True})
        self.say(c, "POST", "/api/books", 400, dict(book, bookTitle=""), answer={"error": "bookTitle is required."})
        found = self.say(c, "GET", "/api/books?authorName=Herbert", 200)
        self.assertEqual((found["totalCount"], found["bookList"][0]["bookTitle"]), (1, "Dune"))
        self.assertEqual(self.say(c, "GET", "/api/books?authorName=Nobody", 200), {"totalCount": 0, "bookList": []})
        self.say(c, "POST", "/api/reviews", 404, {"bookId": 9, "reviewText": "x", "starCount": 5}, answer={"error": "Book not found."})
        self.say(c, "POST", "/api/reviews", 400, {"bookId": 1, "reviewText": "x", "starCount": 6},
                 answer={"error": "starCount must be between 1 and 5."})
        # the agents that write the page and the tests get the document's spelling
        told = strip_spec_details(contract)["endpoints"][0]["request"]
        self.assertEqual(told, ["bookTitle", "authorName", "publishYear", "ISBN"])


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

    def test_camel_case_sign_in_and_toggle(self):
        c = self.client(self.contract(docs.CAMEL_SIGN_IN))
        person = {"fullName": "Ali", "emailAddress": "a@x.com", "password": "secret12"}
        self.say(c, "POST", "/api/auth/register", 201, person, answer={"id": 1, "fullName": "Ali", "emailAddress": "a@x.com"})
        self.say(c, "POST", "/api/auth/register", 409, person, answer={"message": "Email already in use."})
        token = self.say(c, "POST", "/api/auth/login", 200, {"emailAddress": "a@x.com", "password": "secret12"})["accessToken"]
        task = self.say(c, "POST", "/api/tasks", 201, {"taskName": "Milk", "dueDate": "2026-12-20"}, token,
                        answer={"id": 1, "taskName": "Milk", "dueDate": "2026-12-20", "isDone": False})
        self.say(c, "PATCH", "/api/tasks/1/toggle", 200, None, token, answer=dict(task, isDone=True))
        self.say(c, "PATCH", "/api/tasks/1/toggle", 200, None, token, answer=task)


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

    def test_a_like_that_does_not_count(self):
        self.assertTrue(self.failures(docs.QUOTES_IN_SENTENCES, [("COALESCE({field}, 0) + ?", "COALESCE({field}, 0) + 0 * ?")]))

    def test_one_record_where_the_document_shows_a_list(self):
        self.assertTrue(self.failures(docs.STUDENT_GRADES, [("return m_list('grades', authorization, where={'student_id': id}, all_users=True)",
                                                             "return m_get('students', id, authorization)")]))


    def test_answers_with_other_field_names(self):
        said = self.failures(docs.CAMEL_CASE, [("app.router.default_response_class = OwnNamesResponse", "")])
        self.assertIn("belge", said)

    def test_votes_that_are_not_counted(self):
        self.assertTrue(self.failures(docs.POLLS, [("counts[at] += 1", "counts[at] += 0")]))

    def test_a_record_without_the_records_under_it(self):
        said = self.failures(docs.BLOG_MARKDOWN, [("return dict(m_get('posts', post_id, authorization), **", "return (m_get('posts', post_id, authorization), ")])
        self.assertTrue(said)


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


# just enough DOM for the page script
FAKE_DOM = r"""
const ALL = [];
function mk(tag) {
  const n = { tag, children: [], attrs: {}, on: {}, className: "", textContent: "", value: "", dataset: {}, hidden: false,
    setAttribute(k, v) { this.attrs[k] = v; if (["id", "name", "type", "value"].includes(k)) this[k] = v; },
    appendChild(c) { this.children.push(c); c.parent = this; return c; }, remove() {}, focus() {}, reset() {},
    addEventListener(k, f) { this.on[k] = f; }, querySelector() { return null; }, querySelectorAll() { return []; },
    classList: { add() {}, remove() {}, toggle() {} }, insertBefore(c) { this.children.push(c); } };
  ALL.push(n); return n;
}
const NODES = {};
globalThis.document = { title: "t", createElement: mk, getElementById: id => NODES[id] || (NODES[id] = mk("div")),
  querySelector: () => mk("div"), querySelectorAll: () => [], addEventListener() {} };
globalThis.window = { addEventListener() {} }; globalThis.addEventListener = () => {};
globalThis.location = { hash: "" };
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
const SENT = [];
globalThis.fetch = async (path, o) => { SENT.push([o.method, path, o.body ? JSON.parse(o.body) : null]);
  return { status: 200, ok: true, json: async () => [] }; };
"""


@unittest.skipUnless(shutil.which("node"), "node yok")
class RowButtonsOfTheMastersPage(SpecCase):
    def press(self, text, table, row, label):
        page = page_scaffold.page_skeleton(self.contract(text), "App", text)
        script = page.split("<script>", 1)[1].split("</script>", 1)[0]
        probe = """
(async () => {
  await new Promise(r => setTimeout(r, 20)); SENT.length = 0; ALL.length = 0;
  const list = mk("ul"); renderRows(list, %s, %s, () => {});
  const btn = ALL.find(n => n.tag === "button" && n.textContent === %s);
  await btn.on.click();
  console.log(JSON.stringify({ sent: SENT, forms: ALL.filter(n => n.tag === "form").length,
    options: ALL.filter(n => n.tag === "option").map(n => n.textContent) }));
})();
""" % (json.dumps(table), json.dumps([row]), json.dumps(label))
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        (folder / "page.js").write_text(FAKE_DOM + script + probe, encoding="utf-8")
        proc = subprocess.run(["node", str(folder / "page.js")], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_complete_acts_at_once(self):
        got = self.press(docs.TODO_WITH_RECENT, "tasks", {"id": 4, "title": "Milk", "done": False}, "Complete")
        self.assertEqual((got["sent"], got["forms"]), ([["PATCH", "/api/tasks/4/complete", None]], 0))

    def test_edit_opens_the_form(self):
        got = self.press(docs.ONE_PARAGRAPH, "notes", {"id": 4, "title": "Milk", "body": "x"}, "Edit")
        self.assertEqual((got["sent"], got["forms"]), ([], 1))

    def test_a_vote_is_chosen_from_the_polls_options(self):
        got = self.press(docs.POLLS, "polls", {"id": 2, "question": "Tea?", "options": ["Tea", "Coffee"], "votes": [0, 0]}, "Vote")
        self.assertEqual(got["options"][1:], ["Tea", "Coffee"])


class RulesBetweenRecords(SpecCase):
    """12 Dec: a full event, a product without stock, overlapping days, a borrowed book, somebody else's post."""

    def signed_in(self, client, register, login, body):
        client.post(register, json=body)
        return next(iter(client.post(login, json={k: v for k, v in body.items() if k != "email" or "username" not in body}).json().values()))

    def test_a_full_event(self):
        client = self.client(self.contract(docs.EVENT_CAPACITY))
        ali, veli = (self.signed_in(client, "/api/register", "/api/login", {"username": n, "password": "secret12"}) for n in ("ali", "veli"))
        self.say(client, "POST", "/api/events", 201, {"title": "C", "date": "2026-12-30", "capacity": 1}, ali)
        got = self.say(client, "POST", "/api/events/1/register", 201, token=ali)
        self.assertEqual((got["event_id"], got["user_id"]), (1, 1))
        self.say(client, "POST", "/api/events/1/register", 409, token=ali)
        self.say(client, "POST", "/api/events/1/register", 409, token=veli, answer={"error": "This event is full."})
        self.say(client, "POST", "/api/events/8/register", 404, token=veli, answer={"error": "Event not found."})

    def test_an_order_lowers_the_stock(self):
        client = self.client(self.contract(docs.SHOP_STOCK))
        self.say(client, "POST", "/products", 201, {"name": "Pen", "price": 10, "stock": 5})
        self.say(client, "POST", "/orders", 201, {"product_id": 1, "quantity": 4})
        self.say(client, "POST", "/orders", 409, {"product_id": 1, "quantity": 2}, answer={"error": "Not enough stock."})
        self.assertEqual(self.say(client, "GET", "/products/1", 200)["stock"], 1)

    def test_a_cancelled_or_changed_order_moves_the_stock(self):
        client = self.client(self.contract(docs.SHOP_STOCK + """
PUT /orders/{id} { "quantity": 3 } -> 200 { "id": 1, "product_id": 1, "quantity": 3, "total": 30.0 }
DELETE /orders/{id} -> 204
POST /orders/{id}/cancel -> 200 { "id": 1, "product_id": 1, "quantity": 2, "total": 20.0, "status": "cancelled" }"""))
        self.say(client, "POST", "/products", 201, {"name": "Pen", "price": 10, "stock": 5})

        def stock():
            return self.say(client, "GET", "/products/1", 200)["stock"]
        self.say(client, "POST", "/orders", 201, {"product_id": 1, "quantity": 2})
        self.say(client, "PUT", "/orders/1", 200, {"quantity": 5})
        self.assertEqual(stock(), 0)
        self.say(client, "PUT", "/orders/1", 409, {"quantity": 6}, answer={"error": "Not enough stock."})
        self.say(client, "PUT", "/orders/1", 200, {"quantity": 1})
        self.assertEqual(stock(), 4)
        self.say(client, "POST", "/orders/1/cancel", 200)
        self.assertEqual(stock(), 5)
        self.say(client, "DELETE", "/orders/1", 204)  # already cancelled: not twice
        self.assertEqual(stock(), 5)
        self.say(client, "POST", "/orders", 201, {"product_id": 1, "quantity": 3})
        self.say(client, "DELETE", "/orders/2", 204)
        self.assertEqual(stock(), 5)

    def test_a_book_with_two_copies(self):
        """12 Dec: one loan locked the book although there was a second copy."""
        fields = [{"name": "title", "type": "text"}, {"name": "copies", "type": "integer"}]
        contract = complete_contract({
            "entities": [{"name": "Book", "table": "books", "fields": fields},
                         {"name": "Loan", "table": "loans", "fields": [{"name": "book_id", "type": "integer"}, {"name": "due_date", "type": "text"}]}],
            "endpoints": [{"method": "POST", "path": "/books", "request": ["title", "copies"]}, {"method": "GET", "path": "/books"},
                          {"method": "POST", "path": "/books/{id}/borrow"}, {"method": "POST", "path": "/loans/{id}/return"},
                          {"method": "GET", "path": "/loans"}]}, "Kütüphane. Kullanıcılar kitap ödünç alır ve iade eder.")
        client = self.client(contract)
        users = [self.signed_in(client, "/register", "/login", {"username": n, "password": "gizli123"}) for n in ("ali", "ayse", "can")]
        self.say(client, "POST", "/books", 201, {"title": "S", "copies": 2}, users[0])
        loan = self.say(client, "POST", "/books/1/borrow", 201, {}, users[0])
        self.assertTrue(loan["due_date"])
        self.say(client, "POST", "/books/1/borrow", 201, {}, users[1])
        self.say(client, "POST", "/books/1/borrow", 409, {}, users[2])
        self.say(client, "POST", "/loans/1/return", 200, {}, users[0])
        self.say(client, "POST", "/books/1/borrow", 201, {}, users[2])

    def test_a_borrowed_book_stays(self):
        client = self.client(self.contract(docs.TURKISH_LIBRARY))
        ali = self.signed_in(client, "/api/kayit", "/api/giris", {"kullanici_adi": "ali", "sifre": "gizli123"})
        self.say(client, "POST", "/api/kitaplar", 201, {"baslik": "S", "yazar": "H"}, ali, {"id": 1, "baslik": "S", "yazar": "H"})
        self.say(client, "POST", "/api/kitaplar/1/odunc", 201, token=ali, answer={"id": 1, "kitap_id": 1, "durum": "aktif"})
        self.say(client, "DELETE", "/api/kitaplar/1", 409, token=ali, answer={"hata": "Ödünçteki kitap silinemez."})
        self.say(client, "POST", "/api/kitaplar/1/iade", 200, token=ali, answer={"id": 1, "kitap_id": 1, "durum": "iade edildi"})
        self.say(client, "DELETE", "/api/kitaplar/1", 204, token=ali)

    def test_overlapping_days_only(self):
        client = self.client(self.contract(docs.HOTEL_DATES))
        self.say(client, "POST", "/api/rooms", 201, {"number": "101", "type": "d", "price_per_night": 80})

        def book(a, b, status, answer=None):
            self.say(client, "POST", "/api/bookings", status, {"room_id": 1, "guest_name": "A", "check_in": a, "check_out": b}, answer=answer)
        book("2026-12-20", "2026-12-22", 201)
        book("2026-12-21", "2026-12-25", 409, {"error": "Room is already booked for these dates."})
        book("2026-12-22", "2026-12-25", 201)
        book("2026-12-28", "2026-12-25", 400, {"error": "check_out must be after check_in."})
        self.say(client, "POST", "/api/bookings/1/cancel", 200)
        book("2026-12-20", "2026-12-21", 201)

    def test_overlapping_hours_of_the_same_day(self):
        client = self.client(self.contract(docs.COURT_HOURS))
        self.say(client, "POST", "/api/auth/register", 400, {"email": "alix", "password": "gizli123"}, answer={"error": "Geçerli bir e-posta giriniz."})
        ali = self.signed_in(client, "/api/auth/register", "/api/auth/login", {"email": "ali@x.com", "password": "gizli123"})
        self.say(client, "POST", "/api/sahalar", 201, {"ad": "S", "saatlik_ucret": 5}, ali)
        for day, a, b, status in ((20, "18:00", "19:00", 201), (20, "18:30", "19:30", 409), (20, "19:00", "20:00", 201), (21, "18:00", "19:00", 201)):
            self.say(client, "POST", "/api/rezervasyonlar", status, {"saha_id": 1, "tarih": f"2026-12-{day}", "baslangic_saati": a, "bitis_saati": b}, ali)

    def test_somebody_elses_post(self):
        client = self.client(self.contract(docs.BLOG_OWNERS))
        ali, veli = (self.signed_in(client, "/auth/register", "/auth/login", {"username": n, "email": n + "@x.com", "password": "secret12"})
                     for n in ("ali", "veli"))
        self.assertEqual(self.say(client, "POST", "/posts", 201, {"title": "a", "content": "b"}, ali)["author"], "ali")
        self.assertEqual(len(self.say(client, "GET", "/posts", 200)), 1)  # everybody reads
        self.say(client, "PUT", "/posts/1", 403, {"title": "x", "content": "b"}, veli, {"error": "You can only edit your own posts."})
        self.say(client, "DELETE", "/posts/1", 403, token=veli, answer={"error": "You can only delete your own posts."})
        self.say(client, "DELETE", "/posts/5", 404, token=veli, answer={"error": "Post not found."})

    def test_totals_and_groups(self):
        client = self.client(self.contract(docs.GROUPED_SUMMARY))
        for title, amount, category in (("a", 10, "food"), ("b", 20.5, "food"), ("c", 5, "bus")):
            self.say(client, "POST", "/expenses", 201, {"title": title, "amount": amount, "category": category, "date": "2026-12-01"})
        self.say(client, "GET", "/expenses/by-category", 200, answer=[{"category": "bus", "total": 5, "count": 1},
                                                                        {"category": "food", "total": 30.5, "count": 2}])
        self.say(client, "GET", "/expenses/stats", 200, answer={"total": 35.5, "average": 11.83, "highest": 20.5, "count": 3,
                                                                 "by_category": {"bus": 5, "food": 30.5}})
        client = self.client(self.contract(docs.TURKISH_SUMMARY))
        self.say(client, "POST", "/api/harcamalar", 201, {"aciklama": "M", "tutar": 250.5, "kategori": "g", "tarih": "2026-12-10"})
        self.say(client, "GET", "/api/harcamalar/ozet", 200, answer={"toplam": 250.5, "adet": 1})

    def test_filters_named_in_different_places(self):
        client = self.client(self.contract(docs.PAGED_LIST))
        for n in range(6):
            self.say(client, "POST", "/api/products", 201, {"name": f"N{n}", "price": n + 1, "category": "ab"[n % 2]})
        self.assertEqual(self.say(client, "GET", "/api/products?category=a", 200)["total"], 3)
        got = self.say(client, "GET", "/api/products?page=2&limit=2&sort=price&order=desc", 200)
        self.assertEqual(([x["price"] for x in got["items"]], got["page"], got["total"]), ([4, 3], 2, 6))

    def test_a_department_with_employees(self):
        client = self.client(self.contract(docs.EMPLOYEE_TABLE))
        self.say(client, "POST", "/api/departments", 201, {"name": "IT"})
        who = {"full_name": "A", "email": "a@x.com", "salary": 5, "department_id": 1}
        self.say(client, "POST", "/api/employees", 400, dict(who, email="ax"), answer={"error": "Email is not valid."})
        self.say(client, "POST", "/api/employees", 201, who)
        self.say(client, "DELETE", "/api/departments/1", 409, answer={"error": "Department has employees."})

    def test_a_long_document_with_rules_after_the_out_of_scope_part(self):
        contract = self.contract(docs.SCHOOL_LONG)
        self.assertEqual(len(contract["endpoints"]), 24)
        client = self.client(contract)
        self.say(client, "POST", "/api/v1/teachers", 201, {"name": "A", "branch": "M"})
        course = {"name": "Al", "credit": 4, "teacher_id": 1}
        self.say(client, "POST", "/api/v1/courses", 201, course)
        self.say(client, "POST", "/api/v1/courses", 400, dict(course, credit=9), answer={"error": "Credit must be between 1 and 8."})
        who = {"name": "S", "number": "1", "class_level": 9}
        self.say(client, "POST", "/api/v1/students", 201, who)
        self.say(client, "POST", "/api/v1/students", 409, dict(who, name="T"))
        got = self.say(client, "POST", "/api/v1/enrollments", 201, {"student_id": 1, "course_id": 1})
        self.assertEqual(set(got), {"id", "student_id", "course_id", "created_at"})  # no column of our own
        self.say(client, "DELETE", "/api/v1/teachers/1", 204)
        self.say(client, "GET", "/api/v1/courses/1", 200)  # the courses stay
        self.say(client, "DELETE", "/api/v1/courses/1", 204)
        self.say(client, "GET", "/api/v1/students/1/enrollments", 200, answer=[])  # the enrolments go with their course

    def test_where_the_out_of_scope_part_ends(self):
        for text in ("A\n## 4. Out of scope\n- Pay\n1. Mail\n## 5. Acceptance\n- X rule", "A\nOut of Scope\n1. Pay\n2. Mail\nAcceptance Criteria\nX rule",
                     "A\n8. Out of Scope\n1. Pay\n2. Mail\n9. Suggested\nX rule", "A\nKapsam dışı:\n- Pay, Mail\nKurallar:\nX rule",
                     "A\n**Out of scope**\nPay\nMail\n**Rules**\nX rule"):
            kept = scope_text(text)
            self.assertIn("X rule", kept, text)
            self.assertNotIn("Pay", kept, text)
            self.assertNotIn("Mail", kept, text)

    def test_the_smoke_test_notices_each_missing_rule(self):
        off = [('for g in MASTER_APP.get("guards") or []:', "for g in []:")]
        for text, said in ((docs.EVENT_CAPACITY, "kontenjan"), (docs.SHOP_STOCK, "yetersiz stok"), (docs.TURKISH_LIBRARY, "silinebiliyor"),
                           (docs.HOTEL_DATES, "çakışan"), (docs.COURT_HOURS, "çakışan")):
            contract = self.contract(text)
            result = smoke_test.run_smoke_test(self.folder(contract, off), contract)
            self.assertIn(said, " ".join(str(c["error"]) for c in result["checks"] if not c["ok"]))
        contract = self.contract(docs.BLOG_OWNERS)
        result = smoke_test.run_smoke_test(self.folder(contract, [("raise HTTPException(*said[act])", "pass"), (
            'raise HTTPException(403, _m_t(', 'raise HTTPException(404, _m_t(')]), contract)
        self.assertIn("403", " ".join(str(c["error"]) for c in result["checks"] if not c["ok"]))

    def test_the_same_rules_from_plain_sentences(self):
        for text, kind in (("Etkinlik sitesi: kullanıcılar giriş yapsın, etkinlik ekleyip katılabilsin. Her etkinliğin kontenjanı olsun, "
                            "kontenjan dolunca katılım alınmasın.", "capacity"),
                           ("Event app: users sign up and log in, create events with a capacity and join events. When an event is full "
                            "nobody can join.", "capacity"),
                           ("Ürün ve sipariş uygulaması: kullanıcılar giriş yapıp ürün sipariş etsin. Stok yetersizse sipariş verilemesin, "
                            "sipariş verilince stok azalsın.", "stock"),
                           ("Kütüphane: üyeler giriş yapıp kitap ödünç alsın ve iade etsin. Ödünçteki kitap silinemez.", "in_use")):
            with self.subTest(text=text[:40]):
                contract = fallback_contract(text, text[:30])
                self.assertEqual([g["kind"] for g in contract.get("guards") or []], [kind])
                self.assertEqual(smoke_test.run_smoke_test(self.folder(contract), contract)["status"], "PASSED")
        plain = "Film sitesi: kullanıcılar giriş yapsın, film ekleyip yorum yapsın. Kullanıcı başkasının filmini silemez."
        self.assertFalse(fallback_contract(plain, "Film").get("guards"))

    def test_enrolling_in_a_course_is_not_signing_up(self):
        paths = [e["path"] for e in fallback_contract("Kurs sistemi: kullanıcılar kayıt olup giriş yapsın, kursa kaydolsun.", "Kurs")["endpoints"]]
        self.assertIn("/courses/{id}/enroll", paths)
        paths = [e["path"] for e in fallback_contract("Etkinlik sitesi: kullanıcılar siteye kayıt olsun, etkinlik eklesin.", "E")["endpoints"]]
        self.assertFalse([p for p in paths if "enroll" in p or "join" in p])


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


class OtherWaysToWriteADocument(SpecCase):
    def test_curl_examples(self):
        contract = self.contract(docs.CURL_EXAMPLES)
        self.assertEqual([(e["method"], e["path"]) for e in contract["endpoints"]],
                         [("POST", "/api/contacts"), ("GET", "/api/contacts"), ("DELETE", "/api/contacts/{id}")])
        client = self.client(contract)
        good = {"name": "A", "phone": "5551112233", "email": "a@x.com"}
        self.say(client, "POST", "/api/contacts", 201, good, answer=dict(good, id=1))
        for phone in ("55", "55511122334", "555111223x"):
            self.say(client, "POST", "/api/contacts", 400, dict(good, phone=phone), answer={"error": "Phone must be 10 digits."})
        self.say(client, "DELETE", "/api/contacts/1", 200, answer={"message": "Contact deleted."})
        self.say(client, "DELETE", "/api/contacts/1", 404, answer={"error": "Contact not found."})

    def test_scenarios_with_sample_ids_and_a_default_value(self):
        contract = self.contract(docs.SCENARIOS)
        self.assertEqual(len(contract["endpoints"]), 5)  # /api/tickets/99 is /api/tickets/{id}
        self.assertEqual(contract["defaults"]["tickets"]["priority"], "medium")
        client = self.client(contract)
        self.assertEqual(self.say(client, "POST", "/api/tickets", 201, {"title": "Q"})["priority"], "medium")
        self.say(client, "POST", "/api/tickets", 400, {"priority": "high"}, answer={"error": "Title is required."})
        self.say(client, "PATCH", "/api/tickets/1", 400, {"status": "done"}, answer={"error": "Invalid status."})
        self.assertEqual(self.say(client, "PATCH", "/api/tickets/1", 200, {"status": "closed"})["status"], "closed")
        self.say(client, "GET", "/api/tickets/99", 404, answer={"error": "Ticket not found."})
        self.say(client, "GET", "/api/tickets?status=open", 200, answer=[])

    def test_the_agents_get_the_documents_own_sign_in_names(self):
        contract = self.contract(docs.CAMEL_SIGN_IN)
        shared = strip_spec_details(contract)
        self.assertEqual(shared["auth"]["identity"], "emailAddress")
        self.assertIn("fullName", shared["auth"]["fields"])
        self.assertEqual(shared["auth"]["token"], ["accessToken"])
        task = {"task_id": "qa", "category": "TESTING", "description": "t", "context_artifacts": {"shared_contract": shared}}
        rules = TestingAgent._contract_rules(task)
        self.assertIn("'emailAddress': emailAddress", rules)
        self.assertIn("data['accessToken']", rules)
        page = ("<html><button>x</button><script>fetch('/api/auth/register', {method:'POST', body: JSON.stringify({fullName:a, emailAddress:b, password:c})});"
                "fetch('/api/auth/login', {method:'POST', body: JSON.stringify({emailAddress:b, password:c})});</script></html>")
        self.assertFalse([p for p in page_scaffold.check_page(page, contract) if "yerine" in p])


class Roles(SpecCase):
    def user(self, client, where, body):
        self.say(client, "POST", where + "register", 201, body)
        got = client.post(where + "login", json=body).json()
        return got.get("token") or got.get("accessToken")

    def test_the_first_user_is_the_admin(self):
        client = self.client(self.contract(docs.ADMIN_FIRST_USER))
        boss, other = (self.user(client, "/", {"username": n, "password": "secret12"}) for n in ("ali", "veli"))
        movie = {"title": "D", "duration": 5}
        self.say(client, "POST", "/movies", 403, movie, other, {"error": "Admin only."})
        self.say(client, "POST", "/movies", 401, movie)
        self.say(client, "POST", "/movies", 201, movie, boss)
        self.say(client, "POST", "/tickets", 201, {"movie_id": 1, "seat": "A1"}, other)

    def test_sign_up_sends_the_role(self):
        contract = self.contract(docs.ACCESS_COLUMN)
        self.assertEqual({(x["method"], x["path"]) for x in contract["roles"]["only"]},
                         {("POST", "/api/books"), ("PUT", "/api/books/{id}"), ("DELETE", "/api/books/{id}")})
        client = self.client(contract)
        member = self.user(client, "/api/", {"username": "veli", "password": "secret12", "role": "member"})
        boss = self.user(client, "/api/", {"username": "ali", "password": "secret12", "role": "librarian"})
        book = {"title": "D", "author": "H"}
        self.say(client, "POST", "/api/books", 403, book, member, {"error": "You do not have permission."})
        self.say(client, "POST", "/api/books", 201, book, boss)
        self.say(client, "DELETE", "/api/books/1", 403, None, member)
        self.say(client, "POST", "/api/books/1/borrow", 201, {}, member)

    def test_the_documents_admin_account(self):
        client = self.client(self.contract(docs.ADMIN_ACCOUNT))
        other = self.user(client, "/auth/", {"email": "b@x.com", "password": "secret12"})
        boss = client.post("/auth/login", json={"email": "admin@site.com", "password": "admin1234"}).json()["accessToken"]
        event = {"title": "D", "date": "2030-12-20"}
        self.say(client, "POST", "/events", 403, event, other, {"message": "Forbidden."})
        self.say(client, "POST", "/events", 201, event, boss)
        self.say(client, "POST", "/events/1/join", 201, {}, other)
        self.say(client, "DELETE", "/events/1", 200, None, boss)

    def test_plain_sentences(self):
        for text, only in (
                ("Kütüphane sistemi: kullanıcılar kayıt olup giriş yapsın. Sadece yönetici kitap ekleyebilsin ve silebilsin, üyeler kitap ödünç alabilsin.",
                 {"POST /books", "DELETE /books/{id}"}),
                ("A cinema app with login. Admins can add, edit and delete movies, users can write reviews.",
                 {"POST /movies", "PUT /movies/{id}", "DELETE /movies/{id}"}),
                ("Products app with sign in. Products can be deleted only by admins.", {"DELETE /products/{id}"}),
                ("Course system: students can enroll in courses. Regular users cannot create courses.  There is an admin.", {"POST /courses"}),
                ("Employee list with login: add an employee with name, phone and manager. Users can edit employees.", set()),
                ("Yapılacaklar listesi uygulaması, kullanıcı görev ekler ve siler.", set())):
            contract = fallback_contract(text)
            got = {f"{x['method']} {x['path']}" for x in (contract.get("roles") or {}).get("only") or []}
            self.assertEqual(got, only, text)
            result = smoke_test.run_smoke_test(self.folder(contract), contract)
            self.assertEqual(result["status"], "PASSED", f"{text} {result['reason']} {[c for c in result['checks'] if not c['ok']]}")

    def test_the_admin_sees_every_order(self):
        contract = fallback_contract("Online mağaza: admin ürün ekler. Müşteriler sipariş verir. Admin tüm siparişleri görür.")
        client = self.client(contract)
        boss, other = (self.user(client, "/", {"username": n, "password": "secret12"}) for n in ("ali", "veli"))
        self.say(client, "POST", "/products", 201, {"name": "A", "price": 5, "stock": 9}, boss)
        self.say(client, "POST", "/products/1/order", 201, {"quantity": 1}, other)
        self.assertEqual(len(self.say(client, "GET", "/orders", 200, None, boss)), 1)

    def test_the_smoke_test_notices_a_missing_admin_check(self):
        contract = self.contract(docs.ADMIN_FIRST_USER)
        folder = self.folder(contract, [("if request.method == method and", "if False and")])
        result = smoke_test.run_smoke_test(folder, contract)
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("yalnızca admin", json.dumps(result["checks"], ensure_ascii=False))


class PlainRequirements(SpecCase):
    """What the live planner (qwen2.5:7b) answered on 12 Dec for requirements without any endpoint."""

    def finished(self, entities, endpoints, text):
        contract = complete_contract({"entities": [{"name": t, "table": t, "fields": [{"name": n, "type": k} for n, k in f]} for t, f in entities],
                                      "endpoints": [{"method": m, "path": p, "request": r} for m, p, r in endpoints]}, text)
        result = smoke_test.run_smoke_test(self.folder(contract), contract)
        self.assertEqual(result["status"], "PASSED", f"{result['reason']} {[c for c in result['checks'] if not c['ok']]}")
        return contract

    def test_field_and_table_names_that_are_words_of_python_or_sql(self):
        for word in ("class", "from", "to", "order", "group", "limit", "index", "check", "values", "default", "return", "pass", "2fa"):
            with self.subTest(field=word):
                self.finished([("items", [("name", "text"), (word, "text")])],
                              [("POST", "/items", ["name", word]), ("GET", "/items", []), ("PUT", "/items/{id}", ["name", word])], "Eşya listesi")
        self.finished([("items", [("name", "text"), ("class", "text"), ("class_name", "text")])],
                      [("POST", "/items", ["name", "class"]), ("GET", "/items", [])], "Eşya listesi")
        self.finished([("order", [("name", "text")])], [("POST", "/order", ["name"]), ("GET", "/order", [])], "Liste")

    def test_a_document_keeps_its_own_word(self):
        contract = self.contract("""Students API. No login.
POST /api/students {"name": "Ali", "class": "9A", "order": 3} -> 201 {"id": 1, "name": "Ali", "class": "9A", "order": 3}
400 {"error": "Class is required."}
GET /api/students?class=9A -> 200 [{"id": 1, "name": "Ali", "class": "9A", "order": 3}]
Order must be at least 1.""")
        client = self.client(contract)
        good = {"name": "Ali", "class": "9A", "order": 3}
        self.say(client, "POST", "/api/students", 201, good, answer=dict(good, id=1))
        self.say(client, "POST", "/api/students", 400, dict(good, **{"class": ""}), answer={"error": "Class is required."})
        self.say(client, "POST", "/api/students", 400, dict(good, order=0))
        self.assertEqual(len(self.say(client, "GET", "/api/students?class=9A", 200)), 1)
        self.assertEqual(self.say(client, "GET", "/api/students?class=9B", 200), [])

    def test_sort_by_the_documents_own_spelling(self):
        client = self.client(self.contract("""Tasks API. No login.
GET /api/tasks?sort=dueDate&order=desc&limit=5
200 [{"id": 1, "title": "a", "dueDate": "2026-01-01"}]
POST /api/tasks {"title": "a", "dueDate": "2026-01-01"} -> 201 {"id": 1, "title": "a", "dueDate": "2026-01-01"}"""))
        for day in ("2026-01-02", "2026-03-01", "2026-02-01"):
            self.say(client, "POST", "/api/tasks", 201, {"title": "a", "dueDate": day})
        rows = self.say(client, "GET", "/api/tasks?sort=dueDate&order=desc&limit=2", 200)
        self.assertEqual([r["dueDate"] for r in rows], ["2026-03-01", "2026-02-01"])

    def test_turkish_rules_about_english_field_names(self):
        contract = self.finished(
            [("students", [("name", "text"), ("number", "text"), ("class", "text")]), ("grades", [("student_id", "integer"), ("subject", "text"), ("score", "integer")])],
            [("POST", "/students", ["name", "number", "class"]), ("POST", "/grades", ["student_id", "subject", "score"]), ("GET", "/students", []),
             ("GET", "/grades", ["student_id"])],
            "Öğrenci not takibi.\n1. Öğrenci eklenebilmeli.\n2. Not 0 ile 100 arasında olmalıdır.\n3. Numara benzersiz olmalıdır.\nKullanıcı girişi gerekmez.")
        self.assertEqual({(r["table"], r["field"], r["kind"]) for r in contract["checks"]}, {("grades", "score", "range"), ("students", "number", "unique")})

    def test_a_fixed_number_of_places(self):
        for text, count, message in (
                ('A parking lot system. The lot has 20 spots. When the lot is full, the system shows "Parking lot is full." When the car leaves, the spot becomes free. No login.',
                 20, "Parking lot is full."),
                ('Otopark uygulaması, giriş yok. Otopark 25 araçlık. Yer dolunca "Otopark dolu" mesajı göster. Araç çıkınca yer boşalır.', 25, "Otopark dolu")):
            contract = self.finished([("cars", [("plate_number", "text")])], [("POST", "/cars", ["plate_number"]), ("GET", "/cars", [])], text)
            self.assertEqual([(g["kind"], g["max"], g["message"]) for g in contract["guards"]], [("room", count, message)])
            client = self.client(contract)
            for n in range(count):
                self.say(client, "POST", "/cars", 201, {"plate_number": f"34 A {n}"})
            self.say(client, "POST", "/cars", 409, {"plate_number": "34 Z"}, answer={"detail": message})
            self.say(client, "DELETE", "/cars/1", 200)
            self.say(client, "POST", "/cars", 201, {"plate_number": "34 Z"})

    def test_a_rental_with_dates(self):
        contract = fallback_contract("Araç kiralama uygulaması. Araçlar eklensin. Kullanıcı üye olup araç kiralasın, başlangıç ve bitiş tarihi girsin. "
                                     "Aynı araç aynı tarihlerde iki kez kiralanamasın.")
        self.assertEqual([g["kind"] for g in contract["guards"]], ["overlap"])
        self.assertEqual(smoke_test.run_smoke_test(self.folder(contract), contract)["status"], "PASSED")

    def test_the_total_and_the_average_a_requirement_asks_for(self):
        expenses = ([("expenses", [("amount", "real"), ("category", "text")])], [("POST", "/expenses", ["amount", "category"]), ("GET", "/expenses", [])])
        for text, op, shown in (("Expense tracker, no login. I want to see my expenses and their total.", "sum", "Total: "),
                                ("Harcama takip, giriş yok. Harcamaların ortalamasını göreyim.", "avg", "Ortalama: ")):
            contract = self.finished(*expenses, text)
            self.assertEqual(contract["totals"], [{"table": "expenses", "field": "amount", "op": op}])
            self.assertIn(f'"label": "{shown}"', page_skeleton(contract, "Harcama", text))
        for text in ("Total number of expenses is shown.", "Toplantı harcamaları eklensin."):
            self.assertNotIn("totals", self.finished(*expenses, text))

    def test_out_of_scope_and_the_stated_message(self):
        contract = fallback_contract("Book inventory. No logins are needed.\nFR-1 The user can add a book with title and author.\n"
                                     "FR-2 The title cannot be empty. The system shall display \"Book title is required.\"\n"
                                     "4. Out of scope\nEditing books, user accounts.")
        self.assertNotIn("PUT", [e["method"] for e in contract["endpoints"]])
        self.assertIn("Book title is required.", [r["message"] for r in contract["checks"]])




class WhatTheTestAgentIsTold(SpecCase):
    def test_the_expected_answer_of_every_endpoint(self):
        """12 Dec (real model): the tests guessed 204 for a delete and {"books": [...]} for a plain list."""
        def rules(text):
            return TestingAgent._contract_rules({"description": text, "context_artifacts": {"shared_contract": fallback_contract(text)}})
        told = rules(docs.PAGED_LIST)
        self.assertIn("GET /api/products  -> 200, the list is r.json()['items']", told)
        self.assertIn("DELETE /api/products/{id}  -> 204", told)
        told = rules(docs.ACCESS_COLUMN)
        self.assertIn("GET /api/books  -> status_code in (200, 201, 204), r.json() is a plain list", told)

    def test_the_worked_tests_in_the_prompt_pass(self):
        """The correct tests the prompt shows are run against the Master's backend: a wrong one would be copied."""
        for name in ("ACCESS_COLUMN", "CAMEL_SIGN_IN", "PASSWORD_TWICE", "BLOG_OWNERS", "FIELD_TABLE", "POLLS", "TURKISH_TABLES", "PAGED_LIST", "ADMIN_FIRST_USER"):
            with self.subTest(document=name):
                text = getattr(docs, name)
                contract = fallback_contract(text)
                backend = scaffold.complete_backend(contract)  # as in a run: the test agent also sees the start of the backend
                told = TestingAgent._contract_rules({"description": text, "context_artifacts": {
                    "shared_contract": strip_spec_details(contract), "code_under_test": {"backend_task_be_1.py": backend[:1500]}}})
                code = ["import uuid", "from fastapi.testclient import TestClient", "from backend_task_be_1 import app", "client = TestClient(app)"]
                if "def auth_headers" in told:
                    code.append(textwrap.dedent(told[told.index("    def auth_headers"):told.index("- Send headers=headers")]))
                    code += re.findall(r"^    (ADMIN = .*)$", told, re.M)
                code.append(textwrap.dedent(told[told.index("more):\n") + 7:]))
                folder = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, folder, True)
                (folder / "backend_task_be_1.py").write_text(backend, encoding="utf-8")
                (folder / "test_task_qa_1.py").write_text("\n".join(code), encoding="utf-8")
                result = run_generated_tests(folder)
                self.assertEqual(result["status"], "PASSED", [c for c in result.get("cases") or [] if c["outcome"] != "passed"])

    def test_guesses_are_noticed(self):
        code = """
def test_login():
    r = client.post('/login', json={'username': 'nobody', 'password': 'x'})
    assert r.status_code == 200
def test_toggle():
    r = client.patch('/tasks/1/toggle', headers=headers)
    assert r.status_code == 200
    assert r.json() == {'id': 1, 'title': 'a'}
def test_missing():
    r = client.get('/tasks/999999', headers=headers)
    assert r.status_code == 404
"""
        found = find_guesses(code, _status_assertions, ("/register", "/login"))
        self.assertEqual(sorted(x.split(":")[0] for x in found), ["test_login", "test_toggle", "test_toggle"])

    def test_sign_up_guesses_are_noticed(self):
        code = """
def test_login_made_up():
    headers = auth_headers()
    client.post('/register', json={'username': 'u' + uuid.uuid4().hex, 'password': 'x'})
    r = client.post('/login', json={'username': 'u' + uuid.uuid4().hex, 'password': 'x'})
    assert r.status_code == 200
def test_duplicate():
    r = client.post('/register', json={'username': 'u' + uuid.uuid4().hex, 'password': 'x'})
    assert r.status_code == 409
def test_list():
    r = client.get('/tasks', headers=headers)
    assert r.status_code == 200
    assert any(x['title'] == 'a' for x in r.json())
def test_right():
    username = 'u' + uuid.uuid4().hex
    body = {'username': username, 'password': 'x'}
    client.post('/register', json=body)
    r = client.post('/register', json=body)
    assert r.status_code == 409
    r = client.post('/login', json={'username': username, 'password': 'x'})
    assert r.status_code == 200
"""
        found = find_guesses(code, _status_assertions, ("/register", "/login"))
        self.assertEqual(sorted(x.split(":")[0] for x in found), ["test_duplicate", "test_list", "test_login_made_up"])

    def test_the_planner_cannot_drop_a_required_field(self):
        contract = fallback_contract(docs.FIELD_TABLE)  # the plan sent only title and author; price is required
        add = next(e for e in contract["endpoints"] if e["method"] == "POST")
        self.assertEqual(add["request"], ["title", "author", "price", "genre", "isbn"])

    def test_a_long_document_fits_the_model(self):
        sent = []

        class Answer:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"response": "ok"}'

        def opened(req, timeout=None):
            sent.append(json.loads(req.data)["options"])
            return Answer()
        with mock.patch("urllib.request.urlopen", opened):
            TestingAgent()._call_ollama("x" * 3000)
            TestingAgent()._call_ollama("x" * 14000)
        self.assertEqual([o["num_ctx"] for o in sent], [4096, 8192])

    def test_an_app_called_task_manager_has_no_manager_role(self):
        """12 Dec (real model run): nobody but the first user could add a task (403, managers only)."""
        self.assertNotIn("roles", fallback_contract(docs.CAMEL_SIGN_IN))
        signing = " Users register and log in. "
        self.assertNotIn("roles", fallback_contract("Create a task manager with add, edit and delete." + signing))
        self.assertEqual(fallback_contract("Book app." + signing + "Only managers can add books.")["roles"]["name"], "manager")

    def test_the_plans_own_name_for_a_table_takes_no_rules(self):
        """12 Dec: the plan said "appointments", the document /randevular: the limit of 2 was on the empty table."""
        contract = fallback_contract(docs.TURKISH_SIGN_IN)
        self.assertEqual([e["table"] for e in contract["entities"]], ["randevular"])
        self.assertEqual([(x["table"], x["max"]) for x in contract["limits"]], [("randevular", 2)])
        for text in (docs.TURKISH_LIBRARY, docs.HOTEL_DATES, docs.BLOG_MARKDOWN, docs.SHOP_STOCK):
            tables = {e["table"] for e in fallback_contract(text)["entities"]}
            self.assertFalse(tables & ({"books", "items"} if text is not docs.SHOP_STOCK else {"items"}), tables)

    def test_an_edit_takes_only_the_fields_of_the_document(self):
        contract = fallback_contract(docs.ACCESS_COLUMN)  # the fallback plan's books also have a year
        self.assertEqual([e["request"] for e in contract["endpoints"] if e["method"] == "PUT"], [["title", "author"]])


class IgnoringCase(SpecCase):
    """15 Dec (the instructor's sample, AC-3): "Clean Code" then "clean code" must be refused, and an alphabetical list
    puts "apple" before "Zebra". An agent compared title = lower(title) and sorted with ORDER BY title."""

    DOC = """Recipe Box API. No login.
POST /api/recipes { "name": "Pancakes" } -> 201 { "id": 1, "name": "Pancakes" }
409 { "error": "This recipe already exists." } when a recipe with the same name exists (case-insensitive comparison).
GET /api/recipes -> 200 { "count": 1, "recipes": [ { "id": 1, "name": "Pancakes" } ] }, sorted alphabetically by name.
"""
    AGENT = """
@app.post("/api/recipes", status_code=201)
def add(body: dict):
    name = body["name"]
    if query("SELECT * FROM recipes WHERE name = ?", (name.lower(),)):
        raise HTTPException(409, "This recipe already exists.")
    return insert("recipes", {"name": name})


@app.get("/api/recipes")
def recipes():
    rows = query("SELECT * FROM recipes ORDER BY name")
    return {"count": len(rows), "recipes": rows}
"""

    def test_the_mistakes_are_found_and_replaced(self):
        contract = complete_contract({}, self.DOC)
        self.assertTrue(contract.get("ignore_case"))
        master = scaffold.complete_backend(contract)
        cut = master.index('@app.post("/api/recipes"')
        end = master.index("\nif __name__")
        folder = self.folder(contract)
        (folder / "backend.py").write_text(master[:cut] + self.AGENT + master[end:], encoding="utf-8")
        result = smoke_test.run_smoke_test(str(folder), contract)
        errors = " ".join(str(c["error"]) for c in result["checks"] if not c["ok"])
        self.assertIn("büyük/küçük harf", errors)
        self.assertIn("alfabetik", errors)
        routes = smoke_test.failing_routes(result)
        self.assertEqual(routes, {("POST", "/api/recipes"), ("GET", "/api/recipes")})
        (folder / "backend.py").write_text(scaffold.swap_endpoints((folder / "backend.py").read_text(encoding="utf-8"), contract, routes), encoding="utf-8")
        self.assertEqual(smoke_test.run_smoke_test(str(folder), contract)["status"], "PASSED")

    def test_no_flag_without_the_words(self):
        self.assertNotIn("ignore_case", complete_contract({}, self.DOC.replace(" (case-insensitive comparison)", "")))


if __name__ == "__main__":
    unittest.main()

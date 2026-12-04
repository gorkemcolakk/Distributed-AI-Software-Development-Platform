"""
5 Ara: Integration incelemesi Master'ın ortak sözleşmesini (context_artifacts.shared_contract) kullanır.

Regresyon (4 Aralık denemesi): sözleşmesi /books ve /loans olan kütüphanede backend /api/v1/items yazdı,
sayfa hiçbir uca fetch etmedi, inceleme yine "APPROVED, 0 bulgu" verdi.
"""
import json
import unittest
from unittest.mock import MagicMock, patch

from src.agents.integration_agent import IntegrationAgent
from src.agents.integration_checks import (
    CONTRACT_FILE,
    backend_routes,
    check_contract_conformance,
    count_html_angle_brackets,
)

CONTRACT = {
    "entities": [
        {"name": "Book", "table": "books",
         "fields": [{"name": "title", "type": "text"}, {"name": "author", "type": "text"}]},
        {"name": "Loan", "table": "loans",
         "fields": [{"name": "book_id", "type": "integer"}, {"name": "member_name", "type": "text"}]},
    ],
    "endpoints": [
        {"method": "GET", "path": "/books"},
        {"method": "POST", "path": "/books", "request": ["title", "author"]},
        {"method": "GET", "path": "/loans"},
        {"method": "POST", "path": "/loans", "request": ["book_id", "member_name"]},
        {"method": "DELETE", "path": "/loans/{loan_id}"},
    ],
}

# --- 4 Aralık paketi: sözdizimi temiz, dosyalar kendi aralarında tutarlı, ama sözleşmeyle hiç ilgisi yok
DEC4_BACKEND = '''
from fastapi import FastAPI, APIRouter
import sqlite3

app = FastAPI()
router = APIRouter(prefix="/api/v1")
db = sqlite3.connect("app.db", check_same_thread=False)


@router.get("/items")
def list_items():
    return [dict(r) for r in db.execute("SELECT * FROM items").fetchall()]


@router.post("/items")
def add_item(name: str):
    db.execute("INSERT INTO items (name) VALUES (?)", (name,))
    return {"ok": True}


app.include_router(router)
'''
DEC4_SCHEMA = "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);"
DEC4_PAGE = """<!DOCTYPE html><html><body>
<h1>Kütüphane</h1>
<ul id="list"></ul>
<script>
const books = [{title: 'Suç ve Ceza'}, {title: 'Kürk Mantolu Madonna'}];
books.forEach(b => { const li = document.createElement('li'); li.textContent = b.title; list.appendChild(li); });
</script></body></html>"""


def dec4_files():
    return {"backend/main.py": DEC4_BACKEND, "database/schema.sql": DEC4_SCHEMA, "frontend/index.html": DEC4_PAGE}


# --- Sözleşmeye uyan paket: önek farkı, include_router(prefix=...), dinamik rota, ok fonksiyonları
GOOD_BACKEND = '''
from fastapi import FastAPI
from routes import loans

app = FastAPI()


@app.get("/api/books")
def list_books():
    return []


@app.post("/api/books")
def add_book():
    return {}


@app.get("/health")
def health():
    return {"status": "HEALTHY"}


app.include_router(loans.router, prefix="/api")
'''
GOOD_LOANS = '''
from fastapi import APIRouter

router = APIRouter(prefix="/loans")


@router.get("/")
def list_loans():
    return []


@router.post("")
def add_loan():
    return {}


@router.delete("/{id}")
def return_loan(id: int):
    return {}
'''
GOOD_SCHEMA = """
CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, author TEXT);
CREATE TABLE loans (id INTEGER PRIMARY KEY, book_id INTEGER, member_name TEXT);
"""
GOOD_PAGE = """<!DOCTYPE html><html><body>
<button onclick="load().then(rows => rows.length > 0 && show(rows))">Yenile</button>
<script>
const API = '/api';
async function load() { return (await fetch(`${API}/books`)).json(); }
function lend(id) { return fetch('/api/loans', {method: 'POST'}).then(r => r.json()); }
function giveBack(id) { return fetch('/api/loans/' + id, {method: 'DELETE'}); }
</script></body></html>"""


def good_files():
    return {"main.py": GOOD_BACKEND, "routes/loans.py": GOOD_LOANS, "schema.sql": GOOD_SCHEMA,
            "index.html": GOOD_PAGE}


def llm_says_approved():
    """Model her şeyi onaylıyor: kural tabanlı bulgular yine de geçerli olmalı."""
    response = MagicMock(status_code=200)
    response.json.return_value = {"response": json.dumps(
        {"status": "APPROVED", "summary": "Tüm dosyalar uyumlu, sorun yok.", "findings": []})}
    return response


def envelope(files, contract=CONTRACT):
    context = {"project_title": "Kütüphane"}
    if contract is not None:
        context["shared_contract"] = contract
    return {"task_id": "task-int-1", "run_id": "run-dec4", "category": "INTEGRATION",
            "description": "Review all generated files against the shared contract",
            "context_artifacts": context, "output_artifacts": files, "use_llm": True}


class Dec4RegressionTests(unittest.TestCase):
    @patch("src.agents.integration_agent.requests.post")
    def test_dec4_package_is_not_approved_even_when_model_approves(self, mock_post):
        mock_post.return_value = llm_says_approved()
        out = IntegrationAgent(use_llm=True).execute_task(envelope(dec4_files())).output_artifacts

        self.assertEqual(out["review_mode"], "llm")  # model gerçekten "onayladı"
        self.assertEqual(out["status"], "REJECTED")
        critical = [f for f in out["findings"] if f["severity"] == "CRITICAL"]
        issues = " ".join(f["issue"] for f in critical)
        # backend sözleşme uçlarının hiçbirini sunmuyor (ve gerçekte ne sunduğu yazıyor)
        self.assertIn("/books", issues)
        self.assertIn("/loans", issues)
        self.assertIn("/api/v1/items", issues)
        # sayfa hiçbir sözleşme ucunu çağırmıyor
        self.assertTrue(any(f["file_path"] == "frontend/index.html" for f in critical))
        # şema sözleşme tablolarını tanımlamıyor
        self.assertTrue(any(f["file_path"] == "database/schema.sql" for f in critical))
        # model de sözleşmeyi gördü
        self.assertIn("GET /books", mock_post.call_args.kwargs["json"]["prompt"])

    def test_dec4_package_rejected_without_model(self):
        report = IntegrationAgent(use_llm=False).inspect_artifacts(
            dec4_files(), run_id="r", use_llm=False, shared_contract=CONTRACT)
        self.assertEqual(report.status, "REJECTED")
        self.assertIsNone(report.package_path)


class ContractPresenceTests(unittest.TestCase):
    @patch("src.agents.integration_agent.requests.post")
    def test_missing_contract_is_never_approved(self, mock_post):
        mock_post.return_value = llm_says_approved()
        out = IntegrationAgent(use_llm=True).execute_task(envelope(good_files(), contract=None)).output_artifacts
        self.assertEqual(out["status"], "REVIEW_REQUIRED")
        self.assertTrue(any(f["file_path"] == CONTRACT_FILE for f in out["findings"]))

    def test_empty_contract_is_never_approved(self):
        agent = IntegrationAgent(use_llm=False)
        for empty in ({}, {"entities": [], "endpoints": []}, {"endpoints": [{"path": "kitaplar"}]}):
            with self.subTest(contract=empty):
                report = agent.inspect_artifacts(good_files(), use_llm=False, shared_contract=empty)
                self.assertEqual(report.status, "REVIEW_REQUIRED")

    def test_conforming_package_is_approved(self):
        report = IntegrationAgent(use_llm=False).inspect_artifacts(
            good_files(), use_llm=False, shared_contract=CONTRACT)
        self.assertEqual(report.status, "APPROVED", [f.issue for f in report.findings])

    @patch("src.agents.integration_agent.requests.post")
    def test_contract_read_from_task_envelope(self, mock_post):
        mock_post.return_value = llm_says_approved()
        out = IntegrationAgent(use_llm=True).execute_task(envelope(good_files())).output_artifacts
        self.assertEqual(out["status"], "APPROVED", [f["issue"] for f in out["findings"]])


class ContractDetailTests(unittest.TestCase):
    def test_partial_mismatch_is_warning(self):
        files = good_files()
        files["routes/loans.py"] = files["routes/loans.py"].replace('@router.delete("/{id}")', '@router.delete("/x/{id}")')
        res = check_contract_conformance(files, CONTRACT)
        self.assertEqual([f.severity for f in res], ["WARNING", "WARNING"])
        self.assertIn("DELETE /loans/{loan_id}", res[0].issue)  # eksik uç
        self.assertIn("/api/loans/x/{id}", res[1].issue)        # sözleşme dışı rota

    def test_wrong_method_counts_as_missing(self):
        files = good_files()
        files["main.py"] = files["main.py"].replace('@app.post("/api/books")', '@app.put("/api/books")')
        issues = [f.issue for f in check_contract_conformance(files, CONTRACT)]
        self.assertTrue(any("POST /books" in i for i in issues))

    def test_missing_table_and_field_are_warnings(self):
        files = good_files()
        files["schema.sql"] = "CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT);"
        res = check_contract_conformance(files, CONTRACT)
        issues = " ".join(f.issue for f in res)
        self.assertIn("'loans'", issues)
        self.assertIn("author", issues)
        self.assertTrue(all(f.severity == "WARNING" for f in res))

    def test_page_with_off_contract_fetch_is_warned(self):
        files = good_files()
        files["index.html"] = files["index.html"].replace("fetch('/api/loans'", "fetch('/api/odunc'")
        res = check_contract_conformance(files, CONTRACT)
        self.assertTrue(any("/api/odunc" in f.issue and f.severity == "WARNING" for f in res))

    def test_param_only_path_does_not_absorb_prefixes(self):
        # '/{anything}' yalnızca tek segmentli yollara cevap verir: '/loans/{loan_id}' sayılmamalı
        files = {"main.py": '@app.delete("/{anything}")\ndef f(anything): pass', "schema.sql": GOOD_SCHEMA}
        contract = {"endpoints": [{"method": "DELETE", "path": "/loans/{loan_id}"}]}
        res = check_contract_conformance(files, contract)
        self.assertEqual(res[0].severity, "CRITICAL")


class RouteResolutionTests(unittest.TestCase):
    def test_include_router_prefix_chain_across_files(self):
        routes = {(m, p) for _f, m, p in backend_routes(good_files())}
        self.assertTrue({("GET", "/api/loans"), ("POST", "/api/loans"), ("DELETE", "/api/loans/{id}"),
                         ("GET", "/api/books")} <= routes, routes)

    def test_aliased_import_and_nested_router(self):
        files = {
            "app.py": 'from fastapi import FastAPI, APIRouter\nfrom api.v1 import router as v1\n'
                      'app = FastAPI()\napi = APIRouter(prefix="/api")\napi.include_router(v1, prefix="/v1")\n'
                      'app.include_router(api)\n',
            "api/v1.py": 'router = APIRouter()\n@router.api_route("/books", methods=["GET", "POST"])\ndef b(): pass\n',
        }
        self.assertEqual(sorted((m, p) for _f, m, p in backend_routes(files)),
                         [("GET", "/api/v1/books"), ("POST", "/api/v1/books")])


class SkeletonConformanceTests(unittest.TestCase):
    """Master'ın backend iskeleti sözleşmeden üretilir; sözleşme denetimi iskelete bulgu üretmemeli."""

    def test_backend_skeleton_raises_no_finding(self):
        from src.master.analyzer import RequirementsAnalyzer
        from src.master.scaffold import backend_skeleton
        with_users = RequirementsAnalyzer.normalize_contract({
            "entities": [{"name": "User", "table": "users", "fields": ["username", "password"]},
                         {"name": "Note", "table": "notes", "fields": [{"name": "body", "type": "text"}]}],
            "endpoints": [{"method": "GET", "path": "/notes"}, {"method": "PUT", "path": "/notes/:id"},
                          {"method": "DELETE", "path": "/notes/{note_id}"}, {"method": "GET", "path": "/"}]})
        for contract in (CONTRACT, RequirementsAnalyzer.normalize_contract(CONTRACT), with_users):
            with self.subTest(endpoints=[e["path"] for e in contract["endpoints"]]):
                files = {"backend/main.py": backend_skeleton(contract)}
                self.assertEqual([f.issue for f in check_contract_conformance(files, contract)], [])


class ArrowBracketTests(unittest.TestCase):
    def test_arrows_and_comparisons_outside_script_are_not_counted(self):
        for html in ('<button onclick="rows.filter(r => r.n > 2)">ok</button>',
                     "<a onclick=x=>go(x)>git</a>",
                     "<p>stok > 0 ve fiyat <= 10 -> indirim</p>",
                     GOOD_PAGE):
            with self.subTest(html=html):
                lt, gt = count_html_angle_brackets(html)
                self.assertEqual(lt, gt)

    def test_unclosed_tag_still_detected(self):
        for html in ("<div><p>x</p", '<div class="a"<p>x</p></div>'):
            with self.subTest(html=html):
                lt, gt = count_html_angle_brackets(html)
                self.assertNotEqual(lt, gt)


if __name__ == "__main__":
    unittest.main()

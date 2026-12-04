"""S5: Integration Agent kural tabanlı tutarlılık kontrolleri, HTML uyarı düzeltmesi ve warm_up testleri."""
import unittest
from unittest.mock import patch, MagicMock

from src.agents.integration_agent import IntegrationAgent
from src.contracts import IntegrationFinding
from src.agents.integration_checks import (
    check_cross_file_consistency,
    check_local_imports,
    check_route_consistency,
    check_sql_consistency,
    count_html_angle_brackets,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    isbn TEXT UNIQUE,
    available_copies INTEGER DEFAULT 1,
    FOREIGN KEY (id) REFERENCES books(id)
);
CREATE TABLE members (id INTEGER PRIMARY KEY, name TEXT, email TEXT);
"""

GOOD_BACKEND = '''
from fastapi import FastAPI
from database import get_db, Book

app = FastAPI(title="Kutuphane")

@app.get("/api/books")
def list_books(): return []

@app.post("/api/books")
def add_book(): return {}

@app.get("/api/books/{book_id}")
def get_book(book_id: int): return {}
'''

GOOD_DB = '''
import sqlite3

class Book: pass

def get_db():
    return sqlite3.connect("x.db")

def add(conn):
    conn.execute("INSERT INTO books (title, isbn) VALUES (?, ?)", ("a", "b"))
    conn.execute("SELECT * FROM books JOIN members ON 1=1")
    conn.execute("UPDATE books SET available_copies = ? WHERE id = ?", (1, 1))
'''

GOOD_HTML = """<html><body><div id="a"></div>
<script>
fetch('/api/books').then(r => r.json());
fetch(`/api/books/${id}`);
if (a >= b && c <= d) {}
</script></body></html>"""


GOOD_CONTRACT = {
    "entities": [{"name": "Book", "table": "books", "fields": ["title", "isbn", "available_copies"]},
                 {"name": "Member", "table": "members", "fields": ["name", "email"]}],
    "endpoints": [{"method": "GET", "path": "/books"}, {"method": "POST", "path": "/books"},
                  {"method": "GET", "path": "/books/{book_id}"}],
}


def good_set():
    return {"schema.sql": SCHEMA, "main.py": GOOD_BACKEND, "database.py": GOOD_DB, "index.html": GOOD_HTML}


class HtmlBracketTests(unittest.TestCase):
    def test_arrow_function_not_counted(self):
        lt, gt = count_html_angle_brackets(GOOD_HTML)
        self.assertEqual(lt, gt)

    def test_css_child_selector_not_counted(self):
        html = "<html><style>ul > li { color: red }</style><body></body></html>"
        lt, gt = count_html_angle_brackets(html)
        self.assertEqual(lt, gt)

    def test_inline_handler_arrow(self):
        html = '<button onclick="items.forEach(x => run(x))">tamam</button>'
        lt, gt = count_html_angle_brackets(html)
        self.assertEqual(lt, gt)

    def test_real_imbalance_detected(self):
        lt, gt = count_html_angle_brackets("<div><p>merhaba</p")
        self.assertNotEqual(lt, gt)

    def test_agent_no_false_warning_on_arrow(self):
        agent = IntegrationAgent(use_llm=False)
        self.assertEqual(agent._check_ui_syntax("index.html", GOOD_HTML), [])

    def test_agent_still_warns_on_imbalance(self):
        agent = IntegrationAgent(use_llm=False)
        res = agent._check_ui_syntax("index.html", "<div><p>x</p")
        self.assertEqual([f.severity for f in res], ["WARNING"])


class LocalImportTests(unittest.TestCase):
    def test_consistent_set_has_no_findings(self):
        self.assertEqual(check_local_imports(good_set()), [])

    def test_missing_symbol_detected(self):
        files = good_set()
        files["main.py"] = files["main.py"].replace("get_db, Book", "get_db, BookModel")
        res = check_local_imports(files)
        self.assertEqual(len(res), 1)
        self.assertIn("BookModel", res[0].issue)
        self.assertEqual(res[0].file_path, "main.py")

    def test_external_module_ignored(self):
        self.assertEqual(check_local_imports({"a.py": "from fastapi import Nothing\nimport os"}), [])

    def test_star_import_target_is_skipped(self):
        files = {"models.py": "from base import *", "main.py": "from models import Whatever"}
        self.assertEqual(check_local_imports(files), [])

    def test_submodule_import_not_flagged(self):
        files = {"pkg/__init__.py": "", "pkg/util.py": "x = 1", "main.py": "from pkg import util"}
        self.assertEqual(check_local_imports(files), [])

    def test_syntax_error_file_does_not_crash(self):
        self.assertEqual(check_local_imports({"a.py": "def (:", "b.py": "from a import x"}), [])


class RouteTests(unittest.TestCase):
    def test_consistent_set_has_no_findings(self):
        self.assertEqual(check_route_consistency(good_set()), [])

    def test_missing_route_detected(self):
        files = good_set()
        files["index.html"] = files["index.html"].replace("/api/books'", "/api/kitaplar'")
        res = check_route_consistency(files)
        self.assertEqual(len(res), 1)
        self.assertIn("/api/kitaplar", res[0].issue)

    def test_prefix_difference_tolerated(self):
        files = {"main.py": '@router.get("/books")\ndef f(): pass', "app.js": "fetch('/api/v1/books')"}
        self.assertEqual(check_route_consistency(files), [])

    def test_no_routes_at_all_warns_once(self):
        files = {"utils.py": "def f(): pass", "app.js": "fetch('/api/books'); fetch('/api/members')"}
        res = check_route_consistency(files)
        self.assertEqual(len(res), 1)

    def test_frontend_only_run_not_flagged(self):
        self.assertEqual(check_route_consistency({"app.js": "fetch('/api/books')"}), [])

    def test_external_and_static_urls_ignored(self):
        files = {"main.py": '@app.get("/x")\ndef f(): pass',
                 "a.js": "fetch('https://api.github.com/x'); fetch('/static/app.css'); fetch(BASE + '/y')"}
        self.assertEqual(check_route_consistency(files), [])

    def test_test_files_do_not_count_as_backend(self):
        files = {"test_main.py": '@app.get("/api/books")\ndef t(): pass', "app.js": "fetch('/api/books')"}
        self.assertEqual(check_route_consistency(files), [])


class SqlTests(unittest.TestCase):
    def test_consistent_set_has_no_findings(self):
        self.assertEqual(check_sql_consistency(good_set()), [])

    def test_unknown_table_detected(self):
        files = good_set()
        files["database.py"] = files["database.py"].replace("FROM books", "FROM kitaplar")
        res = check_sql_consistency(files)
        self.assertTrue(any("'kitaplar'" in f.issue for f in res))

    def test_unknown_insert_column_detected(self):
        files = good_set()
        files["database.py"] = files["database.py"].replace("(title, isbn)", "(title, yazar)")
        res = check_sql_consistency(files)
        self.assertTrue(any("'yazar'" in f.issue for f in res))

    def test_unknown_update_column_detected(self):
        files = good_set()
        files["database.py"] = files["database.py"].replace("available_copies = ?", "stok = ?")
        res = check_sql_consistency(files)
        self.assertTrue(any("'stok'" in f.issue for f in res))

    def test_no_schema_means_no_findings(self):
        self.assertEqual(check_sql_consistency({"db.py": "c.execute('SELECT * FROM users')"}), [])

    def test_prose_in_comments_or_docstrings_not_parsed_as_sql(self):
        files = {"schema.sql": SCHEMA,
                 "db.py": '"""Update from users table is documented here."""\n# select from x\nx = "from books to members"'}
        self.assertEqual(check_sql_consistency(files), [])

    def test_token_column_added_at_runtime_is_not_reported(self):
        # 2 Dec: the skeleton adds users.token with ALTER TABLE, so it is never in schema.sql
        files = {"schema.sql": "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password TEXT);",
                 "main.py": 'db.execute("UPDATE users SET token = ? WHERE id = ?", (t, 1))'}
        self.assertEqual(check_sql_consistency(files), [])

    def test_alter_table_add_column_counts_as_defined(self):
        files = {"schema.sql": "CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT);\n"
                               "ALTER TABLE books ADD COLUMN user_id INTEGER;",
                 "main.py": 'db.execute("INSERT INTO books (title, user_id) VALUES (?, ?)", ("a", 1))'}
        self.assertEqual(check_sql_consistency(files), [])
        files["main.py"] = files["main.py"].replace("user_id)", "yazar)")
        self.assertTrue(any("'yazar'" in f.issue for f in check_sql_consistency(files)))

    def test_sqlalchemy_tablename_counts_as_defined(self):
        files = {"models.py": 'class B:\n    __tablename__ = "books"',
                 "db.py": 'c.execute("SELECT * FROM books")'}
        self.assertEqual(check_sql_consistency(files), [])


class OrchestratedTests(unittest.TestCase):
    def test_all_findings_are_warnings_only(self):
        files = good_set()
        files["main.py"] = files["main.py"].replace("Book\n", "BookModel\n", 1)
        files["index.html"] = files["index.html"].replace("/api/books'", "/api/x'")
        for f in check_cross_file_consistency(files):
            self.assertEqual(f.severity, "WARNING")

    def test_checker_failure_is_isolated(self):
        # 5 Ara: çöken denetim sessizce atlanmaz; diğerleri yine çalışır, tek bulgu "çalıştırılamadı" uyarısı
        with patch("src.agents.integration_checks.check_route_consistency", side_effect=RuntimeError("boom")):
            res = check_cross_file_consistency(good_set())
        self.assertEqual([(f.file_path, f.severity) for f in res], [("GENERAL", "WARNING")])
        self.assertIn("rota tutarlılığı denetimi çalıştırılamadı (RuntimeError)", res[0].issue)

    def test_checker_failure_is_reported_and_other_checks_still_run(self):
        files = good_set()
        files["database.py"] = files["database.py"].replace("FROM books", "FROM kitaplar")
        with patch("src.agents.integration_checks.check_local_imports", side_effect=ValueError("x")):
            res = check_cross_file_consistency(files)
        self.assertIn("Yerel import tutarlılığı denetimi çalıştırılamadı", res[0].issue)
        self.assertTrue(any("'kitaplar'" in f.issue for f in res[1:]))  # SQL denetimi yine çalıştı

    def test_checker_failure_warning_survives_the_findings_cap(self):
        many = [IntegrationFinding(file_path="x.py", severity="WARNING", issue=str(i), actionable_suggestion="-")
                for i in range(30)]
        with patch("src.agents.integration_checks.check_local_imports", return_value=many), \
                patch("src.agents.integration_checks.check_sql_consistency", side_effect=KeyError("k")):
            res = check_cross_file_consistency(good_set())
        self.assertIn("SQL tablo/sütun tutarlılığı denetimi çalıştırılamadı", res[0].issue)
        self.assertEqual(len(res), 1 + 10)

    def test_checker_failure_keeps_package_from_being_approved(self):
        with patch("src.agents.integration_checks.check_route_consistency", side_effect=RuntimeError("boom")):
            report = IntegrationAgent(use_llm=False).inspect_artifacts(
                good_set(), run_id="r1", use_llm=False, shared_contract=GOOD_CONTRACT)
        self.assertEqual(report.status, "REVIEW_REQUIRED")

    def test_agent_inspect_flags_inconsistency_without_llm(self):
        files = good_set()
        files["index.html"] = files["index.html"].replace("/api/books'", "/api/kitaplar'")
        agent = IntegrationAgent(use_llm=False)
        report = agent.inspect_artifacts(files, run_id="r1", use_llm=False)
        self.assertEqual(report.status, "REVIEW_REQUIRED")
        self.assertTrue(any("/api/kitaplar" in f.issue for f in report.findings))

    def test_agent_inspect_consistent_set_is_approved(self):
        agent = IntegrationAgent(use_llm=False)
        report = agent.inspect_artifacts(good_set(), run_id="r1", use_llm=False, shared_contract=GOOD_CONTRACT)
        self.assertEqual(report.status, "APPROVED", [f.issue for f in report.findings])

    def test_syntax_error_still_rejected(self):
        files = good_set()
        files["database.py"] = "def broken(:"
        report = IntegrationAgent(use_llm=False).inspect_artifacts(files, run_id="r1", use_llm=False)
        self.assertEqual(report.status, "REJECTED")


class WarmUpTests(unittest.TestCase):
    def test_warm_up_success_sends_empty_prompt_with_keep_alive(self):
        agent = IntegrationAgent(use_llm=False)
        with patch("src.agents.integration_agent.requests.post", return_value=MagicMock(status_code=200)) as post:
            self.assertTrue(agent.warm_up())
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["prompt"], "")
        self.assertEqual(body["keep_alive"], agent.ollama_keep_alive)

    def test_warm_up_never_raises(self):
        agent = IntegrationAgent(use_llm=False)
        with patch("src.agents.integration_agent.requests.post", side_effect=ConnectionError("down")):
            self.assertFalse(agent.warm_up())

    def test_warm_up_http_error_returns_false(self):
        agent = IntegrationAgent(use_llm=False)
        with patch("src.agents.integration_agent.requests.post", return_value=MagicMock(status_code=500)):
            self.assertFalse(agent.warm_up())


if __name__ == "__main__":
    unittest.main()
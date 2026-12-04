"""
5 Ara: Integration incelemesine eklenen üç denetim ve yanlış alarm sınırları.

(1) verify_final_package: duman testi onarımı backend'i Integration incelemesinden SONRA yeniden yazar;
    son paket sözleşmeye karşı yeniden doğrulanır.
(2) check_stub_endpoints: iskeletteki `raise HTTPException(501, "not implemented")` doldurulmadan teslim
    edilirse rota var görünür ama hiç çalışmaz.
(3) check_undefined_names: kullanılıp tanımlanmayan adlar / eksik importlar (muhafazakâr, kapsamdan bağımsız).
Her denetim için "bulgu üretmemeli" durumları ayrı sınıflarda: yanlış alarm riski.
"""
import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from src.agents.integration_agent import IntegrationAgent
from src.agents.integration_checks import check_stub_endpoints, check_undefined_names
from src.master.scaffold import backend_skeleton

CONTRACT = {
    "entities": [{"name": "Book", "table": "books", "fields": ["title", "author"]}],
    "endpoints": [{"method": "GET", "path": "/books"}, {"method": "POST", "path": "/books",
                                                        "request": ["title", "author"]},
                  {"method": "DELETE", "path": "/books/{book_id}"}],
}
STUB = 'raise HTTPException(501, "not implemented")'
PAGE = "<html><body><script>fetch('/books'); fetch('/books/' + id, {method: 'DELETE'})</script></body></html>"


def code(text):
    return textwrap.dedent(text).lstrip("\n")


def skeleton_package(filled):
    backend = backend_skeleton(CONTRACT)
    assert backend.count(STUB) == 3
    if filled:
        backend = backend.replace(STUB, 'return query("SELECT * FROM books")')
    return {"backend/main.py": backend, "frontend/index.html": PAGE}


def stub_route(body, decorator='@app.get("/books")', extra=""):
    return {"main.py": code(f"""
        from fastapi import FastAPI, HTTPException, status
        from fastapi.responses import JSONResponse
        app = FastAPI()
        {extra}
        {decorator}
        def handler():
        """) + textwrap.indent(code(body), "    ")}


# ---------------------------------------------------------------------------
# (2) Stub
# ---------------------------------------------------------------------------
class StubDetectionTests(unittest.TestCase):
    def test_unfilled_master_skeleton_is_rejected(self):
        report = IntegrationAgent(use_llm=False).inspect_artifacts(
            skeleton_package(filled=False), use_llm=False, shared_contract=CONTRACT)
        self.assertEqual(report.status, "REJECTED")
        stubs = [f for f in report.findings if "doldurulmamış" in f.issue]
        self.assertEqual(sorted(f.issue.split("'")[1] for f in stubs),
                         ["DELETE /books/{book_id}", "GET /books", "POST /books"])
        self.assertTrue(all(f.severity == "CRITICAL" and "TODO" in f.issue for f in stubs))

    def test_filled_skeleton_has_no_stub(self):
        report = IntegrationAgent(use_llm=False).inspect_artifacts(
            skeleton_package(filled=True), use_llm=False, shared_contract=CONTRACT)
        self.assertEqual(report.status, "APPROVED", [f.issue for f in report.findings])

    def test_stub_shapes_are_detected(self):
        for body in ('pass', '...', '"""Kitapları listeler."""', 'raise NotImplementedError',
                     'raise NotImplementedError("sonra")', 'raise HTTPException(status_code=501, detail="x")',
                     'raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED)',
                     'return JSONResponse(status_code=501, content={})', 'return {"detail": "Not implemented"}',
                     'return "TODO: implement"', '# TODO\npass'):
            with self.subTest(body=body):
                res = check_stub_endpoints(stub_route(body), CONTRACT)
                self.assertEqual([f.severity for f in res], ["CRITICAL"])

    def test_router_prefix_is_used_to_match_the_contract(self):
        files = {"routes.py": code("""
            from fastapi import APIRouter, HTTPException
            router = APIRouter(prefix="/books")
            @router.get("/")
            def list_books():
                raise HTTPException(501, "not implemented")
            """)}
        res = check_stub_endpoints(files, CONTRACT)
        self.assertEqual([(f.severity, f.issue.split("'")[1]) for f in res], [("CRITICAL", "GET /books")])

    def test_stub_outside_contract_is_warning(self):
        res = check_stub_endpoints(stub_route("pass", decorator='@app.get("/stats")'), CONTRACT)
        self.assertEqual([f.severity for f in res], ["WARNING"])
        self.assertEqual([f.severity for f in check_stub_endpoints(stub_route("pass"), None)], ["WARNING"])


class StubFalseAlarmTests(unittest.TestCase):
    """Bunlar stub değildir; bulgu üretilmemeli."""

    def test_real_or_conditional_bodies_are_not_flagged(self):
        for body in (
            'if not FEATURE:\n    raise HTTPException(501, "kapalı")\nreturn []',  # koşullu 501
            'rows = db()\nif rows:\n    return rows\nraise HTTPException(501, "x")',  # önce gerçek çıkış var
            'raise HTTPException(404, "Kitap bulunamadı")',
            '# TODO: sayfalama ekle\nreturn db()',  # TODO notu ama gerçek gövde
            'logger.info("not implemented yet, cache kullanılıyor")\nreturn db()',
            'return {"status": "todo"}',  # görev uygulamasında meşru değer
            'return {"detail": "Book not found"}',
        ):
            with self.subTest(body=body):
                files = stub_route(body, extra="FEATURE = True\nlogger = None\ndef db(): return []")
                self.assertEqual([f.issue for f in check_stub_endpoints(files, CONTRACT)], [])

    def test_non_route_functions_are_not_flagged(self):
        files = {"models.py": code("""
            class Repository:
                def save(self, item):
                    raise NotImplementedError  # soyut metot
            def helper():
                pass
            """)}
        self.assertEqual(check_stub_endpoints(files, CONTRACT), [])

    def test_test_files_and_syntax_errors_are_skipped(self):
        files = {"test_main.py": '@app.get("/books")\ndef t():\n    pass\n', "broken.py": "def x(:"}
        self.assertEqual(check_stub_endpoints(files, CONTRACT), [])


# ---------------------------------------------------------------------------
# (3) Tanımsız adlar / eksik import
# ---------------------------------------------------------------------------
class UndefinedNameTests(unittest.TestCase):
    def test_missing_import_at_module_level_is_critical_with_hint(self):
        res = check_undefined_names({"main.py": "app = FastAPI()\n"})
        self.assertEqual([f.severity for f in res], ["CRITICAL"])
        self.assertIn("Eksik import", res[0].issue)
        self.assertIn("from fastapi import FastAPI", res[0].actionable_suggestion)

    def test_missing_import_inside_handler_is_warning(self):
        res = check_undefined_names({"main.py": "def f():\n    return json.dumps({})\n"})
        self.assertEqual([f.severity for f in res], ["WARNING"])
        self.assertIn("import json", res[0].actionable_suggestion)

    def test_typo_is_reported_without_import_hint(self):
        res = check_undefined_names({"main.py": "def f(book):\n    return boook.title\n"})
        self.assertEqual(len(res), 1)
        self.assertIn("'boook'", res[0].issue)
        self.assertNotIn("Eksik import", res[0].issue)

    def test_decorator_and_default_run_at_import(self):
        res = check_undefined_names({"main.py": "@router.get('/x')\ndef f(limit=DEFAULT_LIMIT):\n    return 1\n"})
        self.assertEqual(sorted((f.severity, f.issue.split("'")[1]) for f in res),
                         [("CRITICAL", "DEFAULT_LIMIT"), ("CRITICAL", "router")])

    def test_test_files_are_never_critical(self):
        res = check_undefined_names({"test_api.py": "client = TestClient(app)\n"})
        self.assertEqual({f.severity for f in res}, {"WARNING"})

    def test_review_is_rejected_when_app_cannot_start(self):
        files = {"main.py": '@app.get("/books")\ndef books():\n    return []\n', "index.html": PAGE}
        report = IntegrationAgent(use_llm=False).inspect_artifacts(
            files, use_llm=False, shared_contract={"endpoints": [{"method": "GET", "path": "/books"}]})
        self.assertEqual(report.status, "REJECTED")
        self.assertTrue(any("'app'" in f.issue for f in report.findings))

    def test_master_skeleton_has_no_undefined_name(self):
        self.assertEqual(check_undefined_names({"main.py": backend_skeleton(CONTRACT)}), [])


class UndefinedNameFalseAlarmTests(unittest.TestCase):
    """Geçerli Python; bulgu üretilmemeli."""

    VALID = code('''
        from __future__ import annotations
        import os.path
        from typing import TYPE_CHECKING
        try:
            import ujson as json
        except ImportError:
            import json
        if TYPE_CHECKING:
            from models import Book

        COUNT = 0


        def first():
            return second() + helper_const          # ileride tanımlanan ad
        def second():
            global COUNT
            COUNT += 1
            return COUNT
        helper_const = len(__file__) + len(__name__)


        def comprehension(rows):
            squares = [x * x for x in rows if (y := x) > 0]
            return {k: v for k, v in zip(squares, rows)}, y


        def closure():
            total = 0
            def inner():
                nonlocal total
                total += 1
            return inner, (lambda a, *rest, **kw: (a, rest, kw))


        def errors():
            try:
                return int("x")
            except ValueError as exc:
                return str(exc)


        def matching(cmd):
            match cmd:
                case {"op": op, **others}:
                    return op, others
                case [head, *tail]:
                    return head, tail
                case Point(x=px) as point:
                    return px, point


        class Point:
            LIMIT = 10
            doubled = LIMIT * 2
            def __init__(self, x: "Book") -> None:
                self.x = x


        def generic[T](value: T) -> list[T]:
            return [value]
        type Alias = list[int]


        def cleanup(tmp):
            del tmp
            return os.path.join("a", "b"), json.dumps({}), Book


        if __name__ == "__main__":
            print(first())
        ''')

    def test_valid_module_has_no_findings(self):
        self.assertEqual([f.issue for f in check_undefined_names({"app.py": self.VALID})], [])

    def test_pytest_fixtures_are_parameters(self):
        files = {"test_api.py": "import pytest\n@pytest.fixture\ndef client():\n    return 1\n"
                                "def test_x(client, tmp_path):\n    assert client and tmp_path\n"}
        self.assertEqual(check_undefined_names(files), [])

    def test_dynamic_scope_files_are_skipped(self):
        for src in ("from models import *\nx = Book()\n", "globals()['Book'] = 1\nx = Book\n",
                    "exec('Book = 1')\nx = Book\n", "def __getattr__(n):\n    return n\nx = Book\n",
                    "try:\n    x = Book\nexcept NameError:\n    x = None\n"):
            with self.subTest(src=src):
                self.assertEqual(check_undefined_names({"a.py": src}), [])

    def test_main_guard_is_not_critical(self):
        res = check_undefined_names({"a.py": "if __name__ == '__main__':\n    uvicorn.run('a:app')\n"})
        self.assertEqual([(f.severity, f.issue.split("'")[1]) for f in res], [("WARNING", "uvicorn")])


class AnnotationSeverityTests(unittest.TestCase):
    """5 Ara: `from __future__ import annotations` yoksa imza ve modül/sınıf açıklamaları tanım anında çalışır."""

    def sev(self, src, path="a.py"):
        return sorted((f.severity, f.issue.split("'")[1]) for f in check_undefined_names({path: src}))

    def test_signature_annotations_are_critical_without_future_import(self):
        src = "def f(x: Optional[int]) -> Book:\n    return x\n"
        self.assertEqual(self.sev(src), [("CRITICAL", "Book"), ("CRITICAL", "Optional")])
        res = check_undefined_names({"a.py": src})
        self.assertIn("tip açıklaması tanım anında değerlendirilir", res[0].issue)
        self.assertIn("from typing import Optional",
                      next(f for f in res if "'Optional'" in f.issue).actionable_suggestion)

    def test_same_code_with_future_import_stays_warning(self):
        src = "from __future__ import annotations\ndef f(x: Optional[int]) -> Book:\n    return x\n"
        self.assertEqual(self.sev(src), [("WARNING", "Book"), ("WARNING", "Optional")])

    def test_module_and_class_level_variable_annotations_are_critical(self):
        src = "LIMIT: Final = 3\nclass Book:\n    title: Text\n    def m(self, x: Shelf): pass\n"
        self.assertEqual(self.sev(src), [("CRITICAL", "Final"), ("CRITICAL", "Shelf"), ("CRITICAL", "Text")])

    def test_annotations_that_python_never_or_only_later_evaluates_are_warning(self):
        src = ("def outer():\n"
               "    local: Missing = 1\n"           # fonksiyon içi yerel açıklama: hiç değerlendirilmez
               "    def inner(x: Later): pass\n"    # iç fonksiyon: ancak outer() çağrılınca
               "    return local, inner\n"
               "if __name__ == '__main__':\n"
               "    def cli(x: Arg): pass\n")
        self.assertEqual(self.sev(src), [("WARNING", "Arg"), ("WARNING", "Later"), ("WARNING", "Missing")])

    def test_string_annotations_and_test_files(self):
        self.assertEqual(self.sev('def f(x: "Book") -> "Shelf":\n    return x\n'), [])  # metin: değerlendirilmez
        self.assertEqual(self.sev("def test_x(c: Client): pass\n", path="test_a.py"), [("WARNING", "Client")])

    def test_mixed_use_message_is_not_annotation_only(self):
        res = check_undefined_names({"a.py": "def f(x: Book): pass\nshelf = Book()\n"})
        self.assertEqual(res[0].severity, "CRITICAL")
        self.assertIn("modül yüklenirken çalışan kodda", res[0].issue)

    def test_project_own_backend_code_has_no_findings(self):
        root = Path(__file__).resolve().parents[1] / "src"
        files = {p.as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*.py")
                 if "__pycache__" not in p.parts}
        self.assertGreater(len(files), 20)
        self.assertEqual([f"{f.file_path}: {f.issue}" for f in check_undefined_names(files)], [])


# ---------------------------------------------------------------------------
# (1) Onarım sonrası son paket doğrulaması
# ---------------------------------------------------------------------------
class VerifyFinalPackageTests(unittest.TestCase):
    def setUp(self):
        self.agent = IntegrationAgent(use_llm=True)  # model açık olsa bile verify onu çağırmamalı

    def test_repair_that_fills_the_stubs_is_approved(self):
        first = self.agent.inspect_artifacts(skeleton_package(filled=False), use_llm=False,
                                             shared_contract=CONTRACT)
        with patch("src.agents.integration_agent.requests.post") as post:
            final = self.agent.verify_final_package(skeleton_package(filled=True), CONTRACT, previous_report=first)
        post.assert_not_called()
        self.assertEqual((first.status, final.status), ("REJECTED", "APPROVED"))
        self.assertIn("yeni bulgu: 0, giderilen bulgu: 3", final.summary)
        self.assertEqual(final.review_mode, "static")

    def test_repair_that_breaks_the_package_is_caught(self):
        good = skeleton_package(filled=True)
        first = self.agent.inspect_artifacts(good, use_llm=False, shared_contract=CONTRACT)
        broken = dict(good)
        # onarım importu düşürdü ve bir ucu sözleşme dışına taşıdı
        broken["backend/main.py"] = (good["backend/main.py"]
                                     .replace("from fastapi import FastAPI, Header, HTTPException\n", "")
                                     .replace('@app.get("/books")', '@app.get("/api/v1/items")'))
        final = self.agent.verify_final_package(broken, CONTRACT, previous_report=first.model_dump())
        self.assertEqual((first.status, final.status), ("APPROVED", "REJECTED"))
        issues = " ".join(f.issue for f in final.findings)
        self.assertIn("'FastAPI'", issues)
        self.assertIn("GET /books", issues)
        self.assertIn("giderilen bulgu: 0", final.summary)
        self.assertNotIn("yeni bulgu: 0", final.summary)

    def test_directory_input_matches_dict_and_skips_caches(self):
        files = skeleton_package(filled=True)
        with tempfile.TemporaryDirectory() as tmp:
            for rel, text in files.items():
                (Path(tmp) / rel).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / rel).write_text(text, encoding="utf-8")
            (Path(tmp) / "backend" / "__pycache__").mkdir()
            (Path(tmp) / "backend" / "__pycache__" / "old.py").write_text("def x(:", encoding="utf-8")
            (Path(tmp) / "backend" / "app.db").write_bytes(b"SQLite format 3\x00\xff")
            before = sorted(os.listdir(tmp))
            from_dir = self.agent.verify_final_package(tmp, CONTRACT)
            self.assertEqual(sorted(os.listdir(tmp)), before)  # paket yazmaz
        from_dict = self.agent.verify_final_package(files, CONTRACT)
        self.assertEqual(sorted(from_dir.inspected_files), sorted(files))
        self.assertEqual((from_dir.status, from_dir.package_path), (from_dict.status, None))

    def test_contractless_final_package_is_not_approved(self):
        final = self.agent.verify_final_package(skeleton_package(filled=True), None)
        self.assertEqual(final.status, "REVIEW_REQUIRED")


if __name__ == "__main__":
    unittest.main()

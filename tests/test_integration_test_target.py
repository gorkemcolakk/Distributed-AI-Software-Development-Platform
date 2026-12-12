"""
7 Ara: check_tests_target_backend — test dosyası teslim edilen backend'i gerçekten test ediyor mu?

6 Aralık kurs run'ında üretilen test dosyası backend'i import etmiyor / TestClient'a URL veriyordu; testler
0/4 geçti ama Integration incelemesi dosyaya APPROVED verdi. O run'ın çıktısı bu makinede olmadığından
aşağıdaki örnekler aynı hatayı elle yeniden üretir.
"""
import json
import textwrap
import unittest
from unittest.mock import MagicMock, patch

from src.agents.integration_agent import IntegrationAgent
from src.agents.integration_checks import (
    check_created_status_expectations,
    check_duplicate_test_names,
    check_import_time_network,
    check_test_routes_exist,
    check_tests_target_backend,
    check_tests_without_test_functions,
)


def code(text):
    return textwrap.dedent(text).lstrip("\n")


BACKEND = code("""
    from fastapi import FastAPI
    app = FastAPI()

    @app.get("/courses")
    def list_courses():
        return []
""")
PAGE = "<html><body><script>fetch('/courses')</script></body></html>"
SCHEMA = "CREATE TABLE courses (id INTEGER PRIMARY KEY, title TEXT);"
GOOD_TEST = code("""
    from fastapi.testclient import TestClient
    from main import app

    client = TestClient(app)

    def test_list_courses():
        assert client.get("/courses").status_code == 200
""")
# 6 Aralık hatası: backend import edilmiyor, TestClient'a URL veriliyor
DEC6_TEST = code("""
    from fastapi.testclient import TestClient

    BASE_URL = "http://localhost:8000"
    client = TestClient(BASE_URL)

    def test_list_courses():
        assert client.get("/courses").status_code == 200

    def test_create_course():
        assert client.post("/courses", json={"title": "x"}).status_code in (200, 201)
""")


def package(test_code, test_path="test_api.py", backend_path="main.py"):
    return {backend_path: BACKEND, "index.html": PAGE, "schema.sql": SCHEMA, test_path: test_code}


def issues(findings):
    return "\n".join(f.issue for f in findings)


class CorrectTestFileTests(unittest.TestCase):
    def test_from_main_import_app_and_testclient_app(self):
        self.assertEqual(check_tests_target_backend(package(GOOD_TEST)), [])

    def test_accepted_import_forms(self):
        variants = {
            "import main": ("import main\nfrom fastapi.testclient import TestClient\n"
                            "client = TestClient(main.app)\ndef test_x():\n    pass\n", "main.py"),
            "package import": ("from backend.main import app\nfrom fastapi.testclient import TestClient\n"
                               "client = TestClient(app)\ndef test_x():\n    pass\n", "backend/main.py"),
            "short package path": ("from app.main import app\ndef test_x():\n    pass\n", "src/app/main.py"),
            "relative": ("from .main import app\ndef test_x():\n    pass\n", "main.py"),
            "relative module": ("from . import main\ndef test_x():\n    pass\n", "main.py"),
            "importlib": ("import importlib\nmain = importlib.import_module('main')\n"
                          "def test_x():\n    pass\n", "main.py"),
            "importlib dynamic": ("import importlib, os\nm = importlib.import_module(os.environ['M'])\n"
                                  "def test_x():\n    pass\n", "main.py"),
            "app keyword": ("from main import app\nfrom fastapi.testclient import TestClient\n"
                            "client = TestClient(app=app)\ndef test_x():\n    pass\n", "main.py"),
            "aliased app": ("from main import app as application\nfrom fastapi.testclient import TestClient\n"
                            "client = TestClient(application, base_url='http://testserver')\n"
                            "def test_x():\n    pass\n", "main.py"),
        }
        for label, (test_code, backend_path) in variants.items():
            with self.subTest(label):
                self.assertEqual(check_tests_target_backend(package(test_code, backend_path=backend_path)), [])

    def test_conftest_fixture_provides_the_app(self):
        files = package("def test_x(client):\n    assert client.get('/courses').status_code == 200\n",
                        test_path="tests/test_api.py")
        files["tests/conftest.py"] = ("import pytest\nfrom fastapi.testclient import TestClient\n"
                                      "from main import app\n\n@pytest.fixture\ndef client():\n"
                                      "    return TestClient(app)\n")
        self.assertEqual(check_tests_target_backend(files), [])

    def test_url_from_environment_is_not_flagged(self):
        test_code = ("import os\nfrom main import app\nfrom fastapi.testclient import TestClient\n"
                     "APP = os.getenv('APP', 'x')\nclient = TestClient(APP)\ndef test_x():\n    pass\n")
        self.assertEqual(check_tests_target_backend(package(test_code)), [])


class BackendNotImportedTests(unittest.TestCase):
    def test_test_file_without_backend_import_is_reported(self):
        test_code = code("""
            import requests

            def test_list_courses():
                assert requests.get("http://localhost:8000/courses").status_code == 200
        """)
        res = check_tests_target_backend(package(test_code))
        self.assertEqual(len(res), 1)
        self.assertIn(res[0].severity, ("WARNING", "CRITICAL"))
        self.assertEqual(res[0].file_path, "test_api.py")
        self.assertIn("import etmiyor", res[0].issue)
        self.assertIn("satır 3", res[0].issue)
        self.assertIn("from main import app", res[0].actionable_suggestion)

    def test_import_of_a_module_that_is_not_delivered(self):
        # backend teslimatta backend_task_be_1.py adıyla; test olmayan 'main'i import ediyor
        res = check_tests_target_backend(package(GOOD_TEST, backend_path="backend_task_be_1.py"))
        self.assertEqual(len(res), 1)
        self.assertIn("backend_task_be_1.py", res[0].issue)
        self.assertIn("from backend_task_be_1 import app", res[0].actionable_suggestion)

    def test_star_suffix_and_tests_dir_are_detected(self):
        bad = "def test_x():\n    assert 1\n"
        for path in ("courses_test.py", "tests/check_api.py"):
            with self.subTest(path):
                res = check_tests_target_backend(package(bad, test_path=path))
                self.assertEqual([f.file_path for f in res], [path])


class TestClientGivenTextTests(unittest.TestCase):
    def test_url_literal(self):
        test_code = ("from main import app\nfrom fastapi.testclient import TestClient\n"
                     "client = TestClient(\"http://localhost:8000\")\ndef test_x():\n    pass\n")
        res = check_tests_target_backend(package(test_code))
        self.assertEqual(len(res), 1)
        self.assertIn(res[0].severity, ("WARNING", "CRITICAL"))
        self.assertIn("satır 3", res[0].issue)
        self.assertIn("http://localhost:8000", res[0].issue)
        self.assertIn("TestClient'a FastAPI app nesnesi verilmeli", res[0].actionable_suggestion)
        self.assertIn("TestClient(app)", res[0].actionable_suggestion)

    def test_string_constant_variable(self):
        test_code = ("from main import app\nfrom fastapi.testclient import TestClient\n"
                     "BASE_URL = \"http://127.0.0.1:8000\"\nclient = TestClient(BASE_URL)\n"
                     "def test_x():\n    pass\n")
        res = check_tests_target_backend(package(test_code))
        self.assertEqual(len(res), 1)
        self.assertIn("BASE_URL", res[0].issue)
        self.assertIn("satır 4", res[0].issue)

    def test_app_keyword_with_url_and_aliased_class(self):
        test_code = ("from main import app\nfrom fastapi.testclient import TestClient as TC\n"
                     "c = TC(app='http://localhost:8000')\ndef test_x():\n    pass\n")
        self.assertEqual(len(check_tests_target_backend(package(test_code))), 1)

    def test_dec6_file_reports_both_rules(self):
        res = check_tests_target_backend(package(DEC6_TEST))
        self.assertEqual(len(res), 2)
        self.assertTrue(all(f.file_path == "test_api.py" for f in res))
        self.assertIn("import etmiyor", issues(res))
        self.assertIn("BASE_URL", issues(res))


class RobustnessTests(unittest.TestCase):
    def test_delivery_without_backend(self):
        files = {"index.html": PAGE, "test_page.py": "def test_x():\n    assert True\n"}
        self.assertEqual(check_tests_target_backend(files), [])

    def test_no_backend_still_flags_url_testclient(self):
        files = {"test_api.py": "from fastapi.testclient import TestClient\nc = TestClient('http://x')\n"}
        self.assertEqual(len(check_tests_target_backend(files)), 1)

    def test_syntax_error_in_test_file(self):
        res = check_tests_target_backend(package("def test_x(:\n    TestClient('http://x')\n"))
        self.assertEqual(res, [])

    def test_syntax_error_in_backend(self):
        files = package("import requests\ndef test_x():\n    pass\n")
        files["main.py"] = "from fastapi import FastAPI\napp = FastAPI(\n"
        res = check_tests_target_backend(files)
        self.assertEqual(len(res), 1)  # backend hâlâ FastAPI tanımlıyor sayılır

    def test_non_test_files_never_flagged(self):
        files = {
            "main.py": BACKEND + "\nBASE_URL = 'http://x'\n",
            "client.py": "from fastapi.testclient import TestClient\nc = TestClient('http://x')\n",
            "testing_utils.js": "fetch('/courses')",
            "index.html": PAGE,
            "schema.sql": SCHEMA,
            "tests/helpers.py": "def make():\n    return 1\n",
            "tests/__init__.py": "",
        }
        self.assertEqual(check_tests_target_backend(files), [])

    def test_empty_and_non_string_content(self):
        self.assertEqual(check_tests_target_backend({}), [])
        self.assertEqual(check_tests_target_backend({"test_a.py": None, "main.py": BACKEND}), [])


def llm_says_approved():
    response = MagicMock(status_code=200)
    response.json.return_value = {"response": json.dumps(
        {"summary": "APPROVED: tüm dosyalar uyumlu", "findings": []})}
    return patch("src.agents.integration_agent.requests.post", return_value=response)


def per_file_review(report):
    """orchestrator.py'deki output_files.review_status eşlemesi (dosya yolu birebir eşleşen bulgudan)."""
    review = {p: "APPROVED" for p in report.inspected_files}
    for f in report.findings:
        if f.file_path in review:
            if f.severity == "CRITICAL":
                review[f.file_path] = "REJECTED"
            elif f.severity == "WARNING" and review[f.file_path] != "REJECTED":
                review[f.file_path] = "REVIEW_REQUIRED"
    return review


class FinalDecisionTests(unittest.TestCase):
    def test_bad_test_file_is_not_approved_even_if_model_approves(self):
        with llm_says_approved() as post:
            report = IntegrationAgent(use_llm=True).inspect_artifacts(package(DEC6_TEST), use_llm=True)
        post.assert_called_once()
        self.assertNotEqual(report.status, "APPROVED")
        self.assertNotEqual(per_file_review(report)["test_api.py"], "APPROVED")
        self.assertIn("TestClient", issues(f for f in report.findings if f.file_path == "test_api.py"))

    def test_good_test_file_stays_approved_per_file(self):
        with llm_says_approved():
            report = IntegrationAgent(use_llm=True).inspect_artifacts(package(GOOD_TEST), use_llm=True)
        self.assertEqual(per_file_review(report)["test_api.py"], "APPROVED")

    def test_final_package_verification_also_reports_it(self):
        report = IntegrationAgent(use_llm=False).verify_final_package(package(DEC6_TEST))
        self.assertNotEqual(per_file_review(report)["test_api.py"], "APPROVED")

    def test_fallback_template_test_file_is_reported_once(self):
        # yedek şablondan gelen test dosyası zaten WARNING alır (çözüm: görevi yeniden çalıştırmak)
        upstream = {"task-qa-1": {"generation_mode": "fallback", "files_generated": ["test_api.py"]}}
        report = IntegrationAgent(use_llm=False).inspect_artifacts(package(DEC6_TEST), upstream_artifacts=upstream)
        on_test = [f for f in report.findings if f.file_path == "test_api.py"]
        self.assertEqual(len(on_test), 1)
        self.assertIn("yedek şablon", on_test[0].issue)
        self.assertEqual(per_file_review(report)["test_api.py"], "REVIEW_REQUIRED")

    def test_crashing_check_does_not_approve(self):
        with patch("src.agents.integration_agent.check_tests_target_backend", side_effect=RuntimeError):
            report = IntegrationAgent(use_llm=False).inspect_artifacts(package(GOOD_TEST))
        self.assertIn("Test dosyası ↔ backend denetimi çalıştırılamadı", issues(report.findings))
        self.assertNotEqual(report.status, "APPROVED")


# ---------------------------------------------------------------------------
# Gerçek run regresyonları (7 Ara, "test çıktı" klasöründeki kurs-kayit-sistemi ve etkinlik-planlama-2)
# ---------------------------------------------------------------------------
# Test dosyalarının ilgili kısmı birebir; backend yalnızca gereken minimal iskelet. Gerçek backend modül
# düzeyinde `if "DB_LOCK" not in globals():` içerir: içe aktarılan adın denetimi bu yüzden atlanmamalı.
RUN_BACKEND = code("""
    import threading
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel

    app = FastAPI()
    DB_LOCK = threading.RLock()

    class Credentials(BaseModel):
        username: str
        password: str

    @app.post("/register", status_code=201)
    def register(c: Credentials):
        return {"id": 1, "username": c.username}

    @app.post("/login")
    def login(c: Credentials):
        return {"token": "t"}

    @app.post("/events")
    def create_event(body: dict):
        return {"id": 1, **body}

    @app.get("/events")
    def list_events():
        return []

    @app.post("/events/{id}/attend")
    def attend(id: int):
        return {"id": 1, "event_id": id}

    @app.post("/attendances/{id}/cancel")
    def cancel(id: int):
        return {"id": id}

    if "DB_LOCK" not in globals():
        DB_LOCK = threading.RLock()
""")
KURS_TEST = code('''
    import pytest
    from fastapi.testclient import TestClient

    # Assuming the backend is running on localhost:8000
    client = TestClient("http://localhost:8000")

    def test_register_user():
        response = client.post("/register", json={"username": "testuser", "password": "testpass"})
        assert response.status_code == 200
        assert "id" in response.json()
''')
ETKINLIK_TEST = code('''
    import pytest
    from fastapi.testclient import TestClient
    from backend_task_be_1 import app, auth_headers

    client = TestClient(app)

    def test_create_event():
        headers = auth_headers()
        response = client.post("/events", json={"title": "test title"}, headers=headers)
        assert response.status_code in (200, 201)
''')


def run_package(test_code):
    return {"backend_task_be_1.py": RUN_BACKEND, "test_task_qa_1.py": test_code,
            "database/schema_task_db_1.sql": SCHEMA, "index.html": PAGE}


class RealRunRegressionTests(unittest.TestCase):
    def reports(self, test_code):
        agent = IntegrationAgent(use_llm=False)
        files = run_package(test_code)
        return agent.inspect_artifacts(files), agent.verify_final_package(files)

    def test_kurs_url_testclient_without_backend_import(self):
        for report in self.reports(KURS_TEST):
            on_test = [f.issue for f in report.findings if f.file_path == "test_task_qa_1.py"]
            self.assertEqual(len(on_test), 3, on_test)
            self.assertIn("import etmiyor (satır 5)", on_test[0])
            self.assertIn("satır 5: TestClient'a FastAPI app nesnesi yerine metin", on_test[1])
            # gerçek run'da da kalan ikinci hata: register 201 döner, test 200 bekliyor (Kural 5)
            self.assertIn("satır 9: test_register_user 'POST /register' yanıtında 200 bekliyor", on_test[2])
            self.assertEqual(per_file_review(report)["test_task_qa_1.py"], "REVIEW_REQUIRED")

    def test_etkinlik_imports_a_name_the_backend_does_not_define(self):
        self.assertEqual(check_tests_target_backend(run_package(ETKINLIK_TEST)), [])  # backend'i doğru import ediyor
        for report in self.reports(ETKINLIK_TEST):
            on_test = [f for f in report.findings if f.file_path == "test_task_qa_1.py"]
            self.assertEqual(len(on_test), 1, [f.issue for f in on_test])
            self.assertEqual(on_test[0].severity, "WARNING")
            self.assertIn("'auth_headers'", on_test[0].issue)
            self.assertIn("backend_task_be_1.py", on_test[0].issue)
            self.assertEqual(per_file_review(report)["test_task_qa_1.py"], "REVIEW_REQUIRED")

    def test_etkinlik_with_defined_name_is_clean(self):
        fixed = ETKINLIK_TEST.replace("from backend_task_be_1 import app, auth_headers",
                                      "from backend_task_be_1 import app")
        package = run_package(fixed.replace("headers = auth_headers()", "headers = {}"))
        report = IntegrationAgent(use_llm=False).inspect_artifacts(package)
        self.assertEqual(per_file_review(report)["test_task_qa_1.py"], "APPROVED")


# ---------------------------------------------------------------------------
# Test dosyası kalite kuralları (7 Ara kör nokta ölçümü): her kural için bulgu çıkan / çıkmayan durum
# ---------------------------------------------------------------------------
# Kör nokta matrisinin temiz temeli (etkinlik run'ı, 8/8 geçen sürüm) ile aynı biçimde: iskeletteki
# /register status_code=201, rotalar /events, /events/{id}/attend, /attendances/{id}/cancel.
EVENTS_BACKEND = RUN_BACKEND
CLEAN_EVENTS_TEST = code('''
    import uuid
    from fastapi.testclient import TestClient
    from backend_task_be_1 import app

    client = TestClient(app)

    def auth_headers():
        u = "user_" + uuid.uuid4().hex[:8]
        assert client.post("/register", json={"username": u, "password": "secret123"}).status_code in (200, 201)
        t = client.post("/login", json={"username": u, "password": "secret123"}).json()["token"]
        return {"Authorization": "Bearer " + t}

    def test_create_event():
        r = client.post("/events", json={"title": "t"}, headers=auth_headers())
        assert r.status_code in (200, 201)

    def test_list_events():
        assert client.get("/events?page=1", headers=auth_headers()).status_code == 200

    def test_attend_and_cancel():
        headers = auth_headers()
        ev = client.post("/events", json={"title": "t"}, headers=headers).json()["id"]
        att = client.post(f"/events/{ev}/attend", headers=headers).json()["id"]
        assert client.post("/attendances/" + str(att) + "/cancel", headers=headers).status_code == 200

    def test_register():
        response = client.post("/register", json={"username": "u1", "password": "secret123"})
        assert response.status_code == 201

    def test_docs():
        assert client.get("/docs").status_code == 200
''')


def events(test_code, backend=EVENTS_BACKEND, test_path="test_task_qa_1.py"):
    return {"backend_task_be_1.py": backend, test_path: test_code, "index.html": PAGE}


QUALITY_CHECKS = (check_tests_without_test_functions, check_duplicate_test_names, check_import_time_network,
                  check_test_routes_exist, check_created_status_expectations)


class QualityRulesCleanBaseTests(unittest.TestCase):
    def test_clean_base_has_no_new_findings(self):
        for check in QUALITY_CHECKS:
            with self.subTest(check.__name__):
                self.assertEqual(check(events(CLEAN_EVENTS_TEST)), [])

    def test_clean_base_stays_approved_per_file(self):
        report = IntegrationAgent(use_llm=False).inspect_artifacts(events(CLEAN_EVENTS_TEST))
        self.assertEqual(per_file_review(report)["test_task_qa_1.py"], "APPROVED")


class NoTestFunctionsRuleTests(unittest.TestCase):
    def test_file_without_tests(self):
        res = check_tests_without_test_functions(events(CLEAN_EVENTS_TEST.replace("def test_", "def check_")))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].severity, "WARNING")
        self.assertIn("test_task_qa_1.py (satır 1)", res[0].issue)
        self.assertIn("def test_", res[0].actionable_suggestion)

    def test_helpers_and_class_tests_are_not_flagged(self):
        files = events("import unittest\nclass TestX(unittest.TestCase):\n    def test_a(self):\n        pass\n")
        files["test_helpers.py"] = "def make():\n    return 1\n"
        files["test_more.py"] = "from test_helpers import make\ndef test_make():\n    assert make() == 1\n"
        files["conftest.py"] = "import pytest\n"
        self.assertEqual(check_tests_without_test_functions(files), [])


class DuplicateTestNameRuleTests(unittest.TestCase):
    def test_second_definition_is_reported(self):
        res = check_duplicate_test_names(events(CLEAN_EVENTS_TEST.replace("def test_list_events", "def test_create_event")))
        self.assertEqual(len(res), 1)
        self.assertIn("satır 17: 'test_create_event' ikinci kez tanımlanıyor (ilki satır 13)", res[0].issue)
        self.assertIn("sessizce siliyor", res[0].issue)
        self.assertIn("Satır 17", res[0].actionable_suggestion)

    def test_same_name_in_different_classes_or_helpers_is_fine(self):
        test_code = code("""
            class TestA:
                def test_x(self):
                    pass
            class TestB:
                def test_x(self):
                    pass
            def helper():
                pass
            def helper():
                pass
            def test_x():
                pass
        """)
        self.assertEqual(check_duplicate_test_names(events(test_code)), [])

    def test_duplicate_inside_one_class(self):
        test_code = "class TestA:\n    def test_x(self):\n        pass\n    def test_x(self):\n        pass\n"
        res = check_duplicate_test_names(events(test_code))
        self.assertEqual(len(res), 1)
        self.assertIn("'TestA.test_x'", res[0].issue)


class ImportTimeNetworkRuleTests(unittest.TestCase):
    def test_module_level_requests_httpx_urlopen(self):
        cases = {
            "requests": "import requests\nrequests.get('http://localhost:8000/health')\n",
            "alias": "import httpx as hx\nTOKEN = hx.post('http://localhost:8000/login', json={}).json()\n",
            "from-import": "from requests import get\nget('http://localhost:8000')\n",
            "urlopen": "from urllib.request import urlopen\nurlopen('http://localhost:8000')\n",
            "in if": "import requests, os\nif os.getenv('X'):\n    requests.get('http://x')\n",
        }
        for label, head in cases.items():
            with self.subTest(label):
                res = check_import_time_network(events(head + "def test_x():\n    pass\n"))
                self.assertEqual(len(res), 1)
                self.assertIn("modül düzeyinde ağ isteği", res[0].issue)
                self.assertIn("TestClient(app)", res[0].actionable_suggestion)

    def test_calls_inside_functions_or_main_guard_are_fine(self):
        test_code = code("""
            import requests, httpx, pytest
            session = requests.Session()
            client = httpx.Client(base_url="http://x")

            @pytest.fixture
            def live():
                return requests.get("http://localhost:8000")

            class TestLive:
                data = None
                def test_x(self):
                    requests.post("http://localhost:8000")

            def test_y():
                assert httpx.get("http://localhost:8000")

            if __name__ == "__main__":
                requests.get("http://localhost:8000")
        """)
        self.assertEqual(check_import_time_network(events(test_code)), [])


class RouteExistsRuleTests(unittest.TestCase):
    def test_missing_route_is_reported(self):
        test_code = CLEAN_EVENTS_TEST + '\ndef test_stats():\n    assert client.get("/events/stats").status_code == 200\n'
        res = check_test_routes_exist(events(test_code))
        self.assertEqual(len(res), 1)
        self.assertIn("'GET /events/stats'", res[0].issue)
        self.assertIn("satır 34", res[0].issue)
        self.assertIn("/events/stats", res[0].actionable_suggestion)

    def test_fixture_client_and_fstring_paths(self):
        test_code = "def test_x(client):\n    client.delete(f'/bookings/{1}')\n"
        self.assertEqual(len(check_test_routes_exist(events(test_code))), 1)
        ok = "def test_x(client):\n    client.post(f'/events/{1}/attend')\n"
        self.assertEqual(check_test_routes_exist(events(ok)), [])

    def test_rule_skips_when_routes_are_unknown(self):
        bad_call = CLEAN_EVENTS_TEST + '\ndef test_stats():\n    client.get("/events/stats")\n'
        backends = {
            "dynamic path": EVENTS_BACKEND + "\nPATH = '/x'\n@app.get(PATH)\ndef x():\n    return 1\n",
            "add_api_route variable": EVENTS_BACKEND + "\nfor p in ['/a']:\n    app.add_api_route(p, list_events)\n",
            "third-party router": "from fastapi_users import FastAPIUsers\n" + EVENTS_BACKEND
                                  + "\nusers = FastAPIUsers()\napp.include_router(users.get_auth_router())\n",
            "external router name": "from fastapi_users.router import auth_router\n" + EVENTS_BACKEND
                                    + "\napp.include_router(auth_router)\n",
            "syntax error": EVENTS_BACKEND + "\ndef broken(:\n",
            "catch-all path": EVENTS_BACKEND + "\n@app.get('/{rest:path}')\ndef spa(rest: str):\n    return rest\n",
            "no routes": "from fastapi import FastAPI\napp = FastAPI()\n",
        }
        for label, backend in backends.items():
            with self.subTest(label):
                self.assertEqual(check_test_routes_exist(events(bad_call, backend=backend)), [])

    def test_local_router_and_mount_are_resolved(self):
        router = "from fastapi import APIRouter\nrouter = APIRouter(prefix='/stats')\n@router.get('')\ndef s():\n    return {}\n"
        backend = "from routers import router\nfrom fastapi.staticfiles import StaticFiles\n" + EVENTS_BACKEND \
                  + "\napp.include_router(router)\napp.mount('/static', StaticFiles(directory='s'))\n"
        files = events(CLEAN_EVENTS_TEST + '\ndef test_s():\n    client.get("/stats")\n    client.get("/static/app.js")\n',
                       backend=backend)
        files["routers.py"] = router
        self.assertEqual(check_test_routes_exist(files), [])

    def test_requests_to_other_hosts_are_not_route_calls(self):
        test_code = CLEAN_EVENTS_TEST + '\nimport requests\ndef test_ext():\n    requests.get("/nothing")\n'
        self.assertEqual(check_test_routes_exist(events(test_code)), [])


class CreatedStatusRuleTests(unittest.TestCase):
    def test_200_expected_from_201_route(self):
        bad = CLEAN_EVENTS_TEST.replace("assert response.status_code == 201", "assert response.status_code == 200")
        res = check_created_status_expectations(events(bad))
        self.assertEqual(len(res), 1)
        self.assertIn("satır 28: test_register 'POST /register' yanıtında 200 bekliyor", res[0].issue)
        self.assertIn("status_code=201", res[0].issue)
        self.assertIn("== 201", res[0].actionable_suggestion)

    def test_inline_call_and_status_constant(self):
        test_code = "from backend_task_be_1 import app\nfrom fastapi.testclient import TestClient\nc = TestClient(app)\n" \
                    "def test_r():\n    assert c.post('/register', json={}).status_code == 200\n"
        backend = EVENTS_BACKEND.replace("status_code=201", "status_code=status.HTTP_201_CREATED") \
                                .replace("from fastapi import FastAPI", "from fastapi import FastAPI, status")
        self.assertEqual(len(check_created_status_expectations(events(test_code, backend=backend))), 1)

    def test_not_flagged_when_binding_is_uncertain(self):
        cases = {
            "in (200, 201)": "    r = client.post('/register', json={})\n    assert r.status_code in (200, 201)\n",
            "rebound": "    r = client.post('/register', json={})\n    r = client.get('/events')\n    assert r.status_code == 200\n",
            "assign in if": "    if True:\n        r = client.post('/register', json={})\n    assert r.status_code == 200\n",
            "assert in loop": "    r = client.post('/register', json={})\n    for _ in [1]:\n        assert r.status_code == 200\n",
            "200 route": "    r = client.post('/login', json={})\n    assert r.status_code == 200\n",
            "rebound by with": "    r = client.post('/register', json={})\n    with open('x') as r:\n        pass\n"
                               "    assert r.status_code == 200\n",
        }
        head = CLEAN_EVENTS_TEST.split("def test_create_event")[0]
        for label, body in cases.items():
            with self.subTest(label):
                self.assertEqual(check_created_status_expectations(events(head + "def test_x():\n" + body)), [])

    def test_handler_overriding_status_is_skipped(self):
        backend = EVENTS_BACKEND.replace('    return {"id": 1, "username": c.username}',
                                         '    return JSONResponse({"id": 1}, status_code=200)')
        bad = CLEAN_EVENTS_TEST.replace("assert response.status_code == 201", "assert response.status_code == 200")
        self.assertEqual(check_created_status_expectations(events(bad, backend=backend)), [])


class QualityRulesWiringTests(unittest.TestCase):
    VARIANTS = {
        "check_tests_without_test_functions": CLEAN_EVENTS_TEST.replace("def test_", "def check_"),
        "check_duplicate_test_names": CLEAN_EVENTS_TEST.replace("def test_list_events", "def test_create_event"),
        "check_import_time_network": CLEAN_EVENTS_TEST.replace(
            "client = TestClient(app)", "import requests\nrequests.get('http://localhost:8000/health')\nclient = TestClient(app)"),
        "check_test_routes_exist": CLEAN_EVENTS_TEST + '\ndef test_stats():\n    client.get("/events/stats")\n',
        "check_created_status_expectations": CLEAN_EVENTS_TEST.replace(
            "assert response.status_code == 201", "assert response.status_code == 200"),
    }

    def test_each_rule_makes_the_file_review_required_even_if_model_approves(self):
        for name, variant in self.VARIANTS.items():
            with self.subTest(name), llm_says_approved():
                agent = IntegrationAgent(use_llm=True)
                for report in (agent.inspect_artifacts(events(variant), use_llm=True),
                               agent.verify_final_package(events(variant))):
                    self.assertEqual(per_file_review(report)["test_task_qa_1.py"], "REVIEW_REQUIRED")

    def test_disabling_a_rule_lets_its_variant_through(self):
        # sağlama: kural kapatılınca o varyant APPROVED'a düşer, yani bulguyu gerçekten bu kural üretiyor
        for name, variant in self.VARIANTS.items():
            with self.subTest(name), patch(f"src.agents.integration_agent.{name}", return_value=[]):
                report = IntegrationAgent(use_llm=False).inspect_artifacts(events(variant))
                self.assertEqual(per_file_review(report)["test_task_qa_1.py"], "APPROVED")

    def test_fallback_template_files_are_skipped(self):
        upstream = {"task-qa-1": {"generation_mode": "fallback", "files_generated": ["test_task_qa_1.py"]}}
        for name, variant in self.VARIANTS.items():
            with self.subTest(name):
                report = IntegrationAgent(use_llm=False).inspect_artifacts(events(variant), upstream_artifacts=upstream)
                on_test = [f.issue for f in report.findings if f.file_path == "test_task_qa_1.py"]
                self.assertEqual(len(on_test), 1, on_test)
                self.assertIn("yedek şablon", on_test[0])

    def test_crashing_rule_is_reported(self):
        labels = {"check_tests_without_test_functions": "Test fonksiyonu yok", "check_duplicate_test_names": "Çift test adı",
                  "check_import_time_network": "Import anında ağ isteği",
                  "check_test_routes_exist": "Testteki rota ↔ backend",
                  "check_created_status_expectations": "201 rotasında 200 beklentisi"}
        for name, label in labels.items():
            with self.subTest(name), patch(f"src.agents.integration_agent.{name}", side_effect=RuntimeError):
                report = IntegrationAgent(use_llm=False).inspect_artifacts(events(CLEAN_EVENTS_TEST))
                self.assertIn(f"{label} denetimi çalıştırılamadı", issues(report.findings))
                self.assertNotEqual(report.status, "APPROVED")


if __name__ == "__main__":
    unittest.main()

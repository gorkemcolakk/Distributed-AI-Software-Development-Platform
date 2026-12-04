"""
5 Ara: Integration incelemesi yedek şablon (modelsiz) çıktılarını bulgu yapar.

4 Aralık'taki /api/v1/items, BackendAgent'ın yedek şablonuydu: model cevap vermeyince ajan SUCCESS ile sabit
bir dosya döndürür (synthesis_mode="safe_fallback"), sözleşmeyi yok sayar. O çalıştırmanın gerçek çıktısı
elimizde olmadığı için paket yapay: backend dosyası gerçek BackendAgent'ın yedek çıktısıdır.

Önem: sözleşme varken backend / sayfa / şema CRITICAL; sözleşme yoksa ya da dosya başka türdeyse WARNING.
Kaynak: önce upstream_artifacts[*].synthesis_mode / generation_mode, yoksa dosyadaki şablon işaretleri.
"""
import json
import unittest
from unittest.mock import MagicMock, patch

from src.agents.backend_agent import BackendAgent
from src.agents.integration_agent import IntegrationAgent
from src.agents.integration_checks import check_fallback_artifacts

CONTRACT = {
    "entities": [{"name": "Book", "table": "books", "fields": ["title", "author"]},
                 {"name": "Loan", "table": "loans", "fields": ["book_id", "member_name"]}],
    "endpoints": [{"method": "GET", "path": "/books"}, {"method": "POST", "path": "/books"},
                  {"method": "GET", "path": "/loans"}, {"method": "POST", "path": "/loans"}],
}
MODEL_PAGE = "<html><body><script>fetch('/books'); fetch('/loans')</script></body></html>"
MODEL_SCHEMA = ("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, author TEXT);\n"
                "CREATE TABLE loans (id INTEGER PRIMARY KEY, book_id INTEGER, member_name TEXT);")
MODEL_BACKEND = "from fastapi import FastAPI\napp = FastAPI()\n" + "\n".join(f'@app.{m.lower()}("{p}")\ndef f{i}():\n    return []\n'
                          for i, (m, p) in enumerate([("GET", "/books"), ("POST", "/books"),
                                                      ("GET", "/loans"), ("POST", "/loans")]))


def backend_fallback_output():
    """Model kapalıyken sözleşmeli backend görevine gerçek BackendAgent'ın verdiği yanıt."""
    result = BackendAgent(use_ollama=False).execute_task({
        "task_id": "task-be-1", "title": "Backend API", "category": "BACKEND",
        "description": "Implement every endpoint of the shared contract.",
        "context_artifacts": {"shared_contract": CONTRACT}})
    assert result.status == "SUCCESS"  # yerel yedek başarı sayılır: sorunun kökü
    return result.output_artifacts


def upstream_entry(artifacts):
    """Orkestratörün Integration'a gönderdiği özet (dosya içerikleri çıkarılır, adları kalır)."""
    compact = {k: v for k, v in artifacts.items() if k not in ("files", "generated_code")}
    compact["files_generated"] = [f["filename"] for f in artifacts["files"]]
    return compact


def llm_says_approved():
    response = MagicMock(status_code=200)
    response.json.return_value = {"response": json.dumps({"summary": "Uyumlu.", "findings": []})}
    return response


class Dec4FallbackRegressionTests(unittest.TestCase):
    @patch("src.agents.integration_agent.requests.post")
    def test_dec4_fallback_backend_is_critical_and_review_is_rejected(self, mock_post):
        mock_post.return_value = llm_says_approved()
        backend = backend_fallback_output()
        backend_path = backend["files"][0]["filename"]
        self.assertIn("/api/v1/items", backend["files"][0]["content"])  # 4 Aralık'taki rota
        files = {backend_path: backend["files"][0]["content"], "schema.sql": MODEL_SCHEMA, "index.html": MODEL_PAGE}
        task = {"task_id": "task-int-1", "run_id": "run-dec4", "category": "INTEGRATION", "use_llm": True,
                "output_artifacts": files,
                "context_artifacts": {"shared_contract": CONTRACT,
                                      "upstream_artifacts": {"task-be-1": upstream_entry(backend)}}}

        out = IntegrationAgent(use_llm=True).execute_task(task).output_artifacts

        self.assertEqual(out["status"], "REJECTED")
        fallback = [f for f in out["findings"] if "yedek şablon" in f["issue"]]
        self.assertEqual([(f["file_path"], f["severity"]) for f in fallback], [(backend_path, "CRITICAL")])
        self.assertIn("safe_fallback", fallback[0]["issue"])          # kayıttan geldi, dosya işaretinden değil
        self.assertIn("task-be-1", fallback[0]["issue"])


class FallbackSourceTests(unittest.TestCase):
    def test_metadata_detects_file_without_marker(self):
        # Frontend / Testing şablonları dosyada işaret taşımaz: yalnızca generation_mode söyler
        upstream = {"task-fe-1": {"generation_mode": "fallback", "fallback_reason": "TIMEOUT",
                                  "files_generated": ["ui_task_fe_1.html"]}}
        files = {"ui_task_fe_1.html": MODEL_PAGE}
        res = check_fallback_artifacts(files, upstream, CONTRACT)
        self.assertEqual([(f.file_path, f.severity) for f in res], [("ui_task_fe_1.html", "CRITICAL")])
        self.assertIn("TIMEOUT", res[0].issue)

    def test_marker_detects_file_without_metadata(self):
        # Şablon modunda Integration yalnızca task-qa-1'e bağlıdır: backend kaydı gelmez, işaret yakalar
        backend = backend_fallback_output()
        files = {"backend/main.py": backend["files"][0]["content"]}
        res = check_fallback_artifacts(files, {}, CONTRACT)
        self.assertEqual([(f.file_path, f.severity) for f in res], [("backend/main.py", "CRITICAL")])
        self.assertIn("işaret", res[0].issue)

    def test_reported_name_is_matched_to_renamed_workspace_path(self):
        upstream = {"task-db-1": {"generation_mode": "template", "files_generated": ["schema_task_db_1.sql"]}}
        files = {"database/schema_task_db_1.sql": MODEL_SCHEMA}
        res = check_fallback_artifacts(files, upstream, CONTRACT)
        self.assertEqual([f.file_path for f in res], ["database/schema_task_db_1.sql"])

    def test_model_output_is_not_flagged(self):
        upstream = {"task-be-1": {"synthesis_mode": "ollama_inference", "files_generated": ["main.py"]},
                    "task-fe-1": {"generation_mode": "ollama", "files_generated": ["index.html"]}}
        files = {"main.py": MODEL_BACKEND, "index.html": MODEL_PAGE, "schema.sql": MODEL_SCHEMA}
        self.assertEqual(check_fallback_artifacts(files, upstream, CONTRACT), [])
        report = IntegrationAgent(use_llm=False).inspect_artifacts(
            files, use_llm=False, shared_contract=CONTRACT, upstream_artifacts=upstream)
        self.assertEqual(report.status, "APPROVED", [f.issue for f in report.findings])


class FallbackSeverityTests(unittest.TestCase):
    UPSTREAM = {"task-be-1": {"synthesis_mode": "safe_fallback", "files_generated": ["main.py"]},
                "task-fe-1": {"generation_mode": "template", "files_generated": ["index.html"]},
                "task-db-1": {"generation_mode": "fallback", "files_generated": ["schema.sql"]},
                "task-qa-1": {"generation_mode": "fallback", "files_generated": ["test_api.py"]}}
    FILES = {"main.py": MODEL_BACKEND, "index.html": MODEL_PAGE, "schema.sql": MODEL_SCHEMA,
             "test_api.py": "def test_x():\n    assert True\n"}

    def severities(self, contract):
        return {f.file_path: f.severity for f in check_fallback_artifacts(self.FILES, self.UPSTREAM, contract)}

    def test_with_contract_backend_page_schema_are_critical_tests_warning(self):
        self.assertEqual(self.severities(CONTRACT), {"main.py": "CRITICAL", "index.html": "CRITICAL",
                                                     "schema.sql": "CRITICAL", "test_api.py": "WARNING"})

    def test_without_contract_everything_is_warning(self):
        for contract in (None, {}, {"endpoints": []}):
            with self.subTest(contract=contract):
                self.assertEqual(set(self.severities(contract).values()), {"WARNING"})
                self.assertEqual(len(self.severities(contract)), 4)


if __name__ == "__main__":
    unittest.main()

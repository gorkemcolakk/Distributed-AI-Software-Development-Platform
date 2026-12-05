"""
5 Ara: şablon modunda (sözleşmesiz) Integration incelemesi REVIEW_REQUIRED döner. Bu, dosya bazlı
DB review_status'ü ve paketleme kuralını bozmamalı:
- Sözleşme bulgusu file_path="GENERAL" taşır; hiçbir dosyanın review_status'ünü düşürmez. Yalnızca kendi
  bulgusu olan dosya (ör. yedek şablon uyarısı) REVIEW_REQUIRED olur.
- Paket yalnızca APPROVED incelemede yazılır (S4-05 Checklist 4); sözleşmesiz paket yazılmaz.
"""
import os
import tempfile
import unittest

from src.agents.backend_agent import BackendAgent
from src.agents.database_agent import DatabaseAgent
from src.agents.frontend_agent import FrontendAgent
from src.agents.integration_agent import IntegrationAgent
from src.agents.testing_agent import TestingAgent
from src.master import db_manager
from src.master.capability_eval import CapabilityEvaluator
from src.master.orchestrator import MasterOrchestrator


class TemplateRunDbReviewStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "state_test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_contractless_review_keeps_every_clean_file_approved_in_db(self):
        evaluator = CapabilityEvaluator([
            FrontendAgent(use_ollama=False), BackendAgent(use_ollama=False),
            DatabaseAgent(use_ollama=False), TestingAgent(use_ollama=False),
            IntegrationAgent(use_llm=False),
        ])
        orch = MasterOrchestrator(evaluator=evaluator, db_path=self.db_path,
                                  workspace_root=os.path.join(self.tmp.name, "workspaces"))
        result = orch.process_requirement("Kütüphane yönetim sistemi", "Library")

        self.assertIsNone(result["decomposition"]["shared_contract"])  # şablon modu
        review = next(r.output_artifacts for r in orch.execution_history if r.task_id == "task-int-1")
        self.assertEqual(review["status"], "REVIEW_REQUIRED")
        # Bulgular: sözleşme uyarısı (GENERAL) + modelsiz ajanların yedek şablon uyarıları; hepsi WARNING
        self.assertEqual(review["findings"][0]["file_path"], "GENERAL")
        self.assertEqual({f["severity"] for f in review["findings"]}, {"WARNING"})
        flagged = {f["file_path"] for f in review["findings"][1:]}
        self.assertTrue(flagged)
        self.assertTrue(all("yedek şablon" in f["issue"] for f in review["findings"][1:]))
        # REVIEW_REQUIRED başarı sayılır: görev ve çalıştırma tamamlanır
        integration = next(r for r in result["task_assignments"] if r["task_id"] == "task-int-1")
        self.assertEqual(integration["status"], "COMPLETED")
        self.assertEqual(result["system_status"], "COMPLETED")

        # DB: yalnızca kendi bulgusu olan (yedek şablon) dosyalar düşer; GENERAL hiçbir dosyayı düşürmez
        files = db_manager.get_output_files_for_run(result["run_id"], self.db_path)
        statuses = {f["relative_path"]: f["review_status"] for f in files}
        self.assertEqual(statuses, {p: "REVIEW_REQUIRED" if p in flagged else "APPROVED" for p in statuses})
        self.assertIn("APPROVED", statuses.values())


class PackagingTests(unittest.TestCase):
    FILES = {"app.py": 'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/items")\ndef items():\n    return []\n',
             "schema.sql": "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT);",
             "index.html": "<html><body><script>fetch('/items')</script></body></html>"}
    CONTRACT = {"entities": [{"name": "Item", "table": "items", "fields": ["name"]}],
                "endpoints": [{"method": "GET", "path": "/items"}]}

    def _inspect(self, contract):
        root = tempfile.mkdtemp()
        agent = IntegrationAgent(workspace_root=root, use_llm=False)
        target = os.path.join(root, "pkg")
        return agent.inspect_artifacts(self.FILES, create_package_dir=target, use_llm=False,
                                       shared_contract=contract), target

    def test_approved_package_is_written(self):
        report, target = self._inspect(self.CONTRACT)
        self.assertEqual(report.status, "APPROVED", [f.issue for f in report.findings])
        self.assertEqual(sorted(os.listdir(report.package_path)), ["app.py", "index.html", "schema.sql"])

    def test_contractless_review_writes_no_package(self):
        report, target = self._inspect(None)
        self.assertEqual(report.status, "REVIEW_REQUIRED")
        self.assertIsNone(report.package_path)
        self.assertFalse(os.path.exists(target))


if __name__ == "__main__":
    unittest.main()

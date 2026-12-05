"""
S5 (Eren Görkem Çolak, 4 Dec): the Integration agent's SHA-256 manifest is built during the run, but the
Master changes the folder afterwards (repaired / Master backend, the served index.html, the run note).
In the 4 Dec library and XOX replays the delivered backend's hash differed from the manifest and index.html
was not in it. The Master now builds the manifest from the folder after its last change and refreshes the
hashes in state.db's output_files. No network, no Ollama; state.db is a temporary file.
"""

import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.master import db_manager
from src.master.capability_eval import CapabilityEvaluator
from src.master.contract_completion import fallback_contract
from src.master.orchestrator import MasterOrchestrator, delivered_manifest
from tests.test_reliable_apps import FakeAgent

BARE_BACKEND = ("from fastapi import FastAPI\napp = FastAPI()\n\n\n@app.get('/health')\ndef health():\n"
                "    return {'status': 'ok'}\n")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestDeliveredManifest(unittest.TestCase):

    def test_lists_every_delivered_file_with_the_hash_of_its_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database").mkdir()
            (root / "database" / "schema.sql").write_bytes(b"CREATE TABLE IF NOT EXISTS books (id INTEGER);\r\n")
            (root / "index.html").write_bytes("<h1>Kütüphane</h1>".encode("utf-8"))
            (root / "app.db").write_bytes(b"sqlite")  # runtime files are not part of the app
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "backend.cpython-313.pyc").write_bytes(b"x")
            (root / "empty.py").write_text("  \n", encoding="utf-8")
            report = delivered_manifest("run-1", root)
        by_path = {m["relative_path"]: m for m in report["manifests"]}
        self.assertEqual(sorted(by_path), ["database/schema.sql", "index.html"])
        self.assertEqual(by_path["database/schema.sql"]["sha256_hash"],
                         sha(b"CREATE TABLE IF NOT EXISTS books (id INTEGER);\r\n"))  # bytes as written, CRLF kept
        self.assertEqual(by_path["index.html"]["size_bytes"], len("<h1>Kütüphane</h1>".encode("utf-8")))
        self.assertEqual(report["missing_or_empty_files"], ["empty.py"])
        self.assertEqual((report["run_id"], report["catalog_status"]), ("run-1", "REVIEW_REQUIRED"))

    def test_no_folder_gives_no_manifest(self):
        self.assertIsNone(delivered_manifest("run-1", None))
        self.assertIsNone(delivered_manifest("run-1", os.path.join(tempfile.gettempdir(), "yok-klasor-4-aralik")))


class TestManifestAfterTheMastersChanges(unittest.TestCase):

    def test_manifest_and_state_db_describe_the_delivered_files(self):
        # the agents' backend has no endpoints: the Master writes its own backend and page after the agents ran
        library = fallback_contract("Kütüphane", "Kütüphane")
        evaluator = CapabilityEvaluator()
        evaluator.register_agent(FakeAgent("Be", "backend", {"backend_task_be_1.py": BARE_BACKEND}))
        evaluator.register_agent(FakeAgent("Fe", "frontend", {"ui_task_fe_1.html": "<html><body>yakında</body></html>"}))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = os.path.join(tmp.name, "state.db")
        orch = MasterOrchestrator(evaluator=evaluator, persist=True, db_path=db_path, write_artifacts=True,
                                  workspace_root=os.path.join(tmp.name, "ws"))
        orch.analyzer.decompose = lambda text, ttl: {
            "requirement_id": "r", "project_title": ttl, "raw_requirement": text, "total_tasks": 2,
            "shared_contract": library,
            "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND",
                       "description": "Backend API for the app", "dependencies": [], "required_specialty": "backend"},
                      {"task_id": "task-fe-1", "title": "Sayfa", "category": "FRONTEND",
                       "description": "Web page for the app", "dependencies": [], "required_specialty": "frontend"}]}
        # the final review (test_final_review) would set the delivered backend's review again; here only the hash
        with patch.dict(os.environ, {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "false",
                                     "MASTER_SAFETY_NET": "true", "MASTER_PAGE_BROWSER_CHECK": "false",
                                     "MASTER_FINAL_REVIEW": "false"}):
            report = orch.process_requirement("Kütüphane", "Kütüphane")
        self.assertEqual(report["delivery"]["source"], "master")
        ws = Path(report["workspace_path"])

        manifest = {m["relative_path"]: m["sha256_hash"] for m in report["artifact_manifest"]["manifests"]}
        self.assertIn("index.html", manifest)
        self.assertIn("NASIL_CALISTIRILIR.md", manifest)
        for rel, digest in manifest.items():
            self.assertEqual(digest, sha((ws / rel).read_bytes()), rel)
        self.assertNotEqual(manifest["backend_task_be_1.py"], sha(BARE_BACKEND.encode("utf-8")))

        rows = {r["relative_path"]: r for r in db_manager.get_output_files_for_run(report["run_id"], db_path=db_path)}
        backend = rows["backend_task_be_1.py"]
        self.assertEqual(backend["sha256"], manifest["backend_task_be_1.py"])  # the Master's backend, not the agent's
        self.assertEqual(backend["review_status"], "PENDING")  # the reviewed content is not what was delivered
        page = rows["ui_task_fe_1.html"]
        self.assertEqual(page["sha256"], sha("<html><body>yakında</body></html>".encode("utf-8")))  # untouched

    def test_unchanged_rows_are_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = db_manager.init_db(os.path.join(tmp, "state.db"), verbose=False)
            db_manager.create_run("run-1", "Kütüphane", db_path=db_path)
            conn = sqlite3.connect(db_path)
            try:  # a bare task row (PENDING: the COMPLETED guard needs a full record, not relevant here)
                conn.execute("INSERT INTO tasks (run_id, task_id, title) VALUES ('run-1', 't1', 'Backend')")
                for path, digest in (("a.py", "a" * 64), ("b.py", "b" * 64)):
                    conn.execute("INSERT INTO output_files (run_id, task_id, relative_path, size_bytes, sha256, "
                                 "review_status) VALUES ('run-1', 't1', ?, 1, ?, 'APPROVED')", (path, digest))
                conn.commit()
            finally:
                conn.close()
            changed = db_manager.refresh_output_file_hashes("run-1", {"a.py": (5, "a" * 64), "b.py": (7, "c" * 64),
                                                                      "index.html": (3, "d" * 64)}, db_path=db_path)
            rows = {r["relative_path"]: r for r in db_manager.get_output_files_for_run("run-1", db_path=db_path)}
        self.assertEqual(changed, 1)
        self.assertEqual((rows["a.py"]["sha256"], rows["a.py"]["review_status"]), ("a" * 64, "APPROVED"))
        self.assertEqual((rows["b.py"]["sha256"], rows["b.py"]["size_bytes"], rows["b.py"]["review_status"]),
                         ("c" * 64, 7, "PENDING"))
        self.assertNotIn("index.html", rows)  # the Master's own files have no task row; they are in the report


if __name__ == "__main__":
    unittest.main()

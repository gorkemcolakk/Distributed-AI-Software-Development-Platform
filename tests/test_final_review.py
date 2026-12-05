"""
S5 (Eren Görkem Çolak, 5 Dec): the Integration task reviews the agents' files inside the DAG, before the Master
repairs the backend and writes its page. Since #88 that review checks the shared contract, so a working app that
the Master delivered could still show REJECTED on the Quality tab. The Master now runs Elif's
verify_final_package on the delivered folder and the UI shows that result first. No network, no Ollama.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "master_agent_projesi")))

from src.master import db_manager
from src.master.capability_eval import CapabilityEvaluator
from src.master.contract_completion import fallback_contract
from src.master.orchestrator import MasterOrchestrator
from tests.test_reliable_apps import FakeAgent
import review_panel as rp

# the agent's backend serves none of the contract's endpoints and its page never calls the API
OFF_CONTRACT_BACKEND = ("from fastapi import FastAPI\napp = FastAPI()\n\n\n@app.get('/api/v1/items')\ndef items():\n"
                        "    return []\n")
DEAD_PAGE = "<html><body><h1>yakında</h1></body></html>"


def _run(env, tmp, persist=False):
    library = fallback_contract("Kütüphane", "Kütüphane")
    evaluator = CapabilityEvaluator()
    evaluator.register_agent(FakeAgent("Be", "backend", {"backend_task_be_1.py": OFF_CONTRACT_BACKEND}))
    evaluator.register_agent(FakeAgent("Fe", "frontend", {"ui_task_fe_1.html": DEAD_PAGE}))
    db_path = os.path.join(tmp, "state.db")
    orch = MasterOrchestrator(evaluator=evaluator, persist=persist, db_path=db_path, write_artifacts=True,
                              workspace_root=os.path.join(tmp, "ws"))
    orch.analyzer.decompose = lambda text, ttl: {
        "requirement_id": "r", "project_title": ttl, "raw_requirement": text, "total_tasks": 2,
        "shared_contract": library,
        "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND",
                   "description": "Backend API for the app", "dependencies": [], "required_specialty": "backend"},
                  {"task_id": "task-fe-1", "title": "Sayfa", "category": "FRONTEND",
                   "description": "Web page for the app", "dependencies": [], "required_specialty": "frontend"}]}
    base = {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "false", "MASTER_SAFETY_NET": "true",
            "MASTER_PAGE_BROWSER_CHECK": "false"}
    with patch.dict(os.environ, dict(base, **env)):
        return orch.process_requirement("Kütüphane", "Kütüphane"), db_path


class TestFinalReview(unittest.TestCase):

    def test_delivered_app_is_reviewed_after_the_masters_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, db_path = _run({}, tmp, persist=True)
            rows = {r["relative_path"]: r for r in db_manager.get_output_files_for_run(report["run_id"], db_path=db_path)}
        self.assertEqual(report["delivery"]["source"], "master")
        final = report["final_review"]
        self.assertEqual(final["review_mode"], "final")
        # the Master's backend and page follow the contract: no CRITICAL finding on what is delivered
        critical = [f for f in final["findings"] if f["severity"] == "CRITICAL"]
        self.assertEqual(critical, [], critical)
        self.assertNotEqual(final["status"], "REJECTED")
        self.assertIn("index.html", final["inspected_files"])
        self.assertNotIn("ui_task_fe_1.html", final["inspected_files"])  # replaced page, GET / serves index.html
        self.assertIn("Son paket doğrulaması", final["summary"])
        self.assertNotEqual(rows["backend_task_be_1.py"]["review_status"], "REJECTED")

    def test_the_agents_files_alone_are_rejected(self):
        """The same checks on the agents' own files: why the first review could say REJECTED."""
        from src.agents.integration_agent import IntegrationAgent
        report = IntegrationAgent(agent_id="x", name="x").verify_final_package(
            {"backend_task_be_1.py": OFF_CONTRACT_BACKEND, "ui_task_fe_1.html": DEAD_PAGE},
            shared_contract=fallback_contract("Kütüphane", "Kütüphane"))
        self.assertEqual(report.status, "REJECTED")

    def test_agent_copies_are_not_reviewed(self):
        from pathlib import Path
        from src.master.orchestrator import AGENT_COPY_DIR
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / AGENT_COPY_DIR).mkdir()
            (root / AGENT_COPY_DIR / "backend_task_be_1.py").write_text(OFF_CONTRACT_BACKEND, encoding="utf-8")
            (root / "index.html").write_text(DEAD_PAGE, encoding="utf-8")
            workspace = type("W", (), {"path": root})()
            orch = MasterOrchestrator(evaluator=CapabilityEvaluator(), persist=False)
            result = orch._final_review(workspace, fallback_contract("Kütüphane", "Kütüphane"), "run-1", None)
        self.assertEqual(result["inspected_files"], ["index.html"])

    def test_can_be_switched_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, _ = _run({"MASTER_FINAL_REVIEW": "false"}, tmp)
        self.assertIsNone(report["final_review"])

    def test_a_failing_review_does_not_break_the_run(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch("src.agents.integration_agent.IntegrationAgent.verify_final_package", side_effect=RuntimeError("x")):
            report, _ = _run({}, tmp)
        self.assertIsNone(report["final_review"])
        self.assertEqual(report["system_status"], "COMPLETED")


class _St:
    def __init__(self):
        self.out, self.expanders = [], []

    def markdown(self, text, **_):
        self.out.append(text)

    def caption(self, text):
        self.out.append(text)

    def success(self, text):
        self.out.append(text)

    def expander(self, label):
        self.expanders.append(label)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestQualityTab(unittest.TestCase):

    FIRST = {"status": "REJECTED", "summary": "ilk", "inspected_files": ["backend_task_be_1.py"], "review_mode": "llm",
             "model_used": "phi4-mini:3.8b",
             "findings": [{"file_path": "backend_task_be_1.py", "severity": "CRITICAL", "issue": "sözleşme dışı",
                           "actionable_suggestion": ""}]}
    FINAL = {"status": "APPROVED", "summary": "Son paket doğrulaması", "inspected_files": ["backend_task_be_1.py",
             "index.html"], "findings": [], "review_mode": "final"}

    def _history(self):
        return [type("R", (), {"output_artifacts": self.FIRST, "status": "SUCCESS"})()]

    def test_final_review_is_shown_first_and_the_first_review_below(self):
        st = _St()
        rp.render_review_panel(st, {"final_review": self.FINAL}, self._history())
        page = "\n".join(st.out)
        self.assertIn("Teslim edilen paketin son kontrolü", page)
        self.assertLess(page.index("ONAY") if "ONAY" in page else page.index("index.html"), page.index("sözleşme dışı"))
        self.assertEqual(len(st.expanders), 1)
        self.assertIn("ilk incelemesi", st.expanders[0])

    def test_without_final_review_the_panel_is_unchanged(self):
        st = _St()
        rp.render_review_panel(st, {}, self._history())
        self.assertEqual(st.expanders, [])
        self.assertIn("sözleşme dışı", "\n".join(st.out))


if __name__ == "__main__":
    unittest.main()

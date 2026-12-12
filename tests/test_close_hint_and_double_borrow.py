"""
S5 (Eren Görkem Çolak, 9 Dec): findings of the 8 Dec distributed runs.
- Meeting room: the cancel stub's hint said "its date field = today", so the model overwrote the meeting's
  own date on cancel. The hint now names only the verb's own date column (return_date, cancelled_at).
- Meeting room (document): section 6's business rules never reached the agents (they read 1500 characters).
  The planner now writes them into the contract ("rules") and the Backend task carries them.
- Library: a book on loan could be borrowed again through the API (the page hid the button). The smoke
  test now tries the same borrow as the second user; if it succeeds the route is blamed (and swapped).
No network, no Ollama.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.base_agent import AgentCapabilityProfile, AgentStatus, BaseAgent, TaskResult
from src.master import scaffold, smoke_test
from src.master.analyzer import PROMPT, RequirementsAnalyzer
from src.master.app_model import AppModel
from src.master.capability_eval import CapabilityEvaluator
from src.master.contract_completion import complete_contract, fallback_contract
from src.master.orchestrator import MasterOrchestrator


def model_with(table, fields):
    m = AppModel({"entities": [{"name": table.title(), "table": table,
                                "fields": [{"name": f, "type": "text"} for f in fields]}], "endpoints": []})
    m.tables[table]["state_field"] = "status"
    return m


class TestCloseHint(unittest.TestCase):

    def test_cancel_keeps_the_meeting_date(self):
        m = model_with("reservations", ["room_id", "date", "start_time", "status"])
        hint = m.hint({"role": "close", "table": "reservations", "verb": "cancel"})
        self.assertNotIn("date field = today", hint)
        self.assertNotIn("date = today", hint)
        self.assertIn("do not change any other field", hint)
        self.assertIn("iptal edildi", hint)

    def test_return_sets_only_the_return_date(self):
        m = model_with("loans", ["book_id", "loan_date", "return_date", "status"])
        hint = m.hint({"role": "close", "table": "loans", "verb": "return"})
        self.assertIn("return_date = today", hint)
        self.assertNotIn("loan_date = today", hint)

    def test_cancelled_at_is_named_but_a_reason_text_is_not(self):
        m = model_with("bookings", ["cancel_reason", "cancelled_at", "status"])
        hint = m.hint({"role": "close", "table": "bookings", "verb": "cancel"})
        self.assertIn("cancelled_at = today", hint)
        self.assertNotIn("cancel_reason = today", hint)


LIBRARY = "Kütüphane, kitap ödünç alınsın ve iade edilsin"


class TestDoubleBorrow(unittest.TestCase):

    def smoke(self, code):
        contract = fallback_contract(LIBRARY, "Kütüphane")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "backend.py").write_text(code, encoding="utf-8")
            return smoke_test.run_smoke_test(tmp, contract)

    def test_master_backend_refuses_a_second_borrow(self):
        result = self.smoke(scaffold.complete_backend(fallback_contract(LIBRARY, "Kütüphane")))
        self.assertEqual(result["status"], "PASSED", [c for c in result["checks"] if not c["ok"]])

    def test_backend_that_lends_a_lent_book_again_is_blamed(self):
        code = scaffold.complete_backend(fallback_contract(LIBRARY, "Kütüphane"))
        naive = ("    user = current_user(authorization)\n"
                 "    return insert('loans', {'book_id': id, 'user_id': user['id'], 'durum': 'aktif'})")
        code = code.replace("    return m_link('loans', 'book_id', id, {}, authorization)", naive)
        self.assertIn(naive, code)
        result = self.smoke(code)
        self.assertEqual(result["status"], "FAILED")
        bad = [c for c in result["checks"] if not c["ok"]]
        self.assertTrue(any("yeniden alınabiliyor" in (c.get("error") or "") for c in bad), bad)
        blamed = [c for c in bad if "yeniden alınabiliyor" in (c.get("error") or "")]
        self.assertEqual(blamed[0]["routes"], [["POST", "/books/{id}/borrow"]])
        self.assertTrue(smoke_test.failing_routes(result))


ROOMS = {
    "entities": [{"name": "Room", "table": "rooms", "fields": [{"name": "name", "type": "text"},
                                                               {"name": "capacity", "type": "integer"}]}],
    "endpoints": [{"method": "POST", "path": "/rooms", "request": ["name", "capacity"]},
                  {"method": "GET", "path": "/rooms"}],
    "rules": ["room capacity must be a positive number (400)", "  ", 7,
              "a reservation that is already cancelled cannot be cancelled again (409)",
              "the name is required (400)", "r4 x", "r5 x", "r6 x", "r7 x"],
}


class TestBusinessRules(unittest.TestCase):

    def test_planner_is_asked_for_rules(self):
        self.assertIn('"rules"', PROMPT)
        PROMPT.format(max_tasks=10, title="t", requirement="r")

    def test_normalize_keeps_six_short_rules(self):
        rules = RequirementsAnalyzer.normalize_contract(ROOMS)["rules"]
        self.assertEqual(len(rules), 6)
        self.assertEqual(rules[0], "room capacity must be a positive number (400)")
        self.assertNotIn("  ", rules)

    def test_no_rules_no_key(self):
        contract = RequirementsAnalyzer.normalize_contract(dict(ROOMS, rules=[]))
        self.assertNotIn("rules", contract)

    def test_completion_keeps_the_rules(self):
        contract = RequirementsAnalyzer.normalize_contract(ROOMS)
        done = complete_contract(contract, "Toplantı odası rezervasyon sistemi", "Toplantı")
        self.assertEqual(done["rules"], contract["rules"])

    def test_backend_task_carries_the_rules(self):
        seen = []

        class Recorder(BaseAgent):
            def __init__(self):
                super().__init__(agent_id="be", name="Be", model_name="be:1b",
                                 capability_profile=AgentCapabilityProfile(90, 90, 90, ["backend"]))

            def execute_task(self, task):
                seen.append(task)
                self.status = AgentStatus.IDLE
                return TaskResult(task_id=task["task_id"], agent_id="be", status="SUCCESS",
                                  output_artifacts={"files": [{"filename": "b.py", "content": "x = 1"}]},
                                  logs=[], execution_time_seconds=0.0)

        evaluator = CapabilityEvaluator()
        evaluator.register_agent(Recorder())
        orch = MasterOrchestrator(evaluator=evaluator, persist=False)
        contract = RequirementsAnalyzer.normalize_contract(ROOMS)
        orch.analyzer.decompose = lambda text, title: {
            "requirement_id": "r", "project_title": title, "raw_requirement": text, "total_tasks": 1,
            "shared_contract": contract,
            "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND",
                       "description": "Rooms API", "dependencies": [], "required_specialty": "backend"}]}
        orch.process_requirement("rooms", "Rooms")
        self.assertIn("BUSINESS RULES", seen[0]["description"])
        self.assertIn("- room capacity must be a positive number (400)", seen[0]["description"])


if __name__ == "__main__":
    unittest.main()

"""
S5-01 (Eren Görkem Çolak): run telemetry. Every attempt gets its real start / end (UTC, ms) and
duration; a run records planning, task execution and the checks after it separately, plus how much
the tasks overlapped. Stored in state.db (attempts columns, run_telemetry table) and in the report.
In-process doubles and a temporary database only; no network, no Ollama, no real state.db.
"""

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from master_agent_projesi.run_dashboard import time_split_rows
from src.agents.base_agent import AgentCapabilityProfile, AgentStatus, BaseAgent, TaskResult
from src.master import db_manager
from src.master.capability_eval import CapabilityEvaluator
from src.master.orchestrator import MasterOrchestrator, build_run_telemetry
from src.master.retry_policy import RetryPolicy


class Slow(BaseAgent):
    """Takes `seconds` per task; fails the first `fail_first` calls (transient) to force a retry."""

    def __init__(self, agent_id, specialty, seconds, fail_first=0):
        profile = AgentCapabilityProfile(coding_score=80, reasoning_score=80, context_capacity=80,
                                         specialties=[specialty])
        super().__init__(agent_id=agent_id, name=agent_id.title(), model_name=f"{agent_id}:1b",
                         capability_profile=profile)
        self.seconds, self.fail_first, self.calls = seconds, fail_first, 0

    def execute_task(self, task):
        self.calls += 1
        time.sleep(self.seconds)
        self.status = AgentStatus.IDLE
        if self.calls <= self.fail_first:
            return TaskResult(task_id=task["task_id"], agent_id=self.agent_id, status="FAILED",
                              output_artifacts={}, logs=[], execution_time_seconds=self.seconds,
                              error_message="[TIMEOUT] worker did not answer in time")
        return TaskResult(task_id=task["task_id"], agent_id=self.agent_id, status="SUCCESS",
                          output_artifacts={"files": [{"filename": f"{task['task_id']}.py", "content": "x = 1"}]},
                          logs=[], execution_time_seconds=self.seconds)


def task(task_id, category, deps=()):
    return {"task_id": task_id, "title": task_id, "category": category, "description": f"Telemetry task {task_id}",
            "dependencies": list(deps), "required_specialty": category.lower()}


def run(agents, tasks, db_path=None, planning_seconds=0.0):
    evaluator = CapabilityEvaluator()
    for a in agents:
        evaluator.register_agent(a)
    orch = MasterOrchestrator(evaluator=evaluator, persist=db_path is not None, db_path=db_path,
                              write_artifacts=False, parallel=True,
                              retry_policy=RetryPolicy(max_retries=1, backoff_seconds=0.0), sleep=lambda s: None)

    def decompose(text, title):
        time.sleep(planning_seconds)
        return {"requirement_id": "req-t", "project_title": title, "raw_requirement": text,
                "total_tasks": len(tasks), "tasks": [dict(t) for t in tasks]}
    orch.analyzer.decompose = decompose
    return orch.process_requirement("telemetry", "Telemetry")


class TestRunTelemetry(unittest.TestCase):

    def test_report_splits_planning_execution_and_checks(self):
        report = run([Slow("be", "backend", 0.05)], [task("t-be", "BACKEND")], planning_seconds=0.1)
        tel = report["telemetry"]
        self.assertGreaterEqual(tel["planning_ms"], 90)
        self.assertGreaterEqual(tel["execution_ms"], 40)
        # each value is rounded to whole ms on its own, so the sum may be 1-2 ms above the rounded total
        self.assertGreaterEqual(tel["total_ms"] + 2, tel["planning_ms"] + tel["execution_ms"])
        self.assertEqual(set(tel["tasks"]), {"t-be"})
        t = tel["tasks"]["t-be"]
        start = datetime.fromisoformat(t["started_at"])
        end = datetime.fromisoformat(t["finished_at"])
        self.assertLessEqual(start, end)
        self.assertTrue(t["started_at"].endswith("+00:00") and "." in t["started_at"])  # UTC with ms
        self.assertEqual(t["attempts"], 1)

    def test_independent_tasks_overlap_and_parallelism_shows_it(self):
        agents = [Slow("db", "database", 0.3), Slow("be", "backend", 0.3), Slow("fe", "frontend", 0.3)]
        report = run(agents, [task("t-db", "DATABASE"), task("t-be", "BACKEND"), task("t-fe", "FRONTEND")])
        tel = report["telemetry"]
        self.assertGreater(tel["parallelism"], 1.5)  # ~0.9 s of agent time in ~0.3 s of wall clock
        self.assertGreaterEqual(tel["agent_busy_ms"], 850)

    def test_retry_counts_in_the_task_duration(self):
        flaky = Slow("be", "backend", 0.05, fail_first=1)
        report = run([flaky], [task("t-be", "BACKEND")])
        t = report["telemetry"]["tasks"]["t-be"]
        self.assertEqual(t["attempts"], 2)
        self.assertGreaterEqual(t["duration_ms"], 90)

    def test_saved_in_state_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "state.db")
            report = run([Slow("be", "backend", 0.02)], [task("t-be", "BACKEND")], db_path=db)
            saved = db_manager.get_run_telemetry(report["run_id"], db_path=db)
            self.assertEqual(saved["planning_ms"], report["telemetry"]["planning_ms"])
            self.assertEqual(saved["tasks"]["t-be"]["attempts"], 1)
            attempt = db_manager.get_attempts_for_run(report["run_id"], db_path=db)[0]
            self.assertTrue(attempt["started_at"] and attempt["finished_at"])
            self.assertGreaterEqual(attempt["duration_ms"], 15)

    def test_old_database_gets_the_new_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "state.db")
            db_manager.init_db(db, verbose=False)
            conn = db_manager.get_connection(db)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(attempts)")}
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            conn.close()
            self.assertTrue({"started_at", "finished_at", "duration_ms"} <= cols)
            self.assertIn("run_telemetry", tables)

    def test_builder_and_dashboard_rows(self):
        tel = build_run_telemetry("run-x", 1000, 2000, 300, 400, 3800, {
            "t1": [{"started_at": "2026-11-29T10:00:00.000+00:00", "finished_at": "2026-11-29T10:00:01.000+00:00",
                    "duration_ms": 1000, "agent_name": "A"},
                   {"started_at": "2026-11-29T10:00:01.100+00:00", "finished_at": "2026-11-29T10:00:02.000+00:00",
                    "duration_ms": 900, "agent_name": "B"}],
            "t2": []})
        self.assertEqual(tel["tasks"]["t1"], {"started_at": "2026-11-29T10:00:00.000+00:00",
                                              "finished_at": "2026-11-29T10:00:02.000+00:00",
                                              "duration_ms": 1900, "attempts": 2, "agent": "B"})
        self.assertNotIn("t2", tel["tasks"])
        self.assertEqual(tel["parallelism"], 0.95)
        rows = time_split_rows(tel)
        self.assertEqual([r["Süre (sn)"] for r in rows], [1.0, 2.0, 0.3, 0.4])
        self.assertEqual(time_split_rows(None), [])


if __name__ == "__main__":
    unittest.main()

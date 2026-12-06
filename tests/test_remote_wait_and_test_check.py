"""
S5 (Eren Görkem Çolak, 6 Dec): findings of the 5-6 Dec live runs.
- Every remote task was cut at 180 s: the envelope's timeout_seconds (the Master's 180 s default) won over the
  longer Integration wait. Kübra's page (3 model calls) and Berat's tests ran out of time while the worker
  was still working. Integration, Testing and Frontend now wait 300 s (WORKER_HTTP_TIMEOUT_<ROLE>).
- After that timeout the retry got 409 DUPLICATE_TASK (the first request was still running) and counted as a
  failure. The proxy now waits and asks again; the worker answers with its cached result.
- The test file of the course registration run called TestClient("http://localhost:8000") without importing
  the backend; the Master now rejects such a TESTING result (CONTRACT_VIOLATION, next agent).
No network, no Ollama.
"""

import io
import os
import sys
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.remote_agent import RemoteAgentProxy, role_timeout
from src.master.orchestrator import check_testing_output

TASK = {"run_id": "run-1", "task_id": "task-qa-1", "title": "Testler", "category": "TESTING",
        "description": "Write tests", "required_specialty": "testing", "timeout_seconds": 180}
ENV_CLEAR = {k: "" for k in ("WORKER_HTTP_TIMEOUT", "WORKER_HTTP_TIMEOUT_INTEGRATION", "WORKER_HTTP_TIMEOUT_TESTING",
                             "WORKER_HTTP_TIMEOUT_FRONTEND", "WORKER_DUPLICATE_POLL_SECONDS")}


def done(payload):
    return {"contract_version": "1.0", "run_id": payload["run_id"], "task_id": payload["task_id"],
            "agent_id": "agent-testing", "status": "COMPLETED",
            "output_artifacts": {"files": [{"filename": "test_app.py", "content": "def test_x():\n    pass\n"}],
                                 "generation_mode": "ollama"},
            "logs": [], "execution_time_seconds": 1.0}


def conflict(url):
    return urllib.error.HTTPError(url, 409, "Conflict", {}, io.BytesIO(
        b'{"detail": {"error_code": "DUPLICATE_TASK", "message": "still running"}}'))


def proxy(agent_id, transport, **kw):
    env = dict(ENV_CLEAR, **kw.pop("env", {}))
    env = {k: v for k, v in env.items()}
    with patch.dict(os.environ, env):
        for k, v in env.items():
            if v == "":
                os.environ.pop(k, None)
        p = RemoteAgentProxy(endpoint_url="http://100.64.0.4:8004", agent_id=agent_id, name=agent_id,
                             transport=transport, **kw)
    p.use_a2a = False
    return p


class TestRoleTimeout(unittest.TestCase):

    def test_long_roles_get_300_seconds(self):
        with patch.dict(os.environ, {}, clear=False):
            for k in ENV_CLEAR:
                os.environ.pop(k, None)
            self.assertEqual(role_timeout("agent-testing"), 300.0)
            self.assertEqual(role_timeout("agent-frontend"), 300.0)
            self.assertEqual(role_timeout("agent-integration"), 300.0)
            self.assertIsNone(role_timeout("agent-backend"))
            os.environ["WORKER_HTTP_TIMEOUT_TESTING"] = "420"
            self.assertEqual(role_timeout("agent-testing"), 420.0)

    def test_role_wait_wins_over_the_envelopes_180_seconds(self):
        seen = {}

        def transport(method, url, payload, headers, timeout):
            if method == "GET":
                raise urllib.error.URLError("no card")
            seen["timeout"] = timeout
            return done(payload)

        res = proxy("agent-testing", transport).execute_task(dict(TASK))
        self.assertEqual(res.status, "SUCCESS")
        self.assertEqual(seen["timeout"], 300.0)

    def test_other_roles_keep_the_envelope_timeout(self):
        seen = {}

        def transport(method, url, payload, headers, timeout):
            if method == "GET":
                raise urllib.error.URLError("no card")
            seen["timeout"] = timeout
            return done(payload)

        proxy("agent-backend", transport).execute_task(dict(TASK, category="BACKEND", timeout_seconds=120))
        self.assertEqual(seen["timeout"], 120.0)

    def test_timeout_message_names_the_real_wait(self):
        import socket

        def transport(method, url, payload, headers, timeout):
            if method == "GET":
                raise urllib.error.URLError("no card")
            raise socket.timeout("timed out")

        res = proxy("agent-backend", transport).execute_task(dict(TASK, category="BACKEND", timeout_seconds=120))
        self.assertEqual(res.status, "FAILED")
        self.assertIn("120.0s", res.error_message)


class TestDuplicateWait(unittest.TestCase):

    def test_409_waits_for_the_cached_result(self):
        calls = []

        def transport(method, url, payload, headers, timeout):
            if method == "GET":
                raise urllib.error.URLError("no card")
            calls.append(url)
            if len(calls) < 3:
                raise conflict(url)
            return done(payload)

        p = proxy("agent-testing", transport)
        sleeps = []
        p._sleep = sleeps.append
        res = p.execute_task(dict(TASK))
        self.assertEqual(res.status, "SUCCESS")
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [10.0, 10.0])
        self.assertTrue(any("still running" in line for line in res.logs), res.logs)

    def test_409_fails_after_the_budget(self):
        def transport(method, url, payload, headers, timeout):
            if method == "GET":
                raise urllib.error.URLError("no card")
            raise conflict(url)

        p = proxy("agent-backend", transport)
        sleeps = []
        p._sleep = sleeps.append
        res = p.execute_task(dict(TASK, category="BACKEND", timeout_seconds=30))
        self.assertEqual(res.status, "FAILED")
        self.assertIn("DUPLICATE_TASK", str(res.error_message) + str(res.output_artifacts))
        self.assertEqual(sum(sleeps), 30.0)


AGENT = SimpleNamespace(name="Backend Agent")
CONTEXT = {"code_under_test": {"backend_task_be_1.py": "from fastapi import FastAPI\napp = FastAPI()\n"}}
URL_TEST = ("from fastapi.testclient import TestClient\nclient = TestClient('http://localhost:8000')\n\n"
            "def test_list():\n    assert client.get('/courses').status_code == 200\n")
GOOD_TEST = ("from fastapi.testclient import TestClient\nfrom backend_task_be_1 import app\nclient = TestClient(app)\n\n"
             "def test_list():\n    assert client.get('/courses').status_code == 200\n")


class TestTestingCheck(unittest.TestCase):

    def files(self, content):
        return [{"filename": "test_task_qa_1.py", "content": content}]

    def test_url_testclient_without_backend_import_is_rejected(self):
        err = check_testing_output("TESTING", AGENT, self.files(URL_TEST), CONTEXT)
        self.assertIn("CONTRACT_VIOLATION", err)

    def test_backend_import_and_app_client_pass(self):
        self.assertIsNone(check_testing_output("TESTING", AGENT, self.files(GOOD_TEST), CONTEXT))

    def test_without_backend_in_context_only_the_file_is_needed(self):
        self.assertIsNone(check_testing_output("TESTING", AGENT, self.files(GOOD_TEST.replace(
            "from backend_task_be_1 import app\n", "app = None\n")), {}))

    def test_one_good_file_is_enough_and_broken_python_is_left_to_pytest(self):
        files = self.files(URL_TEST) + [{"filename": "test_more.py", "content": GOOD_TEST}]
        self.assertIsNone(check_testing_output("TESTING", AGENT, files, CONTEXT))
        self.assertIsNone(check_testing_output("TESTING", AGENT, self.files("def test_(:\n"), CONTEXT))

    def test_no_test_file_still_rejected(self):
        err = check_testing_output("TESTING", AGENT, [{"filename": "ui.html", "content": "<html>"}], CONTEXT)
        self.assertIn("test dosyası", err)


if __name__ == "__main__":
    unittest.main()

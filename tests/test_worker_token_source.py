"""
Sprint 5: where a worker takes its token from. The value given on the command line
($env:WORKER_AUTH_TOKEN) wins over the local .env, which is only a default (26 Nov: an old token
in a .env produced 401s). No network, no real .env is read or written.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.api import worker_server


class TestWorkerTokenSource(unittest.TestCase):

    def test_command_line_token_wins_over_env_file(self):
        with patch.object(worker_server, "_read_local_env", return_value={"WORKER_AUTH_TOKEN": "old-from-file"}), \
                patch.dict(os.environ, {"WORKER_AUTH_TOKEN": "from-command"}):
            self.assertEqual(worker_server.get_auth_token(), "from-command")

    def test_env_file_is_used_when_nothing_is_given(self):
        env = {k: v for k, v in os.environ.items() if k not in ("WORKER_AUTH_TOKEN", "BACKEND_AUTH_TOKEN")}
        with patch.object(worker_server, "_read_local_env", return_value={"WORKER_AUTH_TOKEN": " from-file "}), \
                patch.dict(os.environ, env, clear=True):
            self.assertEqual(worker_server.get_auth_token(), "from-file")

    def test_explicit_override_wins_over_everything(self):
        with patch.object(worker_server, "_read_local_env", return_value={"WORKER_AUTH_TOKEN": "file"}), \
                patch.dict(os.environ, {"WORKER_AUTH_TOKEN": "env"}):
            self.assertEqual(worker_server.get_auth_token("explicit"), "explicit")


if __name__ == "__main__":
    unittest.main()

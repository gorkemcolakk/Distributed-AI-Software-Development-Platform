"""
S5 (Eren Görkem Çolak, 8 Dec): the UI locks its inputs while a run is in progress.
In Streamlit any widget change reruns the script and stops the running orchestration: on Dec 7 typing in the
requirement box during a run left it ABORTED. The run button now sets run_busy first, every input is drawn with
disabled=RUN_BUSY, and the flag is cleared when the run ends or stops with a warning. No network, no Ollama.
"""

import ast
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

APP = os.path.join(os.path.dirname(__file__), "..", "master_agent_projesi", "app.py")
INPUTS = ("text_area", "pills", "file_uploader", "toggle", "button", "text_input", "checkbox", "selectbox",
          "radio", "slider", "number_input", "multiselect", "data_editor")


class TestEveryInputIsLocked(unittest.TestCase):

    def test_every_input_widget_is_disabled_while_running(self):
        tree = ast.parse(open(APP, encoding="utf-8").read())
        found = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in INPUTS
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "st"):
                kwargs = {k.arg: k.value for k in node.keywords}
                found.append(node.func.attr)
                disabled = kwargs.get("disabled")
                self.assertTrue(isinstance(disabled, ast.Name) and disabled.id == "RUN_BUSY",
                                f"st.{node.func.attr} (line {node.lineno}) is not disabled while a run is in progress")
        for name in ("text_area", "pills", "file_uploader", "toggle", "button"):
            self.assertIn(name, found)


class TestRunFlag(unittest.TestCase):

    def _app(self):
        from streamlit.testing.v1 import AppTest
        return AppTest.from_file(APP, default_timeout=60)

    def _env(self):
        return {k: "" for k in ("BACKEND_AGENT_URL", "DATABASE_AGENT_URL", "FRONTEND_AGENT_URL", "TESTING_AGENT_URL",
                                "INTEGRATION_AGENT_URL")}

    def test_inputs_are_open_before_a_run(self):
        with patch.dict(os.environ, self._env()), patch("urllib.request.urlopen", side_effect=OSError("offline")):
            at = self._app().run()
            self.assertFalse(at.exception)
            self.assertFalse(at.text_area(key="req_text").disabled)
            self.assertFalse(at.toggle(key="theme_switch").disabled)
            self.assertFalse(at.button[0].disabled)

    def test_empty_requirement_warns_and_unlocks(self):
        with patch.dict(os.environ, self._env()), patch("urllib.request.urlopen", side_effect=OSError("offline")):
            at = self._app().run()
            at.button[0].click().run()
            self.assertFalse(at.exception)
            self.assertFalse(at.session_state["run_busy"])
            self.assertTrue(at.warning, "the empty requirement must show a warning")
            self.assertFalse(at.text_area(key="req_text").disabled)
            self.assertFalse(at.button[0].disabled)


if __name__ == "__main__":
    unittest.main()

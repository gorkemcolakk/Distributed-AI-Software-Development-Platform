"""S5 (1 Aralık): BACKEND görevinde uzak worker FastAPI uygulaması üretmediyse sonuç reddedilir."""
import unittest
from types import SimpleNamespace

from src.master.orchestrator import check_remote_backend_output

REMOTE = SimpleNamespace(name="Testing Agent", endpoint_url="http://100.64.0.4:8004")
LOCAL = SimpleNamespace(name="Backend Agent", endpoint_url=None)

APP = 'from fastapi import FastAPI\napp = FastAPI(title="Kutuphane")\n'
TEST = "from main import app\ndef test_health():\n    assert app\n"


class CheckRemoteBackendOutputTests(unittest.TestCase):
    def test_only_test_file_is_rejected(self):
        # kitap kulübü vakası: görev test ajanına devredildi, yalnızca test dosyası yazdı
        files = [{"filename": "test_app.py", "content": APP + TEST}]
        err = check_remote_backend_output("BACKEND", REMOTE, files)
        self.assertIsNotNone(err)
        self.assertIn("CONTRACT_VIOLATION", err)
        self.assertIn("Testing Agent", err)

    def test_fastapi_app_file_is_accepted(self):
        files = [{"filename": "main.py", "content": APP}, {"filename": "test_main.py", "content": TEST}]
        self.assertIsNone(check_remote_backend_output("BACKEND", REMOTE, files))

    def test_py_without_fastapi_is_rejected(self):
        files = [{"filename": "utils.py", "content": "def f():\n    return 1\n"}]
        self.assertIsNotNone(check_remote_backend_output("BACKEND", REMOTE, files))

    def test_path_key_and_windows_separators(self):
        ok = [{"path": "src\\api\\app.py", "content": APP}]
        bad = [{"path": "src\\api\\test_app.py", "content": APP}]
        self.assertIsNone(check_remote_backend_output("BACKEND", REMOTE, ok))
        self.assertIsNotNone(check_remote_backend_output("BACKEND", REMOTE, bad))

    def test_test_prefix_is_checked_on_file_name_not_folder(self):
        files = [{"filename": "tests_data/main.py", "content": APP}]
        self.assertIsNone(check_remote_backend_output("BACKEND", REMOTE, files))

    def test_local_agent_is_not_checked(self):
        files = [{"filename": "test_app.py", "content": APP}]
        self.assertIsNone(check_remote_backend_output("BACKEND", LOCAL, files))

    def test_other_categories_are_not_checked(self):
        files = [{"filename": "test_app.py", "content": TEST}]
        for category in ("DATABASE", "FRONTEND", "TESTING"):
            self.assertIsNone(check_remote_backend_output(category, REMOTE, files))

    def test_empty_files_left_to_existing_no_file_guard(self):
        self.assertIsNone(check_remote_backend_output("BACKEND", REMOTE, []))

    def test_non_dict_entries_and_missing_content_do_not_crash(self):
        files = ["main.py", None, {"filename": "main.py"}]
        self.assertIsNotNone(check_remote_backend_output("BACKEND", REMOTE, files))


if __name__ == "__main__":
    unittest.main()
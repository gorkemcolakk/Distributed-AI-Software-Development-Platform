"""
S5 (Eren Görkem Çolak, 4 Dec): whatever the user types (a record app, a game, a calculator) the run must
deliver an app that works in the browser. Covers:
- the kind decision (data app or tool) and the deterministic contract completion after the planner
  (personal tables, done flag -> "Tamamla" action, tool result tables, fallback plans);
- the Master's tool pages (XOX, calculator, snake, quiz...) and their JavaScript;
- the page decision in the orchestrator (tool template, agent page kept or replaced, run note);
- the Master's safety net after the repair rounds;
- the headless browser page check (unit parts always; real browser runs only where Edge / Chrome exists
  and not in CI).
No network, no Ollama.
"""

import copy
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.base_agent import AgentCapabilityProfile, AgentStatus, BaseAgent, TaskResult
from src.agents.frontend_agent import FrontendAgent
from src.master import browser_check, page_scaffold, scaffold, smoke_test, tool_pages
from src.master.app_model import build_app_model, singular
from src.master.capability_eval import CapabilityEvaluator
from src.master.contract_completion import complete_contract, decide_kind, fallback_contract, fold
from src.master.orchestrator import MasterOrchestrator, check_testing_output, run_note


def routes(contract):
    return [f"{ep['method']} {ep['path']}" for ep in contract["endpoints"]]


def tables(contract):
    return {e["table"]: e for e in contract["entities"]}


def field_names(entity):
    return [f["name"] for f in entity["fields"]]


class TestKindDecision(unittest.TestCase):

    def kind(self, text):
        return decide_kind(None, fold(text))

    def test_games_and_tools(self):
        for text in ("İki kişilik XOX oyunu", "Hesap makinesi uygulaması", "Yılan oyunu", "Bilgi yarışması",
                     "Yazı tura atma uygulaması", "Zar atma uygulaması", "Pomodoro zamanlayıcı",
                     "Birim dönüştürücü", "Sayı tahmin oyunu", "VKİ hesaplama"):
            self.assertEqual(self.kind(text), "tool", text)

    def test_record_apps(self):
        for text in ("Öğrenci kayıt sistemi", "Kütüphane sistemi, kitap ödünç alınsın", "Oyun kiralama sistemi",
                     "Müzik playlist uygulaması, şarkı eklenir", "Oynatma listesi uygulaması",
                     "Yapılacaklar listesi"):
            self.assertEqual(self.kind(text), "data", text)

    def test_playing_words_win_over_record_words(self):
        # "kayıt" next to a game that is played: still the game
        self.assertEqual(self.kind("XOX oynanabilen, skorların kaydedildiği uygulama"), "tool")


class TestContractCompletion(unittest.TestCase):

    def test_todo_is_private_with_a_complete_button(self):
        # 11 Dec: sign-in only when asked for: a personal list ("kişisel", "görevlerim") has accounts
        c = fallback_contract("Kişisel yapılacaklar listesi, görevler tamamlandı olarak işaretlensin",
                              "Yapılacaklar")
        self.assertEqual(c["kind"], "data")
        self.assertEqual(tables(c)["tasks"]["visibility"], "private")
        self.assertIn("POST /tasks/{id}/complete", routes(c))
        self.assertIn("POST /register", routes(c))
        self.assertIn("POST /login", routes(c))

    def test_plain_todo_has_no_sign_in(self):
        # 11 Dec ("ne isteniyorsa onu yapsın"): a to-do list nobody asked accounts for is one shared list
        c = fallback_contract("Yapılacaklar listesi uygulaması, görevler tamamlandı olarak işaretlensin",
                              "Yapılacaklar")
        self.assertEqual(tables(c)["tasks"]["visibility"], "shared")
        self.assertIn("POST /tasks/{id}/complete", routes(c))
        self.assertNotIn("POST /register", routes(c))
        self.assertNotIn("POST /login", routes(c))
        code = scaffold.complete_backend(c)
        self.assertNotIn("def register(", code)
        self.assertNotIn("def current_user(", code)

    def test_planner_done_flag_becomes_an_action_and_input_is_not_changed(self):
        planner = {"kind": "data",
                   "entities": [{"name": "Task", "table": "tasks", "visibility": "shared",
                                 "fields": [{"name": "title", "type": "text"},
                                            {"name": "completed", "type": "integer"}]}],
                   "endpoints": [{"method": "POST", "path": "/tasks", "request": ["title"]},
                                 {"method": "GET", "path": "/tasks"},
                                 {"method": "PUT", "path": "/tasks/{id}", "request": ["completed"]}]}
        before = copy.deepcopy(planner)
        done = complete_contract(planner, "Görevlerimi ekleyip tamamlandı olarak işaretleyebileyim", "Yapılacaklar")
        self.assertEqual(planner, before)
        task = tables(done)["tasks"]
        self.assertEqual(task["visibility"], "private")  # nobody else's tasks on my list
        self.assertNotIn("completed", field_names(task))
        self.assertNotIn("PUT /tasks/{id}", routes(done))  # it only set the flag
        self.assertIn("POST /tasks/{id}/complete", routes(done))

    def test_team_words_keep_tasks_shared(self):
        self.assertEqual(tables(fallback_contract("Ekip görev takibi", "Ekip"))["tasks"]["visibility"], "shared")

    def test_tool_result_tables(self):
        xox = fallback_contract("İki kişilik XOX oyunu", "XOX")
        self.assertEqual(xox["kind"], "tool")
        self.assertEqual(field_names(tables(xox)["games"]), ["player1", "player2", "winner"])
        self.assertNotIn("POST /register", routes(xox))  # a game needs no account unless asked
        self.assertIn("scores", tables(fallback_contract("Yılan oyunu", "")))
        self.assertIn("results", tables(fallback_contract("Hesap makinesi", "")))

    def test_tool_keeps_accounts_when_the_requirement_asks(self):
        c = fallback_contract("XOX oyunu, kullanıcılar giriş yapıp skorlarını kaydetsin", "")
        self.assertIn("POST /login", routes(c))

    def test_tool_logic_endpoints_are_dropped(self):
        # 4 Dec live planner: POST /calculate {expression}; the page computes, the backend only stores results
        calc = complete_contract({"kind": "tool", "entities": [],
                                  "endpoints": [{"method": "POST", "path": "/calculate", "request": ["expression"]}]},
                                 "Hesap makinesi", "")
        self.assertEqual(routes(calc), ["POST /results", "GET /results"])

    def test_singular_names(self):
        self.assertEqual(singular("movies"), "movie")
        self.assertEqual(singular("menu_items"), "menu_item")
        self.assertEqual(singular("categories"), "category")

    def test_every_fallback_contract_builds_a_backend_that_compiles(self):
        for req in ("Kütüphane, kitap ödünç alınsın", "Etkinliklere katılım", "Yapılacaklar", "Film arşivi",
                    "Randevu sistemi", "Harcama takibi", "İki kişilik XOX oyunu", "Hesap makinesi",
                    "Rastgele bir şey"):
            c = fallback_contract(req, "")
            code = scaffold.complete_backend(c)
            compile(code, "backend.py", "exec")
            self.assertTrue(build_app_model(c).tables, req)


class TestToolPages(unittest.TestCase):

    def test_choose_tool(self):
        cases = {"XOX oyunu": "xox", "Taş kağıt makas": "rps", "Adam asmaca": "hangman",
                 "Kart eşleştirme hafıza oyunu": "memory", "Yılan oyunu": "snake", "Bilgi yarışması": "quiz",
                 "Sayı tahmin oyunu": "guess", "Zar at": "dice", "Yazı tura": "dice", "VKİ hesaplama": "bmi",
                 "Şifre oluşturucu": "password", "Kronometre": "timer", "Birim dönüştürücü": "converter",
                 "Hesap makinesi": "calculator", "Satranç": None}
        for text, name in cases.items():
            self.assertEqual(tool_pages.choose_tool(text), name, text)

    def test_tool_js_and_titles(self):
        for name in tool_pages.TOOL_JS:
            js = tool_pages.tool_js(name)
            self.assertIn("function TOOL(root, save)", js, name)
            self.assertIn('const TOOL_MODE = "', js, name)
        self.assertEqual(tool_pages.tool_js(None), "")
        self.assertEqual(tool_pages.tool_title("dice", "yazı tura at"), "Yazı Tura")
        self.assertIn('TOOL_MODE = "coin"', tool_pages.tool_js("dice", "yazı tura at"))
        self.assertEqual(tool_pages.tool_title("timer", "pomodoro"), "Pomodoro")

    def test_tool_page_carries_the_tool_and_no_placeholder(self):
        c = fallback_contract("İki kişilik XOX oyunu", "XOX")
        page = page_scaffold.page_skeleton(c, "XOX", "İki kişilik XOX oyunu")
        self.assertIn("function TOOL(root, save)", page)
        self.assertIn('"tool": {"name": "xox"', page)
        self.assertNotIn("__TOOL_JS__", page)
        data_page = page_scaffold.page_skeleton(fallback_contract("Kütüphane", "Kütüphane"), "Kütüphane")
        self.assertNotIn("function TOOL(root, save)", data_page)
        self.assertNotIn("__TOOL_JS__", data_page)
        self.assertIn('"tool": null', data_page)

    @unittest.skipUnless(shutil.which("node"), "node yok")
    def test_every_page_script_parses(self):
        pages = {name: page_scaffold.page_skeleton(fallback_contract(req, ""), name, req)
                 for name, req in (("xox", "XOX oyunu"), ("calc", "Hesap makinesi"), ("snake", "Yılan oyunu"),
                                   ("quiz", "Bilgi yarışması"), ("memory", "Hafıza oyunu"),
                                   ("hangman", "Adam asmaca"), ("timer", "Pomodoro"), ("coin", "Yazı tura"),
                                   ("converter", "Birim dönüştürücü"), ("bmi", "VKİ"), ("password", "Şifre oluşturucu"),
                                   ("rps", "Taş kağıt makas"), ("guess", "Sayı tahmin"),
                                   ("library", "Kütüphane, kitap ödünç"), ("todo", "Yapılacaklar"))}
        with tempfile.TemporaryDirectory() as tmp:
            for name, page in pages.items():
                scripts = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
                self.assertTrue(scripts, name)
                path = Path(tmp, f"{name}.js")
                path.write_text("\n".join(scripts), encoding="utf-8")
                proc = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"{name}: {proc.stderr[-500:]}")

    def test_tool_page_problems(self):
        self.assertEqual(page_scaffold.tool_page_problems(None), ["sayfa yok"])
        self.assertTrue(page_scaffold.tool_page_problems("<html><body><button>a</button></body></html>"))
        self.assertTrue(page_scaffold.tool_page_problems("<html><body><script>let a = 1;</script></body></html>"))
        self.assertEqual(page_scaffold.tool_page_problems(AGENT_XOX), [])

    def test_ui_brief_and_frontend_prompt_know_the_tool(self):
        xox = fallback_contract("XOX oyunu", "XOX")
        self.assertIn("The app is a TOOL", page_scaffold.ui_brief(xox))
        self.assertIn("save each finished result automatically", page_scaffold.ui_brief(xox))
        library = fallback_contract("Kütüphane", "Kütüphane")
        self.assertNotIn("The app is a TOOL", page_scaffold.ui_brief(library))
        agent = FrontendAgent()
        tool_task = {"task_id": "fe", "title": "Sayfa", "description": "XOX",
                     "context_artifacts": {"shared_contract": xox, "requirement": "XOX oyunu"}}
        data_task = {"task_id": "fe", "title": "Sayfa", "description": "Kütüphane",
                     "context_artifacts": {"shared_contract": library, "requirement": "Kütüphane"}}
        self.assertTrue(agent.is_tool(tool_task))
        self.assertIn("THIS APP IS A TOOL", agent.build_prompt(tool_task))
        self.assertNotIn("THIS APP IS A TOOL", agent.build_prompt(data_task))


class TestPlumbingGuard(unittest.TestCase):

    def test_backend_written_from_scratch_is_not_rewritten(self):
        c = fallback_contract("Yapılacaklar", "")
        scratch = "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/x')\ndef x():\n    return 1\n"
        self.assertIsNone(scaffold.restore_plumbing(scratch, scaffold.backend_skeleton(c)))

    def test_shortened_plumbing_is_written_back(self):
        skeleton = scaffold.backend_skeleton(fallback_contract("Yapılacaklar", ""))
        compact = scaffold.compact_plumbing(skeleton)
        self.assertNotIn("def _init_db", compact)
        restored = scaffold.restore_plumbing(compact, skeleton)
        self.assertIn("def _init_db", restored)
        compile(restored, "backend.py", "exec")


AGENT_XOX = """<!DOCTYPE html><html><head><title>XOX</title></head><body><h1>XOX</h1><div class="board"></div>
<script>const b = document.querySelector('.board');
for (let i = 0; i < 9; i++) { const c = document.createElement('button'); c.onclick = () => { c.textContent = 'X'; }; b.append(c); }
</script></body></html>"""
NO_SCRIPT_PAGE = "<!DOCTYPE html><html><body><h1>Satranç</h1><p>Yakında</p></body></html>"


class FakeAgent(BaseAgent):
    def __init__(self, name, specialty, files):
        super().__init__(agent_id=name.lower(), name=name, model_name="fake:1b",
                         capability_profile=AgentCapabilityProfile(90, 90, 90, [specialty]))
        self.files = files

    def execute_task(self, task):
        self.status = AgentStatus.IDLE
        return TaskResult(task_id=task["task_id"], agent_id=self.agent_id, status="SUCCESS",
                          output_artifacts={"files": [{"filename": n, "content": c} for n, c in self.files.items()],
                                            "generation_mode": "ollama"},
                          logs=[], execution_time_seconds=0.0)


def run_engine(test, contract, requirement, title, backend, page, env=None,
               backend_name="backend_task_be_1.py", page_name="ui_task_fe_1.html"):
    evaluator = CapabilityEvaluator()
    evaluator.register_agent(FakeAgent("Be", "backend", {backend_name: backend}))
    evaluator.register_agent(FakeAgent("Fe", "frontend", {page_name: page}))
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    orch = MasterOrchestrator(evaluator=evaluator, persist=False, write_artifacts=True, workspace_root=tmp.name)
    orch.analyzer.decompose = lambda text, ttl: {
        "requirement_id": "r", "project_title": ttl, "raw_requirement": text, "total_tasks": 2,
        "shared_contract": contract,
        "tasks": [{"task_id": "task-be-1", "title": "Backend", "category": "BACKEND", "description": "Backend API for the app",
                   "dependencies": [], "required_specialty": "backend"},
                  {"task_id": "task-fe-1", "title": "Sayfa", "category": "FRONTEND", "description": "Web page for the app",
                   "dependencies": [], "required_specialty": "frontend"}]}
    with patch.dict(os.environ, dict({"MASTER_SMOKE_TEST": "false"}, **(env or {}))):
        report = orch.process_requirement(requirement, title)
    return report, Path(report["workspace_path"])


class TestToolPageDecision(unittest.TestCase):

    def setUp(self):
        self.xox = fallback_contract("İki kişilik XOX oyunu", "XOX")

    def test_known_tool_gets_the_masters_tested_page(self):
        report, ws = run_engine(self, self.xox, "İki kişilik XOX oyunu", "XOX",
                                scaffold.complete_backend(self.xox), AGENT_XOX)
        page = report["page_check"]
        self.assertEqual((page["source"], page["tool"], page["kind"]), ("master", "xox", "tool"))
        self.assertIn("XOX", page["reason"])
        self.assertIn("function TOOL(root, save)", (ws / "index.html").read_text(encoding="utf-8"))
        self.assertTrue((ws / "ui_task_fe_1.html").exists())  # the agent's game stays in the folder
        note = (ws / "NASIL_CALISTIRILIR.md").read_text(encoding="utf-8")
        self.assertIn("Oyun / araç sayfada açılır", note)
        self.assertNotIn("Kayıt olun", note)

    def test_template_can_be_switched_off(self):
        report, ws = run_engine(self, self.xox, "İki kişilik XOX oyunu", "XOX",
                                scaffold.complete_backend(self.xox), AGENT_XOX, {"MASTER_TOOL_TEMPLATE": "false"})
        page = report["page_check"]
        self.assertEqual(page["source"], "agent")
        self.assertEqual(page["problems"], [])
        self.assertTrue(page["notes"])  # it does not save results: a note, not a reason to replace the game
        self.assertFalse((ws / "index.html").exists())

    def test_unknown_game_keeps_a_playable_agent_page(self):
        chess = fallback_contract("Satranç oyunu", "Satranç")
        self.assertEqual(chess["kind"], "tool")
        report, _ = run_engine(self, chess, "Satranç oyunu", "Satranç", scaffold.complete_backend(chess),
                               AGENT_XOX)
        self.assertEqual(report["page_check"]["source"], "agent")
        self.assertIsNone(report["page_check"]["tool"])

    def test_unknown_game_without_a_script_gets_the_master_page(self):
        chess = fallback_contract("Satranç oyunu", "Satranç")
        report, ws = run_engine(self, chess, "Satranç oyunu", "Satranç", scaffold.complete_backend(chess),
                                NO_SCRIPT_PAGE)
        self.assertEqual(report["page_check"]["source"], "master")
        self.assertIn("sayfada JavaScript yok (oyun / araç çalışmaz)", report["page_check"]["problems"])
        self.assertTrue((ws / "index.html").exists())

    def test_master_page_goes_next_to_a_backend_in_a_folder(self):
        chess = fallback_contract("Satranç oyunu", "Satranç")
        report, ws = run_engine(self, chess, "Satranç oyunu", "Satranç", scaffold.complete_backend(chess),
                                NO_SCRIPT_PAGE, backend_name="server/app_main.py")
        self.assertEqual(report["page_check"]["served"], "server/index.html")  # GET / looks in server/
        self.assertTrue((ws / "server" / "index.html").exists())

    def test_agent_page_in_another_folder_is_served_at_root(self):
        report, ws = run_engine(self, self.xox, "İki kişilik XOX oyunu", "XOX", scaffold.complete_backend(self.xox),
                                AGENT_XOX, {"MASTER_TOOL_TEMPLATE": "false"}, page_name="web/xox.html")
        page = report["page_check"]
        self.assertEqual((page["source"], page["served"], page["agent_page"]), ("agent", "index.html", "web/xox.html"))
        self.assertEqual((ws / "index.html").read_text(encoding="utf-8"), AGENT_XOX)

    def test_run_note_variants(self):
        self.assertIn("Kayıt olun, giriş yapın ve uygulamayı kullanın.", run_note("Kütüphane", "b.py", []))
        self.assertIn("Kayıt olun, giriş yapın; oyun / araç", run_note("XOX", "b.py", [], auth=True, tool=True))
        self.assertIn("Uygulamayı kullanın.", run_note("Not", "b.py", [], auth=False))


class TestSafetyNet(unittest.TestCase):

    def test_unfilled_skeleton_is_completed_by_the_master(self):
        # the model returned the skeleton without filling the 501 stubs: the run still delivers a working app
        library = fallback_contract("Kütüphane, kitap ödünç alınsın ve iade edilsin", "Kütüphane")
        report, ws = run_engine(self, library, "Kütüphane, kitap ödünç alınsın ve iade edilsin", "Kütüphane",
                                scaffold.backend_skeleton(library), "<html></html>",
                                {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "false",
                                 "MASTER_SAFETY_NET": "true", "MASTER_PAGE_BROWSER_CHECK": "false"})
        self.assertEqual(report["smoke_test"]["status"], "PASSED", report["smoke_test"].get("reason"))
        self.assertIn(report["delivery"]["source"], ("hybrid", "master"))
        self.assertTrue((ws / "ajan_ciktilari" / "backend_task_be_1.py.txt").exists())
        self.assertEqual(report["page_check"]["source"], "master")  # "<html></html>" is no page

    def test_page_is_replaced_once_the_final_backend_serves_it(self):
        # the agents' backend had no GET / (so the broken page could not be swapped yet); the Master's does
        library = fallback_contract("Kütüphane", "Kütüphane")
        bare = ("from fastapi import FastAPI\napp = FastAPI()\n\n\n@app.get('/health')\ndef health():\n"
                "    return {'status': 'ok'}\n")
        report, ws = run_engine(self, library, "Kütüphane", "Kütüphane", bare, "<html><body>yakında</body></html>",
                                {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "false",
                                 "MASTER_SAFETY_NET": "true", "MASTER_PAGE_BROWSER_CHECK": "false"})
        self.assertEqual(report["delivery"]["source"], "master")
        self.assertEqual(report["page_check"]["source"], "master")
        self.assertIn("token", (ws / "index.html").read_text(encoding="utf-8"))

    def test_master_plumbing_survives_a_foreign_users_table(self):
        # 4 Dec e2e: the Database agent's template made users(email NOT NULL, no username): /register was 500
        todo = fallback_contract("Kişisel yapılacaklar", "Yapılacaklar")  # with sign-in
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "schema.sql").write_text(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL,"
                " created_at TIMESTAMP NOT NULL);", encoding="utf-8")
            Path(tmp, "backend.py").write_text(scaffold.complete_backend(todo), encoding="utf-8")
            result = smoke_test.run_smoke_test(tmp, todo)
        self.assertEqual(result["status"], "PASSED", [c for c in result["checks"] if not c["ok"]])
        self.assertTrue(result["flow"]["registered"])

    def test_safety_net_off_keeps_the_models_file(self):
        library = fallback_contract("Kütüphane", "Kütüphane")
        report, _ = run_engine(self, library, "Kütüphane", "Kütüphane", scaffold.backend_skeleton(library),
                               "<html></html>",
                               {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "false",
                                "MASTER_SAFETY_NET": "false", "MASTER_PAGE_BROWSER_CHECK": "false"})
        self.assertEqual(report["smoke_test"]["status"], "FAILED")
        self.assertEqual(report["delivery"]["source"], "agent")


class TestTestingOutputGuard(unittest.TestCase):
    """4 Dec: a TESTING task answered by another agent (a page instead of tests) is not COMPLETED."""

    REMOTE = SimpleNamespace(name="Frontend Agent", endpoint_url="http://100.0.0.3:8003")
    LOCAL = SimpleNamespace(name="Frontend Agent")

    def test_page_for_a_testing_task_is_rejected(self):
        files = [{"filename": "ui_task_qa_1.html", "content": "<html></html>"}]
        err = check_testing_output("TESTING", self.REMOTE, files)
        self.assertIn("CONTRACT_VIOLATION", err)
        self.assertIn("test_*.py", err)

    def test_template_tests_that_never_call_the_app_are_not_counted(self):
        # 11 Dec: an agent's template (asserts on literal dicts) passed 3/3 and the app looked tested
        import tempfile
        from pathlib import Path
        from src.master import generated_tests
        ws = Path(tempfile.mkdtemp())
        (ws / "test_task_qa_1.py").write_text(
            "def test_health():\n    assert {'status': 'HEALTHY'}['status'] == 'HEALTHY'\n", encoding="utf-8")
        result = generated_tests.run_generated_tests(ws)
        self.assertEqual(result["status"], "SKIPPED")
        self.assertIn("şablon", result["reason"])

    def test_test_files_pass_and_other_cases_are_untouched(self):
        for name in ("test_task_qa_1.py", "tests/test_api.py", "api_test.py", "src\\generated\\Test_Books.py"):
            self.assertIsNone(check_testing_output("TESTING", self.REMOTE, [{"filename": name, "content": "x"}]))
        for name in ("tests.py", "backend_task_qa_1.py", "testing.txt"):  # pytest would not collect these
            self.assertIsNotNone(check_testing_output("TESTING", self.REMOTE, [{"filename": name, "content": "x"}]))
        page = [{"filename": "ui.html", "content": "<html></html>"}]
        self.assertIsNone(check_testing_output("FRONTEND", self.REMOTE, page))
        self.assertIsNotNone(check_testing_output("TESTING", self.LOCAL, page))  # local agents too
        self.assertIsNone(check_testing_output("TESTING", self.REMOTE, []))  # the empty-output guard handles it


class TestBrowserCheckUnits(unittest.TestCase):

    def test_instrument(self):
        page = browser_check.instrument("<html><head><title>a</title></head><body><p>x</p></body></html>")
        self.assertLess(page.index("__master_probe_head"), page.index("<title>"))
        self.assertLess(page.index("__master_probe_tail"), page.index("</body>"))
        bare = browser_check.instrument("<p>x</p>")
        self.assertTrue(bare.startswith('<script id="__master_probe_head">'))
        self.assertIn("__master_probe_tail", bare)

    def test_parse_report_and_console(self):
        self.assertIsNone(browser_check.parse_report("<html></html>"))
        broken = '<pre id="__master_probe" hidden="">{"errors":[</pre>'
        self.assertIsNone(browser_check.parse_report(broken))  # cut JSON is not a report
        # --dump-dom escapes quotes inside the element
        ok = '<html><body><pre id="__master_probe" hidden="">{"errors":[],"load_buttons":3,"text":&quot;&quot;}</pre></body></html>'
        self.assertEqual(browser_check.parse_report(ok)["load_buttons"], 3)
        log = ('[1204/101010.123:INFO:CONSOLE(12)] "Uncaught ReferenceError: nope is not defined", '
               'source: http://127.0.0.1:5/__master_probe__ (12)\n'
               '[1204/101010.124:INFO:CONSOLE(13)] "hello", source: http://127.0.0.1:5/__master_probe__ (13)')
        self.assertEqual(browser_check.console_errors(log), ["Uncaught ReferenceError: nope is not defined"])

    def test_judge(self):
        good = {"errors": [], "notes": ["click: promise: 401"], "load_buttons": 4, "load_inputs": 2,
                "load_text": 200, "unhandled_submits": 0}
        self.assertEqual(browser_check.judge(good, [])["status"], "PASSED")
        self.assertEqual(browser_check.judge(good, [])["notes"], ["click: promise: 401"])
        bad = dict(good, errors=["load: x is not defined", "click: y is not defined"], unhandled_submits=2)
        verdict = browser_check.judge(bad, [])
        self.assertEqual(verdict["status"], "FAILED")
        self.assertTrue(any(p.startswith("sayfa açılırken") for p in verdict["problems"]))
        self.assertTrue(any(p.startswith("butona basınca") for p in verdict["problems"]))
        self.assertTrue(any("form" in p for p in verdict["problems"]))
        empty = dict(good, load_buttons=0, load_inputs=0, load_text=3)
        self.assertEqual(len(browser_check.judge(empty, [])["problems"]), 2)
        # a syntax error the in-page handler never saw
        self.assertEqual(browser_check.judge(good, ["Uncaught SyntaxError: Unexpected token"])["status"], "FAILED")

    def test_switches(self):
        with patch.dict(os.environ, {"MASTER_SMOKE_TEST": "false", "MASTER_PAGE_BROWSER_CHECK": "true"}):
            self.assertFalse(browser_check.is_enabled())
        with patch.dict(os.environ, {"MASTER_SMOKE_TEST": "true", "MASTER_PAGE_BROWSER_CHECK": "false"}):
            self.assertFalse(browser_check.is_enabled())
        with patch.dict(os.environ, {"MASTER_SMOKE_TEST": "true", "MASTER_PAGE_BROWSER_CHECK": "true"}):
            self.assertTrue(browser_check.is_enabled())
        with patch.dict(os.environ, {"MASTER_BROWSER_PATH": os.path.join(tempfile.gettempdir(), "yok.exe")}):
            self.assertIsNone(browser_check.find_browser())

    def test_no_browser_is_skipped_not_failed(self):
        with patch.object(browser_check, "find_browser", return_value=None):
            result = browser_check.run_page_check(tempfile.gettempdir(), "index.html")
        self.assertEqual(result["status"], "SKIPPED")


REAL_BROWSER = browser_check.find_browser() is not None and not os.environ.get("CI")


@unittest.skipUnless(REAL_BROWSER, "Edge / Chrome yok ya da CI")
class TestBrowserCheckInBrowser(unittest.TestCase):

    def app(self, contract, page, title="Uygulama"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "backend.py").write_text(scaffold.complete_backend(contract), encoding="utf-8")
        (root / "index.html").write_text(page, encoding="utf-8")
        return root

    def test_master_game_page_passes(self):
        xox = fallback_contract("İki kişilik XOX oyunu", "XOX")
        root = self.app(xox, page_scaffold.page_skeleton(xox, "XOX", "İki kişilik XOX oyunu"))
        result = browser_check.run_page_check(root, "index.html", root / "backend.py")
        self.assertEqual(result["status"], "PASSED", result.get("reason"))
        self.assertGreaterEqual(result["buttons"], 9)

    def test_master_data_page_signs_up_and_opens_the_app(self):
        todo = fallback_contract("Yapılacaklar listesi", "Yapılacaklar")
        root = self.app(todo, page_scaffold.page_skeleton(todo, "Yapılacaklar"))
        result = browser_check.run_page_check(root, "index.html", root / "backend.py")
        self.assertEqual(result["status"], "PASSED", result.get("reason"))
        self.assertGreater(result["buttons_after"], result["buttons"])  # signed up: the app's buttons appeared

    def test_broken_pages_fail(self):
        xox = fallback_contract("XOX", "XOX")
        click = self.app(xox, '<html><body><h1>Oyun sayfası</h1><button onclick="nope()">Başla</button></body></html>')
        result = browser_check.run_page_check(click, "index.html", click / "backend.py")
        self.assertEqual(result["status"], "FAILED")
        self.assertTrue(any(p.startswith("butona basınca") for p in result["problems"]))
        syntax = self.app(xox, "<html><body><h1>Oyun sayfası</h1><button>Başla</button>"
                               "<script>function (</script></body></html>")
        result = browser_check.run_page_check(syntax, "index.html", syntax / "backend.py")
        self.assertEqual(result["status"], "FAILED")
        self.assertTrue(any(p.startswith("sayfa açılırken") for p in result["problems"]))

    def test_agent_page_that_throws_is_replaced_after_the_smoke_test(self):
        todo = fallback_contract("Yapılacaklar listesi", "Yapılacaklar")
        # passes the static check (register / login bodies, Bearer, every call), throws on load
        calls = "\n".join(
            f"fetch('{ep['path']}', {{method: '{ep['method']}', headers: h(), body: JSON.stringify({{ username: u, password: p }})}});"
            for ep in todo["endpoints"])
        page = ("<!DOCTYPE html><html><head><title>Yapılacaklar</title></head><body><main><button>Ekle</button>"
                "<script>const h = () => ({'Content-Type': 'application/json', "
                "'Authorization': 'Bearer ' + localStorage.getItem('token')});\n" + calls + "</script></main></body></html>")
        self.assertEqual(page_scaffold.check_page(page, todo), [])
        report, ws = run_engine(self, todo, "Yapılacaklar listesi", "Yapılacaklar",
                                scaffold.complete_backend(todo), page,
                                {"MASTER_SMOKE_TEST": "true", "MASTER_SMOKE_REPAIR": "false",
                                 "MASTER_PAGE_BROWSER_CHECK": "true"})
        check = report["page_check"]
        self.assertEqual(check["agent_browser"]["status"], "FAILED")
        self.assertEqual(check["source"], "master")
        self.assertEqual(check["browser"]["status"], "PASSED", check["browser"].get("reason"))
        self.assertEqual(report["smoke_test"]["page"]["source"], "master")
        self.assertTrue((ws / "index.html").exists())
        self.assertTrue((ws / "ui_task_fe_1.html").exists())


if __name__ == "__main__":
    unittest.main()

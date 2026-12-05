"""
S5 (Eren Görkem Çolak, 6 Dec): the event planning run (run-f8bf2aa0) delivered a working app, but its Master page
had four visible flaws:
- the header was the requirement cut at 60 characters ("Etkinlik planlama: kullanıcılar kayıt olup giriş yapsın, etk");
- each event had two "Katıl" buttons, because DELETE /events/{id}/attend kept the verb "attend";
- each button had an "Etkinlik" box asking for the event's number, which is the row's own id;
- the attendance list showed "1 · aktif" instead of the event's name, and an event could be joined twice.
The page script runs in node with a small fake DOM; no browser, no network.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.master import page_scaffold
from src.master.app_model import short_title, undo_label
from src.master.orchestrator import run_note

# the contract of run-f8bf2aa0 (event planning, 5 Dec live test)
EVENTS = {
    "kind": "data",
    "entities": [
        {"name": "User", "table": "users", "fields": [{"name": "username", "type": "text"},
                                                     {"name": "password", "type": "text"}]},
        {"name": "Event", "table": "events", "visibility": "shared",
         "fields": [{"name": f, "type": "text"} for f in ("title", "description", "date", "location")]
         + [{"name": "user_id", "type": "integer"}]},
        {"name": "Attendance", "table": "attendances", "visibility": "private",
         "fields": [{"name": "user_id", "type": "integer"}, {"name": "event_id", "type": "integer"},
                    {"name": "durum", "type": "text"}]},
    ],
    "endpoints": [
        {"method": "POST", "path": "/events", "request": ["title", "description", "date", "location"],
         "response": "Event"},
        {"method": "GET", "path": "/events", "request": ["title"], "response": "list of Event"},
        {"method": "POST", "path": "/events/{id}/attend", "request": ["event_id"], "response": "Attendance"},
        {"method": "DELETE", "path": "/events/{id}/attend", "request": ["event_id"], "response": "Attendance"},
        {"method": "GET", "path": "/attendances", "response": "list of Attendance"},
        {"method": "POST", "path": "/attendances/{id}/cancel", "response": "Attendance"},
        {"method": "POST", "path": "/register", "request": ["username", "password"], "response": "User"},
        {"method": "POST", "path": "/login", "request": ["username", "password"], "response": "token"},
    ],
}

# just enough DOM for the page script: elements are plain objects with children
FAKE_DOM = r"""
function mk(tag) {
  return { tag, children: [], hidden: false, className: "", textContent: "", elements: {}, style: {},
           append(...k) { this.children.push(...k); }, replaceChildren(...k) { this.children = k; },
           reportValidity() { return true; }, reset() {} };
}
const NODES = {};
globalThis.document = { createElement: mk, getElementById: (id) => NODES[id] || (NODES[id] = mk("div")) };
globalThis.localStorage = { getItem: () => "", setItem() {}, removeItem() {} };
globalThis.fetch = async () => ({ status: 200, ok: true, json: async () => [] });
"""

PROBE = r"""
function texts(node, out = []) {
  if (node && typeof node === "object") {
    if (node.tag === "button") out.push(node.textContent);
    if (node.tag === "input") out.push("input:" + node.name);
    (node.children || []).forEach(c => texts(c, out));
  }
  return out;
}
function heading(node) { return node.children[0].children[0].textContent; }
const event = { id: 1, title: "Konser", location: "Ankara", user_id: 1 };
const eventActions = CONTRACT.endpoints.filter(ep => String(ep.path).startsWith("/events/{id}"));
const result = {};
result.unknown = texts(rowView(event, eventActions, "events"));            // attendances not loaded yet
ROWS.events = [event];
ROWS.attendances = [];
result.notJoined = texts(rowView(event, eventActions, "events"));
ROWS.attendances = [{ id: 7, user_id: 1, event_id: 1, durum: "aktif" }];
result.joined = texts(rowView(event, eventActions, "events"));
ROWS.attendances = [{ id: 7, user_id: 1, event_id: 1, durum: "iptal edildi" }];
result.cancelled = texts(rowView(event, eventActions, "events"));
result.attendanceHeading = heading(rowView({ id: 7, user_id: 1, event_id: 1, durum: "aktif" }, [], "attendances"));
console.log(JSON.stringify(result));
"""


class TestShortTitle(unittest.TestCase):

    def test_first_clause_is_the_title(self):
        self.assertEqual(short_title("Etkinlik planlama: kullanıcılar kayıt olup giriş yapsın, etkinlik oluştursun"),
                         "Etkinlik planlama")
        self.assertEqual(short_title("İki kişilik XOX oyunu, kazanan kaydedilsin"), "İki kişilik XOX oyunu")
        self.assertEqual(short_title("kütüphane sistemi"), "Kütüphane sistemi")
        self.assertEqual(short_title("v1.2 sürüm notları"), "V1.2 sürüm notları")  # a dot inside a word is no end

    def test_a_long_sentence_is_cut_between_words(self):
        title = short_title("Kullanıcıların kayıt olup giriş yaptığı ve kendi yapılacak işlerini ekleyip "
                            "tamamladığı bir uygulama yap lütfen")
        self.assertLessEqual(len(title), 60)
        self.assertTrue(title.endswith("yapılacak"), title)

    def test_empty(self):
        self.assertEqual(short_title(""), "")
        self.assertEqual(short_title(None), "")

    def test_page_and_run_note_use_it(self):
        long_title = "Etkinlik planlama: kullanıcılar kayıt olup giriş yapsın, etk"
        page = page_scaffold.page_skeleton(EVENTS, long_title)
        self.assertIn("<title>Etkinlik planlama</title>", page)
        self.assertIn("<h1>Etkinlik planlama</h1>", page)
        self.assertTrue(run_note(long_title, "backend_task_be_1.py", []).startswith("# Etkinlik planlama\n"))


class TestUndoLabel(unittest.TestCase):

    def test_taking_a_link_back_says_so(self):
        self.assertEqual(undo_label("attend"), "Katılımı iptal et")
        self.assertEqual(undo_label("join"), "Ayrıl")
        self.assertEqual(undo_label("borrow"), "İade et")
        self.assertEqual(undo_label("unfollow"), "Takibi bırak")  # already an undo verb
        self.assertEqual(undo_label("leave"), "Ayrıl")
        self.assertEqual(undo_label("xyz"), "Kaldır")
        self.assertEqual(undo_label(None), "Kaldır")

    def test_page_model_has_two_different_buttons(self):
        model = page_scaffold._page_model(EVENTS)
        self.assertEqual(model["eps"]["POST /events/{id}/attend"]["label"], "Katıl")
        self.assertEqual(model["eps"]["DELETE /events/{id}/attend"]["label"], "Katılımı iptal et")
        self.assertEqual(model["eps"]["POST /events/{id}/attend"]["fk"], "event_id")
        self.assertTrue(model["tables"]["attendances"]["membership"])
        self.assertFalse(model["tables"]["events"]["membership"])


@unittest.skipUnless(shutil.which("node"), "node yok")
class TestEventRowButtons(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        page = page_scaffold.page_skeleton(EVENTS, "Etkinlik planlama")
        script = page.split("<script>", 1)[1].split("</script>", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "page.js")
            path.write_text(FAKE_DOM + script + PROBE, encoding="utf-8")
            proc = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr[-1500:])
        cls.result = json.loads(proc.stdout.strip().splitlines()[-1])

    def test_no_box_for_the_rows_own_id(self):
        for case in ("unknown", "notJoined", "joined", "cancelled"):
            self.assertNotIn("input:event_id", self.result[case], case)

    def test_join_or_cancel_by_what_the_user_has_joined(self):
        self.assertEqual(self.result["notJoined"], ["Katıl"])
        self.assertEqual(self.result["joined"], ["Katılımı iptal et"])
        self.assertEqual(self.result["cancelled"], ["Katıl"])  # a cancelled attendance can be joined again

    def test_both_buttons_when_the_page_cannot_tell(self):
        self.assertEqual(sorted(self.result["unknown"]), ["Katıl", "Katılımı iptal et"])

    def test_attendance_shows_the_events_name(self):
        self.assertEqual(self.result["attendanceHeading"], "Konser")


if __name__ == "__main__":
    unittest.main()

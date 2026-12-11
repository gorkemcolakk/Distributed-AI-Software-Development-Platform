"""
S5 (11 Dec): specifications written in other ways than the recipe box document of test_follow_spec: Turkish
text with Turkish keys, markdown tables, a very long document, related tables with a state. The Master's own
backend (the safety net) must answer exactly like each document.
"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from src.master import scaffold, smoke_test, spec_reader
from src.master.contract_completion import complete_contract

TURKISH = """Basit Not Defteri - Yazılım Gereksinim Belgesi
1. Amaç
Kullanıcı kısa notlar ekler, listeler ve siler. Giriş ekranı yoktur.
2. API
2.1 Not ekleme
POST /api/notlar
İstek gövdesi: { "baslik": "Alışveriş", "icerik": "Süt al" }
Durum Yanıt
Başarılı 201 Created { "id": 1, "baslik": "Alışveriş", "icerik": "Süt al" }
Boş başlık 400 Bad Request { "hata": "Başlık boş olamaz." }
Uzun başlık 400 Bad Request { "hata": "Başlık en fazla 100 karakter olabilir." }
2.2 Notları listeleme
GET /api/notlar
200 OK { "adet": 1, "notlar": [ { "id": 1, "baslik": "Alışveriş", "icerik": "Süt al" } ] }
2.3 Not silme
DELETE /api/notlar/{id}
200 OK { "mesaj": "Not silindi." }
Bulunamadı 404 Not Found { "hata": "Not bulunamadı." }
3. Kapsam dışı
Kullanıcı hesapları, etiketler.
"""

MARKDOWN = """# Club Event Tracker
There is no login.
## 3. API
### 3.1 Create event
`POST /api/events`
Request body:
```json
{ "title": "Chess Night", "date": "2026-12-20", "location": "Room 4" }
```
| Case | Status | Body |
|---|---|---|
| Created | 201 Created | `{ "id": 1, "title": "Chess Night", "date": "2026-12-20", "location": "Room 4" }` |
| Missing title | 400 Bad Request | `{ "error": "Event title is required." }` |
### 3.2 List events
`GET /api/events?search=<text>` returns `200 OK` with `{ "count": 1, "events": [ { "id": 1, "title": "Chess Night", "date": "2026-12-20", "location": "Room 4" } ] }`.
### 3.3 Delete event
`DELETE /api/events/{id}` returns `204 No Content`; unknown id returns `404 Not Found` with `{ "error": "Event not found." }`.
"""
LONG = MARKDOWN + "\n".join(f"NFR-{i}: The system shall keep working under normal use (section {i})." for i in range(500))

ISSUES = """Issue Tracker Specification
A small tool to record projects and their issues. No authentication is required.
2. Endpoints
2.1 Create a project
POST /projects
Request body: { "name": "Website" }
Saved 201 Created { "id": 1, "name": "Website" }
Duplicate name 409 Conflict { "message": "Project already exists." }
2.2 List projects
GET /projects
200 OK [ { "id": 1, "name": "Website" } ]
2.3 Add an issue
POST /issues
Request body: { "project_id": 1, "title": "Broken link", "priority": "high" }
Saved 201 Created { "id": 1, "project_id": 1, "title": "Broken link", "priority": "high", "status": "open" }
Empty title 400 Bad Request { "message": "Issue title is required." }
2.4 List issues
GET /issues
200 OK [ { "id": 1, "project_id": 1, "title": "Broken link", "priority": "high", "status": "open" } ]
2.5 Close an issue
POST /issues/{id}/close
200 OK { "id": 1, "project_id": 1, "title": "Broken link", "priority": "low", "status": "closed" }
Unknown id 404 Not Found { "message": "Issue not found." }
"""


class SpecVariantsTest(unittest.TestCase):

    def app(self, text, title):
        contract = complete_contract({}, text, title)
        ws = Path(tempfile.mkdtemp())
        (ws / "backend.py").write_text(scaffold.complete_backend(contract), encoding="utf-8")
        smoke = smoke_test.run_smoke_test(ws, contract)
        self.assertEqual(smoke["status"], "PASSED", [c for c in smoke["checks"] if not c["ok"]] or smoke["reason"])
        spec = importlib.util.spec_from_file_location(f"variant_{ws.name}", ws / "backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.addCleanup(module.db.close)
        return contract, TestClient(module.app)

    def test_turkish_document_keeps_its_keys_and_messages(self):
        contract, client = self.app(TURKISH, "Basit Not Defteri")
        self.assertEqual((contract["lang"], contract["error_key"]), ("tr", "hata"))
        r = client.post("/api/notlar", json={"baslik": "Alışveriş", "icerik": "Süt al"})
        self.assertEqual((r.status_code, r.json()), (201, {"id": 1, "baslik": "Alışveriş", "icerik": "Süt al"}))
        self.assertEqual(client.post("/api/notlar", json={"baslik": " "}).json(), {"hata": "Başlık boş olamaz."})
        r = client.post("/api/notlar", json={"baslik": "x" * 101})
        self.assertEqual((r.status_code, r.json()), (400, {"hata": "Başlık en fazla 100 karakter olabilir."}))
        self.assertEqual(client.get("/api/notlar").json()["adet"], 1)
        self.assertEqual(client.delete("/api/notlar/1").json(), {"mesaj": "Not silindi."})
        r = client.delete("/api/notlar/1")
        self.assertEqual((r.status_code, r.json()), (404, {"hata": "Not bulunamadı."}))

    def test_markdown_and_very_long_documents(self):
        for text in (MARKDOWN, LONG):
            _, client = self.app(text, "Club Event Tracker")
            body = {"title": "Chess", "date": "2026-12-20", "location": "Room 4"}
            self.assertEqual(client.post("/api/events", json=body).status_code, 201)
            self.assertEqual(client.post("/api/events", json=dict(body, title="")).json(), {"error": "Event title is required."})
            self.assertEqual(client.get("/api/events", params={"search": "CHESS"}).json()["count"], 1)
            self.assertEqual(client.delete("/api/events/1").status_code, 204)
            self.assertEqual(client.delete("/api/events/1").json(), {"error": "Event not found."})

    def test_related_tables_use_the_documents_state_words(self):
        _, client = self.app(ISSUES, "Issue Tracker")
        client.post("/projects", json={"name": "Website"})
        r = client.post("/projects", json={"name": "website"})
        self.assertEqual((r.status_code, r.json()), (409, {"message": "Project already exists."}))
        issue = {"project_id": 1, "title": "Broken link", "priority": "high"}
        self.assertEqual(client.post("/issues", json=issue).json()["status"], "open")
        r = client.post("/issues", json=dict(issue, title=" "))  # a table with a link checks its title too
        self.assertEqual((r.status_code, r.json()), (400, {"message": "Issue title is required."}))
        self.assertEqual(client.post("/issues/1/close").json()["status"], "closed")
        self.assertEqual(client.post("/issues/9/close").json(), {"message": "Issue not found."})

    def test_list_order_and_length_follow_the_document(self):
        text = (MARKDOWN + "### 3.4 Latest events\n`GET /api/events/latest` returns `200 OK`: the 3 most recently added "
                "events, newest first, in the same format as 3.2.\n").replace(
            "returns `200 OK` with", "returns `200 OK`, sorted alphabetically by title, with")
        contract, client = self.app(text, "Club Event Tracker")
        for title in ("mango", "Apple", "zebra", "banana"):
            client.post("/api/events", json={"title": title, "date": "2026-12-20", "location": "Room 4"})
        titles = [e["title"] for e in client.get("/api/events").json()["events"]]
        self.assertEqual(titles, ["Apple", "banana", "mango", "zebra"])
        latest = client.get("/api/events/latest").json()
        self.assertEqual((latest["count"], [e["title"] for e in latest["events"]]), (3, ["banana", "zebra", "Apple"]))

        # an endpoint that ignores both is blamed
        ws = Path(tempfile.mkdtemp())
        code = scaffold.complete_backend(contract).replace(", order='main'", "").replace(", order='newest', limit=3", "")
        (ws / "backend.py").write_text(code, encoding="utf-8")
        errors = " | ".join(c.get("error") or "" for c in smoke_test.run_smoke_test(ws, contract)["checks"])
        self.assertIn("alfabetik", errors)
        self.assertIn("belge 3 istiyor", errors)

    def test_bad_request_is_not_a_request_body(self):
        text = "POST /x returns 201 Created. Empty name 400 Bad Request { \"error\": \"Name required.\" }\nGET /x 200 OK"
        post = spec_reader.read_spec(text)["endpoints"][0]
        self.assertNotIn("error", post["request"])
        self.assertNotIn("error", post["response_fields"])


if __name__ == "__main__":
    unittest.main()

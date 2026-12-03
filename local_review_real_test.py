"""
Integration Agent (phi4-mini) icin GERCEKCI yerel test.
Kasitli hatalar iceren kucuk bir uygulama uzerinde modelin ise yarar bulgu uretip uretmedigini
ve ne kadar surdugunu olcer. Bu dosyayi commit ETMEYIN.

Kullanim (proje klasorunde):
    python local_review_real_test.py            # Test A + Test B
    python local_review_real_test.py A          # sadece A
    python local_review_real_test.py B          # sadece B
"""
import sys
import time

from src.agents.integration_agent import IntegrationAgent

MAIN_PY = '''from fastapi import FastAPI
import sqlite3
app = FastAPI()
SECRET_KEY = "admin123"

def get_db():
    return sqlite3.connect("app.db")

@app.post("/register")
def register(email: str, password: str):
    db = get_db()
    hashed = hashlib.sha256(password.encode()).hexdigest()
    db.execute("INSERT INTO users (email, password) VALUES (?, ?)", (email, hashed))
    db.commit()
    return {"ok": True}
@app.get("/notes")
def list_notes():
    rows = get_db().execute("SELECT * FROM notes").fetchall()
    return rows
'''

SCHEMA_SQL = '''CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL
);

CREATE TABLE note (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    body TEXT,
    FOREIGN KEY (user_id) REFERENCES user(id)
);
'''

INDEX_HTML = '''<!DOCTYPE html>
<html>
<body>
  <ul id="notes"></ul>
  <script>
    fetch("/api/notes")
      .then(r => r.json())
      .then(list => {
        list.forEach(n => {
          document.getElementById("notes").innerHTML += "<li>" + n.body + "</li>";
        });
      });
  </script>
</body>
</html>
'''

TEST_AUTH_PY = '''from main import app, hash_password
from fastapi.testclient import TestClient

client = TestClient(app)

def test_register():
    r = client.post("/register", params={"email": "a@b.com", "password": "x"})
    assert r.status_code == 200
    assert hash_password("x") != "x"
'''

TEST_A = {
    "backend/main.py": MAIN_PY,
    "database/schema.sql": SCHEMA_SQL,
    "frontend/index.html": INDEX_HTML,
    "tests/test_auth.py": TEST_AUTH_PY,
}

FILLER = "def helper_{i}(x):\n    return x * {i}\n\n" * 60
TEST_B = dict(TEST_A)
for i in range(8):
    TEST_B[f"backend/utils_{i}.py"] = FILLER.format(i=i)

EXPECTED = [
    "sabit gizli anahtar (SECRET_KEY)", "hashlib import yok", "notes/note tablo adi uyumsuz",
    "password/password_hash sutun uyumsuz", "REFERENCES user/users", "/api/notes ile /notes",
    "innerHTML XSS", "hash_password tanimsiz",
]


def run(name, files):
    agent = IntegrationAgent()
    print("=" * 70)
    print(f"{name}: {len(files)} dosya | limitler: dosya basi {agent.llm_max_chars_per_file}, "
          f"toplam {agent.llm_max_total_chars}, num_predict {agent.llm_num_predict}")
    t = time.time()
    report = agent.inspect_artifacts(files, run_id=f"local_{name}", task_description="Notes uygulamasi: kayit, giris, not listesi")
    elapsed = time.time() - t
    print(f"sure: {elapsed:.1f} sn | status: {report.status} | review_mode: {report.review_mode} "
          f"| fallback_reason: {report.fallback_reason}")
    print(f"toplam bulgu: {len(report.findings)}")
    for f in report.findings:
        print(f"  [{f.severity}] {f.file_path}: {f.issue}")
    print("ozet:", report.summary)
    return elapsed


if __name__ == "__main__":
    which = (sys.argv[1].upper() if len(sys.argv) > 1 else "AB")
    print("Kasitli hatalar (bunlari bulmasini bekliyoruz):")
    for i, e in enumerate(EXPECTED, 1):
        print(f"  {i}. {e}")
    if "A" in which:
        run("TEST_A", TEST_A)
    if "B" in which:
        run("TEST_B", TEST_B)

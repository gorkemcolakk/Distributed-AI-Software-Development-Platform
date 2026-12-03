"""
S5 (Eren Görkem Çolak, 3 Dec): a project document can be attached to the requirement in the UI, the way a
file is attached to a chat message. Covers reading PDF / Word / text / images, OCR for pictured pages
(Tesseract is faked: CI has none), the requirement built from note + documents, the planner reading a
long document with a large enough context window, and the agents getting only the beginning of it.
No network, no Ollama, no Tesseract.
"""

import io
import json
import os
import subprocess
import sys
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.base_agent import AgentCapabilityProfile, AgentStatus, BaseAgent, TaskResult
from src.master import analyzer, document_reader as dr
from src.master.analyzer import RequirementsAnalyzer
from src.master.capability_eval import CapabilityEvaluator
from src.master.orchestrator import (AGENT_REQUIREMENT_CHARS, AGENT_REQUIREMENT_CUT, MasterOrchestrator,
                                     requirement_for_agents)
from src.security.input_validation import MAX_REQUIREMENT_LENGTH, validate_requirement_text

ENGINE = dr.OcrEngine("tesseract", "tur+eng")


def text_pdf(lines):
    """A one-page PDF with real text (Helvetica, ASCII), built by hand with a correct xref table."""
    content = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               "/Resources << /Font << /F1 5 0 R >> >> >>",
               f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def scanned_pdf(pages=1):
    """A PDF whose pages are only pictures, like a scanner's output."""
    from PIL import Image, ImageDraw
    images = []
    for i in range(pages):
        img = Image.new("RGB", (600, 800), "white")
        ImageDraw.Draw(img).text((40, 40), f"Sayfa {i + 1}", fill="black")
        images.append(img)
    buf = io.BytesIO()
    images[0].save(buf, "PDF", save_all=True, append_images=images[1:], resolution=72)
    return buf.getvalue()


def png_bytes():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (200, 100), "white").save(buf, "PNG")
    return buf.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def docx_bytes(body_xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", f'<?xml version="1.0" encoding="UTF-8"?><w:document {W}>'
                                         f'<w:body>{body_xml}</w:body></w:document>')
    return buf.getvalue()


def para(text, bullet=False):
    ppr = '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>' if bullet else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def fake_tesseract(text="Kütüphane uygulaması: kullanıcılar kitap ödünç alır ve iade eder."):
    """subprocess.run stand-in for `tesseract <img> stdout -l tur+eng --psm 3`."""
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=text.encode("utf-8"), stderr=b"")
    return run, calls


class TestReadingDocuments(unittest.TestCase):

    def test_text_pdf(self):
        doc = dr.read_document("Proje.PDF", text_pdf(["Library app", "Users borrow and return books"]))
        self.assertTrue(doc.ok, doc.error)
        self.assertEqual((doc.kind, doc.pages, doc.ocr_pages), ("PDF", 1, 0))
        self.assertIn("Users borrow and return books", doc.text)

    def test_word_paragraphs_bullets_and_tables_in_order(self):
        table = ('<w:tbl><w:tr><w:tc>' + para("Varlık") + '</w:tc><w:tc>' + para("Alanlar") + '</w:tc></w:tr>'
                 '<w:tr><w:tc>' + para("Kitap") + '</w:tc><w:tc>' + para("başlık, yazar") + '</w:tc></w:tr></w:tbl>')
        body = (para("Kütüphane Ödünç Sistemi") + para("Kitap ödünç alma", bullet=True) + table
                + '<w:p><w:r><w:delText>silinen</w:delText><w:t>Son satır</w:t></w:r></w:p>')
        doc = dr.read_document("tanim.docx", docx_bytes(body))
        self.assertTrue(doc.ok, doc.error)
        self.assertEqual(doc.text, "Kütüphane Ödünç Sistemi\n- Kitap ödünç alma\nVarlık | Alanlar\n"
                                   "Kitap | başlık, yazar\nSon satır")

    def test_broken_word_file_and_old_doc_format(self):
        self.assertIn("Word dosyası açılamadı", dr.read_document("x.docx", b"not a zip").error)
        self.assertIn("Desteklenmeyen", dr.read_document("eski.doc", b"\xd0\xcf\x11\xe0").error)

    def test_text_files_in_utf8_and_windows_turkish(self):
        text = "Öğrenci kayıt sistemi: ders seçimi, iptal"
        self.assertEqual(dr.read_document("a.txt", text.encode("utf-8-sig")).text, text)
        self.assertEqual(dr.read_document("a.md", text.encode("cp1254")).text, text)

    def test_control_characters_are_removed_so_the_validator_accepts_the_text(self):
        doc = dr.read_document("a.txt", "Başlık\x0cSayfa 2\x07 metin\u00ad\u200b\r\n\r\n\r\n\r\nson".encode("utf-8"))
        self.assertEqual(doc.text, "Başlık\nSayfa 2 metin\n\nson")
        validate_requirement_text(dr.compose_requirement("", [doc]))

    def test_empty_too_big_and_broken_files_report_instead_of_raising(self):
        self.assertEqual(dr.read_document("a.pdf", b"").error, "Dosya boş.")
        with patch.object(dr, "MAX_FILE_BYTES", 10):
            self.assertIn("çok büyük", dr.read_document("a.txt", b"x" * 11).error)
        self.assertIn("PDF açılamadı", dr.read_document("a.pdf", b"%PDF-1.4 garbage").error)
        self.assertFalse(dr.read_document("a.pdf", b"%PDF-1.4 garbage").ok)

    def test_missing_library_tells_how_to_fix_it(self):
        with patch.dict(sys.modules, {"pypdf": None}):
            doc = dr.read_document("a.pdf", text_pdf(["Library app"]))
        self.assertIn("pip install -r requirements.txt", doc.error)

    def test_password_protected_pdf(self):
        from pypdf import PdfReader, PdfWriter
        writer = PdfWriter()
        writer.append(PdfReader(io.BytesIO(text_pdf(["secret"]))))
        try:
            writer.encrypt("parola", algorithm="RC4-128")
        except Exception as exc:  # pragma: no cover - depends on pypdf's crypto backend
            self.skipTest(f"pypdf cannot encrypt here: {exc}")
        buf = io.BytesIO()
        writer.write(buf)
        self.assertIn("parola korumalı", dr.read_document("a.pdf", buf.getvalue()).error)


class TestPicturedPages(unittest.TestCase):

    def test_scanned_pdf_without_tesseract_is_shown_with_a_clear_note(self):
        doc = dr.read_document("taranmis.pdf", scanned_pdf(2), use_ocr=False)
        self.assertIsNone(doc.error)
        self.assertFalse(doc.ok)
        self.assertEqual(doc.pages, 2)
        self.assertIn("taranmış", doc.notes[0])
        self.assertIn("Tesseract OCR", doc.notes[0])

    def test_scanned_pdf_is_read_with_ocr(self):
        run, calls = fake_tesseract()
        with patch.object(dr.subprocess, "run", side_effect=run):
            doc = dr.read_document("taranmis.pdf", scanned_pdf(2), ocr=ENGINE)
        self.assertTrue(doc.ok, doc.notes)
        self.assertEqual((doc.pages, doc.ocr_pages), (2, 2))
        self.assertIn("ödünç alır", doc.text)
        self.assertEqual(calls[0][2:], ["stdout", "-l", "tur+eng", "--psm", "3"])
        self.assertEqual(doc.notes, [])

    def test_only_pictured_pages_go_to_ocr_and_the_page_limit_holds(self):
        run, calls = fake_tesseract()
        with patch.object(dr.subprocess, "run", side_effect=run), patch.object(dr, "MAX_OCR_PAGES", 1):
            doc = dr.read_document("taranmis.pdf", scanned_pdf(3), ocr=ENGINE)
        self.assertEqual((len(calls), doc.ocr_pages), (1, 1))
        self.assertIn("ilk 1 tanesi", doc.notes[0])
        with patch.object(dr.subprocess, "run", side_effect=run):
            calls.clear()
            dr.read_document("metin.pdf", text_pdf(["Library app with users and books"]), ocr=ENGINE)
        self.assertEqual(calls, [])   # a text PDF never goes to OCR

    def test_ocr_failure_keeps_the_document_and_says_so(self):
        def fail(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, 1)
        with patch.object(dr.subprocess, "run", side_effect=fail):
            doc = dr.read_document("taranmis.pdf", scanned_pdf(1), ocr=ENGINE)
        self.assertIsNone(doc.error)
        self.assertIn("zaman aşımına", doc.notes[0])

    def test_english_only_tesseract_warns_about_turkish_letters(self):
        run, _ = fake_tesseract()
        with patch.object(dr.subprocess, "run", side_effect=run):
            doc = dr.read_document("taranmis.pdf", scanned_pdf(1), ocr=dr.OcrEngine("tesseract", "eng"))
        self.assertTrue(any("Türkçe dil paketi yok" in n for n in doc.notes))

    def test_photo_of_a_document(self):
        self.assertIn("Tesseract OCR", dr.read_document("foto.png", png_bytes(), use_ocr=False).error)
        run, _ = fake_tesseract("Restoran sipariş sistemi")
        with patch.object(dr.subprocess, "run", side_effect=run):
            doc = dr.read_document("foto.JPG", png_bytes(), ocr=ENGINE)
        self.assertEqual((doc.text, doc.kind, doc.ocr_pages), ("Restoran sipariş sistemi", "Görsel", 1))


class TestFindingTesseract(unittest.TestCase):

    def setUp(self):
        dr._OCR_CACHE.clear()
        self.addCleanup(dr._OCR_CACHE.clear)

    def probe(self, langs_output, returncode=0):
        def run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, returncode, stdout=langs_output.encode(), stderr=b"")
        with patch.dict(os.environ, {"TESSERACT_CMD": "C:/ocr/tesseract.exe"}), \
                patch.object(dr.os.path, "isfile", side_effect=lambda p: p == "C:/ocr/tesseract.exe"), \
                patch.object(dr.subprocess, "run", side_effect=run):
            return dr.find_ocr()

    def test_turkish_language_pack_is_used_when_installed(self):
        engine = self.probe('List of available languages in "C:/ocr/tessdata/" (3):\neng\nosd\ntur\n')
        self.assertEqual(engine, dr.OcrEngine("C:/ocr/tesseract.exe", "tur+eng"))
        self.assertTrue(engine.turkish)

    def test_english_only_and_broken_installs(self):
        self.assertEqual(self.probe("List of available languages (2):\neng\nosd\n").lang, "eng")
        dr._OCR_CACHE.clear()
        self.assertIsNone(self.probe("List of available languages (1):\nosd\n"))
        dr._OCR_CACHE.clear()
        self.assertIsNone(self.probe("", returncode=1))

    def test_no_tesseract_anywhere(self):
        with patch.dict(os.environ, {"TESSERACT_CMD": ""}), patch.object(dr.shutil, "which", return_value=None), \
                patch.object(dr.os.path, "isfile", return_value=False):
            self.assertIsNone(dr.find_ocr())


class TestRequirementFromDocuments(unittest.TestCase):

    def doc(self, name, text):
        return dr.DocumentText(name=name, kind="PDF", text=text)

    def test_note_and_documents_between_markers(self):
        req = dr.compose_requirement("  Yöneticiler de kitap silebilsin. ",
                                     [self.doc("tanim.pdf", "Kütüphane uygulaması"),
                                      dr.DocumentText(name="bos.pdf", kind="PDF", notes=["taranmış"])])
        self.assertEqual(req, "Yöneticiler de kitap silebilsin.\n\n--- Ekli belge: tanim.pdf ---\n"
                              "Kütüphane uygulaması\n--- Belge sonu ---")
        self.assertEqual(dr.compose_requirement("", [self.doc("a.pdf", "x")]).count(analyzer.DOCUMENT_MARKER), 1)

    def test_long_documents_are_shortened_within_the_validator_limit(self):
        docs = [self.doc("a.pdf", "kelime " * 6000), self.doc("b.pdf", "uzun " * 9000)]
        req = dr.compose_requirement("not", docs)
        self.assertLessEqual(len(req), MAX_REQUIREMENT_LENGTH)
        self.assertIn(dr.TRUNCATED, req)
        self.assertTrue(req.endswith(dr.DOC_END))
        validate_requirement_text(req)
        small = dr.compose_requirement("not", docs, limit=500)
        self.assertLessEqual(len(small), 500)

    def test_title_is_the_app_name_the_brief_gives(self):
        cover = self.doc("tarama.pdf", "T.C. Örnek Üniversitesi\nSpor Salonu Üyelik Sistemi\nProje Tanım Belgesi - CM6453")
        self.assertEqual(dr.requirement_title("Admin paneli de olsun", [cover]), "Spor Salonu Üyelik Sistemi")
        heading = self.doc("a.pdf", "Kütüphane Ödünç Sistemi - Proje Tanımı\n\nBu projede...")
        self.assertEqual(dr.requirement_title("", [heading]), "Kütüphane Ödünç Sistemi")
        prose = self.doc("a.pdf", "Bu projede bir spor salonu için üyelik ve ders rezervasyon sistemi geliştirilecektir.")
        self.assertEqual(dr.requirement_title("", [prose]), "Ders Rezervasyon Sistemi")
        self.assertEqual(dr.document_app_name("Bir kafe için sipariş uygulaması yapılacak."),
                         "Kafe için Sipariş Uygulaması")   # a sentence is not taken as a heading
        self.assertIsNone(dr.document_app_name("Ödev: veri tabanı dersi. Raporlar Cuma."))

    def test_title_comes_from_the_note_else_the_file_name(self):
        docs = [self.doc("kutuphane_odunc-sistemi.v2.pdf", "metin")]
        self.assertEqual(dr.requirement_title("Kütüphane ödünç\nsistemi", docs), "Kütüphane ödünç sistemi")
        self.assertEqual(dr.requirement_title("", docs), "kutuphane odunc sistemi v2")
        self.assertEqual(dr.requirement_title("", []), "Generated Software System")


class TestPlannerReadsTheDocument(unittest.TestCase):

    def plan(self, requirement):
        prompts = []

        def client(prompt):
            prompts.append(prompt)
            return json.dumps({"tasks": [{"id": "t1", "category": "BACKEND", "title": "API", "description": "x"}]})
        RequirementsAnalyzer(use_llm=True, llm_client=client).decompose(requirement, "Kütüphane")
        return prompts[0]

    def test_typed_requirement_prompt_is_unchanged(self):
        requirement = "Bir kütüphane uygulaması istiyorum: kitap ekle, ödünç al, iade et."
        prompt = self.plan(requirement)
        # exactly the prompt the planner built before documents existed (PROMPT with the text as typed)
        self.assertEqual(prompt, analyzer.PROMPT.format(max_tasks=analyzer.MAX_LLM_TASKS, title="Kütüphane",
                                                        requirement=requirement))
        self.assertIsNone(analyzer.planner_num_ctx(prompt))   # Ollama's default window, model stays loaded

    def test_typed_requirement_request_to_ollama_is_unchanged(self):
        sent = {}

        class Response:
            def read(self):
                return b'{"response": "{}"}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(req, timeout=None):
            sent.update(body=json.loads(req.data.decode("utf-8")), timeout=timeout)
            return Response()
        planner = RequirementsAnalyzer(use_llm=True, host="http://127.0.0.1:9", timeout=180)
        prompt = analyzer.PROMPT.format(max_tasks=10, title="Kütüphane", requirement="Kütüphane uygulaması")
        with patch.object(analyzer.urllib.request, "urlopen", side_effect=urlopen):
            planner._call_ollama(prompt)
        self.assertEqual(sent["body"], {"model": planner.model, "prompt": prompt, "stream": False, "format": "json",
                                        "keep_alive": "30m",
                                        "options": {"temperature": 0.1, "seed": 42, "num_predict": 1500}})
        self.assertEqual(sent["timeout"], 180)

    def test_document_gets_the_hint_and_is_read_far_beyond_the_old_4000_characters(self):
        body = "Gereksinim cümlesi. " * 600 + "SON_ISTEK"
        prompt = self.plan(dr.compose_requirement("", [dr.DocumentText(name="a.pdf", kind="PDF", text=body)]))
        self.assertIn(analyzer.DOCUMENT_HINT, prompt)
        self.assertIn("SON_ISTEK", prompt)
        with patch.dict(os.environ, {"MASTER_ANALYZER_MAX_CHARS": "5000"}):
            self.assertNotIn("SON_ISTEK", self.plan(body))

    def test_context_window_fits_the_prompt_and_is_capped(self):
        self.assertIsNone(analyzer.planner_num_ctx("x" * 3000))
        self.assertEqual(analyzer.planner_num_ctx("x" * 12000), 8192)
        self.assertEqual(analyzer.planner_num_ctx("x" * 200000), analyzer.MAX_PLANNER_CTX)

    def test_ollama_request_carries_num_ctx_only_when_needed(self):
        bodies = []

        class Response:
            def __init__(self):
                self.data = json.dumps({"response": "{}"}).encode()

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        timeouts = []

        def urlopen(req, timeout=None):
            bodies.append(json.loads(req.data.decode("utf-8")))
            timeouts.append(timeout)
            return Response()
        planner = RequirementsAnalyzer(use_llm=True, host="http://127.0.0.1:9", timeout=180)
        with patch.object(analyzer.urllib.request, "urlopen", side_effect=urlopen):
            planner._call_ollama("kısa istem")
            planner._call_ollama("u" * 20000)
            planner._call_ollama(f"{analyzer.DOCUMENT_HINT}\n--- Ekli belge: a.pdf ---\nkısa\n--- Belge sonu ---")
        self.assertNotIn("num_ctx", bodies[0]["options"])
        self.assertEqual(bodies[1]["options"]["num_ctx"], 12288)
        self.assertNotIn("num_ctx", bodies[2]["options"])
        # a typed requirement keeps its timeout; a long prompt or any attached document gets more time
        self.assertEqual(timeouts, [180, analyzer.LONG_PROMPT_TIMEOUT, analyzer.LONG_PROMPT_TIMEOUT])
        self.assertEqual(bodies[1]["options"]["num_predict"], analyzer.PLANNER_NUM_PREDICT)


class RecordingAgent(BaseAgent):
    def __init__(self):
        super().__init__(agent_id="db", name="Db", model_name="fake:1b",
                         capability_profile=AgentCapabilityProfile(90, 90, 90, ["database"]))
        self.tasks = []

    def execute_task(self, task):
        self.tasks.append(task)
        self.status = AgentStatus.IDLE
        return TaskResult(task_id=task["task_id"], agent_id=self.agent_id, status="SUCCESS",
                          output_artifacts={"files": [{"filename": "schema.sql",
                                                       "content": "CREATE TABLE IF NOT EXISTS books (id INTEGER);"}],
                                            "generation_mode": "ollama"},
                          logs=[], execution_time_seconds=0.0)


class TestAgentsGetTheBeginningOnly(unittest.TestCase):

    def test_short_requirement_is_unchanged(self):
        text = "Kütüphane uygulaması " * 20
        self.assertEqual(requirement_for_agents(text), text)

    def test_long_requirement_is_cut_at_a_word_with_a_note(self):
        text = "kelime " * 1000
        short = requirement_for_agents(text)
        self.assertTrue(short.endswith(AGENT_REQUIREMENT_CUT))
        head = short[:-len(AGENT_REQUIREMENT_CUT) - 1]
        self.assertLessEqual(len(head), AGENT_REQUIREMENT_CHARS)
        self.assertTrue(head.endswith("kelime"))

    def test_engine_plans_from_the_whole_document_and_sends_agents_the_beginning(self):
        agent = RecordingAgent()
        evaluator = CapabilityEvaluator()
        evaluator.register_agent(agent)
        orch = MasterOrchestrator(evaluator=evaluator, persist=False, write_artifacts=False)
        seen = {}

        def decompose(text, title):
            seen["planner"] = text
            return {"requirement_id": "r", "project_title": title, "raw_requirement": text, "total_tasks": 1,
                    "shared_contract": None,
                    "tasks": [{"task_id": "task-db-1", "title": "Şema", "category": "DATABASE",
                               "description": "tables", "dependencies": [], "required_specialty": "database"}]}
        orch.analyzer.decompose = decompose
        requirement = dr.compose_requirement(
            "Not", [dr.DocumentText(name="a.pdf", kind="PDF", text="Gereksinim. " * 2000 + "SON")])
        with patch.dict(os.environ, {"MASTER_SMOKE_TEST": "false"}):
            orch.process_requirement(requirement, "a")
        self.assertTrue(seen["planner"].endswith("SON\n--- Belge sonu ---"))
        sent = agent.tasks[0]["context_artifacts"]["requirement"]
        self.assertTrue(sent.startswith("Not\n\n--- Ekli belge: a.pdf ---"))
        self.assertLess(len(sent), AGENT_REQUIREMENT_CHARS + len(AGENT_REQUIREMENT_CUT) + 2)


if __name__ == "__main__":
    unittest.main()

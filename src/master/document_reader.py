"""
S5: requirement documents attached in the UI (PDF, Word, text, images).

A user can attach a project document next to the typed note, the way a file is attached to a chat
message. This module reads the document's text; the UI hands it to the Master planner together with
the note (compose_requirement). Nothing here talks to an agent.

Text PDFs, .docx, .txt and .md need nothing extra. Scanned PDFs (pages that are pictures) and photos
(.png/.jpg) are read with Tesseract OCR when it is installed on the Master's machine (TESSERACT_CMD,
PATH or the default install folder). Without Tesseract the document is still shown, with a clear note
that its pictured pages could not be read - reading never raises.
"""

import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence
from xml.etree import ElementTree as ET

from src.security.input_validation import MAX_REQUIREMENT_LENGTH

SUPPORTED_SUFFIXES = (".pdf", ".docx", ".txt", ".md", ".png", ".jpg", ".jpeg")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_PDF_PAGES = 60      # pages read from one PDF
MAX_OCR_PAGES = 15      # pictured pages sent to OCR (a few seconds each)
MIN_PAGE_LETTERS = 25   # a page with fewer letters than this is a picture (scanned page)
OCR_DPI = 300
OCR_TIMEOUT = 120       # seconds per page
DOC_START = "--- Ekli belge: {name} ---"
DOC_END = "--- Belge sonu ---"
DOC_MARKER = "--- Ekli belge:"
TRUNCATED = "[...] (belge kısaltıldı)"

KINDS = {".pdf": "PDF", ".docx": "Word", ".txt": "Metin", ".md": "Metin",
         ".png": "Görsel", ".jpg": "Görsel", ".jpeg": "Görsel"}
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# Control characters the requirement validator rejects (tab and newline stay), C1 controls, soft hyphen
# and zero-width characters that PDF and Word text often carries.
_UNWANTED = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f\u00ad\u200b-\u200d\u2060\ufeff]")
_TESSERACT_DEFAULTS = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Tesseract-OCR", "tesseract.exe"),
)


class DocumentError(Exception):
    """The document cannot be read at all (the message is shown to the user, in Turkish)."""


@dataclass
class DocumentText:
    name: str
    kind: str
    text: str = ""
    pages: int = 0
    ocr_pages: int = 0
    notes: List[str] = field(default_factory=list)   # warnings shown on the attachment
    error: Optional[str] = None                       # set when nothing could be read

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.text.strip())


@dataclass(frozen=True)
class OcrEngine:
    cmd: str
    lang: str            # "tur+eng", "tur" or "eng"

    @property
    def turkish(self) -> bool:
        return "tur" in self.lang.split("+")


# ---------------------------------------------------------------- text helpers
def clean_text(text: str) -> str:
    """Text the requirement validator accepts: NFC, \\n line ends, no control characters, no blank runs."""
    text = unicodedata.normalize("NFC", str(text or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0c", "\n").replace("\u00a0", " ")
    text = _UNWANTED.sub("", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _letters(text: str) -> int:
    return sum(ch.isalpha() for ch in text or "")


def _safe_name(name: str) -> str:
    return " ".join(str(name or "belge").split())[:120] or "belge"


# ---------------------------------------------------------------- OCR
_OCR_CACHE: Dict[str, Optional[OcrEngine]] = {}


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ocr() -> Optional[OcrEngine]:
    """Tesseract on this machine, or None. A found engine is cached; a missing one is looked up again
    next time, so installing Tesseract works after restarting the UI."""
    candidates = [os.environ.get("TESSERACT_CMD", "").strip(), shutil.which("tesseract") or ""]
    candidates += list(_TESSERACT_DEFAULTS)
    for cmd in candidates:
        if not cmd or not os.path.isfile(cmd):
            continue
        if cmd in _OCR_CACHE:
            return _OCR_CACHE[cmd]
        engine = _probe(cmd)
        _OCR_CACHE[cmd] = engine
        if engine:
            return engine
    return None


def _probe(cmd: str) -> Optional[OcrEngine]:
    try:
        done = subprocess.run([cmd, "--list-langs"], capture_output=True, timeout=20,
                              creationflags=_no_window())
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    out = (done.stdout or b"").decode("utf-8", "replace") + (done.stderr or b"").decode("utf-8", "replace")
    langs = {line.strip() for line in out.splitlines()[1:] if line.strip() and " " not in line.strip()}
    if "tur" in langs:
        return OcrEngine(cmd, "tur+eng" if "eng" in langs else "tur")
    if "eng" in langs:
        return OcrEngine(cmd, "eng")
    return None


def ocr_image(engine: OcrEngine, image) -> str:
    """Text of one PIL image (or image file bytes) read by Tesseract."""
    with tempfile.TemporaryDirectory(prefix="ocr-") as tmp:
        path = Path(tmp) / "page.png"
        if isinstance(image, (bytes, bytearray)):
            from PIL import Image
            with Image.open(io.BytesIO(image)) as img:
                img.save(path, format="PNG")
        else:
            image.save(path, format="PNG")
        try:
            done = subprocess.run([engine.cmd, str(path), "stdout", "-l", engine.lang, "--psm", "3"],
                                  capture_output=True, timeout=OCR_TIMEOUT, creationflags=_no_window())
        except subprocess.TimeoutExpired as exc:
            raise DocumentError("OCR bir sayfada zaman aşımına uğradı.") from exc
        except OSError as exc:
            raise DocumentError("Tesseract OCR çalıştırılamadı.") from exc
    if done.returncode != 0:
        raise DocumentError("Tesseract OCR sayfayı okuyamadı.")
    return (done.stdout or b"").decode("utf-8", "replace")


def _ocr_note(engine: OcrEngine) -> Optional[str]:
    return None if engine.turkish else "Tesseract'ta Türkçe dil paketi yok: ş, ğ, ı gibi harfler hatalı okunabilir."


# ---------------------------------------------------------------- readers
def _read_text(doc: DocumentText, data: bytes) -> None:
    for encoding in ("utf-8-sig", "cp1254"):
        try:
            doc.text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        doc.text = data.decode("latin-1")


def _paragraph(p) -> str:
    parts = []
    for node in p.iter():
        if node.tag == _W + "t" and node.text:
            parts.append(node.text)
        elif node.tag == _W + "tab":
            parts.append("\t")
        elif node.tag in (_W + "br", _W + "cr"):
            parts.append("\n")
    text = "".join(parts).strip()
    style = p.find(f"{_W}pPr/{_W}pStyle")
    style_id = (style.get(_W + "val") or "").lower() if style is not None else ""
    if text and (p.find(f"{_W}pPr/{_W}numPr") is not None or "list" in style_id or "liste" in style_id):
        text = "- " + text
    return text


def _read_docx(doc: DocumentText, data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml = zf.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise DocumentError("Word dosyası açılamadı: bozuk ya da .docx değil (eski .doc ise .docx olarak kaydedin).") from exc
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise DocumentError("Word dosyasının içeriği okunamadı.") from exc
    body = root.find(_W + "body")
    lines: List[str] = []
    for el in (body if body is not None else []):
        if el.tag == _W + "p":
            lines.append(_paragraph(el))
        elif el.tag == _W + "tbl":
            for row in el.iter(_W + "tr"):
                cells = [" ".join(t for t in (_paragraph(p) for p in cell.iter(_W + "p")) if t)
                         for cell in row.findall(_W + "tc")]
                if any(cells):
                    lines.append(" | ".join(cells))
        elif el.tag == _W + "sdt":   # content controls (e.g. a cover page block)
            lines.extend(_paragraph(p) for p in el.iter(_W + "p"))
    doc.text = "\n".join(lines)
    if not clean_text(doc.text):
        doc.notes.append("Word belgesinde okunacak metin yok (yalnızca resim olabilir).")


def _render_pages(data: bytes, indexes: Sequence[int]):
    import pypdfium2 as pdfium   # only needed for pictured pages
    pdf = pdfium.PdfDocument(data)
    try:
        for i in indexes:
            page = pdf[i]
            try:
                yield i, page.render(scale=OCR_DPI / 72).to_pil()
            finally:
                page.close()
    finally:
        pdf.close()


def _has_images(page) -> bool:
    try:
        return len(page.images) > 0
    except Exception:
        return True   # cannot tell: let OCR try


def _read_pdf(doc: DocumentText, data: bytes, ocr: Optional[OcrEngine]) -> None:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    logging.getLogger("pypdf").setLevel(logging.ERROR)   # font-table warnings are noise for the user
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentError("PDF parola korumalı: parolasız bir kopyasını yükleyin.")
        page_list = list(reader.pages)
    except DocumentError:
        raise
    except (PdfReadError, ValueError, OSError, KeyError, NotImplementedError) as exc:
        raise DocumentError("PDF açılamadı: dosya bozuk ya da PDF değil.") from exc
    doc.pages = len(page_list)
    if doc.pages > MAX_PDF_PAGES:
        doc.notes.append(f"Belge {doc.pages} sayfa: ilk {MAX_PDF_PAGES} sayfa okundu.")
    texts: List[str] = []
    pictured: List[int] = []
    for i, page in enumerate(page_list[:MAX_PDF_PAGES]):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        texts.append(text)
        if _letters(text) < MIN_PAGE_LETTERS and _has_images(page):
            pictured.append(i)
    if pictured:
        _ocr_pdf_pages(doc, data, pictured, texts, ocr)
    doc.text = "\n\n".join(t.strip() for t in texts if t.strip())


def _ocr_pdf_pages(doc: DocumentText, data: bytes, pictured: List[int], texts: List[str],
                   ocr: Optional[OcrEngine]) -> None:
    whole = len(pictured) == len(texts)
    if ocr is None:
        doc.notes.append(
            ("Bu PDF taranmış (sayfalar resim) görünüyor" if whole else f"{len(pictured)} sayfa resim olarak görünüyor")
            + ": metnini okumak için Master bilgisayarına Tesseract OCR kurulmalı (kurulumdan sonra arayüzü yeniden başlatın).")
        return
    todo = pictured[:MAX_OCR_PAGES]
    if len(pictured) > MAX_OCR_PAGES:
        doc.notes.append(f"{len(pictured)} resim sayfadan ilk {MAX_OCR_PAGES} tanesi OCR ile okundu.")
    try:
        for i, image in _render_pages(data, todo):
            text = ocr_image(ocr, image)
            if _letters(text) > _letters(texts[i]):
                texts[i] = text
                doc.ocr_pages += 1
    except ImportError:
        doc.notes.append("Resim sayfaları okunamadı: pypdfium2 kurulu değil (pip install -r requirements.txt).")
        return
    except DocumentError as exc:
        doc.notes.append(f"Resim sayfaların bir kısmı okunamadı: {exc}")
    except Exception as exc:   # a broken page image must not lose the rest of the document
        doc.notes.append(f"Resim sayfaların bir kısmı okunamadı ({type(exc).__name__}).")
    note = _ocr_note(ocr)
    if doc.ocr_pages and note:
        doc.notes.append(note)


def _read_image(doc: DocumentText, data: bytes, ocr: Optional[OcrEngine]) -> None:
    if ocr is None:
        raise DocumentError("Görseldeki yazıyı okumak için Master bilgisayarına Tesseract OCR kurulmalı "
                            "(kurulumdan sonra arayüzü yeniden başlatın).")
    try:
        doc.text = ocr_image(ocr, data)
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("Görsel açılamadı: dosya bozuk ya da desteklenmeyen biçimde.") from exc
    doc.pages, doc.ocr_pages = 1, 1
    note = _ocr_note(ocr)
    if note:
        doc.notes.append(note)


def read_document(name: str, data: bytes, ocr: Optional[OcrEngine] = None, use_ocr: bool = True) -> DocumentText:
    """Reads one attached document. Never raises: problems end up in .error (nothing read) or .notes."""
    suffix = Path(str(name or "")).suffix.lower()
    doc = DocumentText(name=Path(str(name or "belge")).name, kind=KINDS.get(suffix, "Belge"))
    try:
        if suffix not in SUPPORTED_SUFFIXES:
            raise DocumentError("Desteklenmeyen dosya türü: PDF, Word (.docx), TXT, MD, PNG ya da JPG yükleyin.")
        if not data:
            raise DocumentError("Dosya boş.")
        if len(data) > MAX_FILE_BYTES:
            raise DocumentError(f"Dosya çok büyük (en çok {MAX_FILE_BYTES // (1024 * 1024)} MB).")
        engine = (ocr or find_ocr()) if use_ocr and suffix in (".pdf",) + IMAGE_SUFFIXES else None
        if suffix == ".pdf":
            _read_pdf(doc, data, engine)
        elif suffix == ".docx":
            _read_docx(doc, data)
        elif suffix in IMAGE_SUFFIXES:
            _read_image(doc, data, engine)
        else:
            _read_text(doc, data)
        doc.text = clean_text(doc.text)
        if not doc.text and not doc.notes:
            doc.notes.append("Belgede okunacak metin bulunamadı.")
    except DocumentError as exc:
        doc.error, doc.text = str(exc), ""
    except ImportError:   # pypdf / Pillow missing on a machine that did not reinstall requirements.txt
        doc.error, doc.text = "Belge okuyucu kütüphanesi eksik: pip install -r requirements.txt çalıştırın.", ""
    except Exception as exc:   # an unexpected library error is reported, not raised into the UI
        doc.error, doc.text = f"Belge okunamadı ({type(exc).__name__}).", ""
    return doc


# ---------------------------------------------------------------- requirement
def compose_requirement(note: str, documents: Sequence[DocumentText], limit: int = MAX_REQUIREMENT_LENGTH) -> str:
    """The requirement the Master plans from: the typed note, then every readable document between
    marker lines. Document text is shortened so the whole stays within the validator's limit."""
    head = clean_text(note)
    parts = [head] if head else []
    used = len(head)
    for doc in documents:
        if not doc.ok:
            continue
        start, end = DOC_START.format(name=_safe_name(doc.name)), DOC_END
        room = limit - used - len(start) - len(end) - 4 - (2 if parts else 0)
        if room <= len(TRUNCATED) + 50:
            break
        body = doc.text if len(doc.text) <= room else doc.text[:room - len(TRUNCATED) - 1].rstrip() + "\n" + TRUNCATED
        block = f"{start}\n{body}\n{end}"
        parts.append(block)
        used += len(block) + 2
    return "\n\n".join(parts)


_APP_NOUN = r"(?:uygulamas[ıi]|sistemi|sitesi|platformu|portal[ıi])"
_TITLE_LINE = re.compile(rf"\b{_APP_NOUN}\b", re.IGNORECASE)
_APP_PHRASE = re.compile(rf"((?:[a-zçğıöşüâîû]+\s+){{1,3}}){_APP_NOUN}\b")
# 11 Dec: the instructor's English brief is headed "Simple Library Management System (SLMS)"
_TITLE_LINE_EN = re.compile(r"\b(?:system|application|app|portal|platform|website|web site|tracker|manager"
                            r"|planner|store|shop)\b", re.IGNORECASE)
_FILLER = {"ve", "bir", "için", "ile", "bu", "da", "de", "olan", "yeni", "basit", "küçük"}


def _tr_title(words: List[str]) -> str:
    return " ".join(w if w in _FILLER else w[:1].replace("i", "İ").upper() + w[1:] for w in words)


def document_app_name(text: str, limit: int = 60) -> Optional[str]:
    """The application's name in a project brief: a short heading line that names a system / app
    ("Spor Salonu Üyelik Sistemi"), else the words before 'sistemi / uygulaması' in the first part of
    the text ("... ders rezervasyon sistemi" -> "Ders Rezervasyon Sistemi"). None when it names none."""
    lines = [line.strip(" #*-•\t") for line in text.splitlines() if line.strip()][:25]
    for line in lines:
        if "  " in line and not re.search(r"\S \S", line):
            line = re.sub(r"\s+", " ", line)  # PDF text puts two spaces between all words of a line
        for part in re.split(r"\s+[-–—:|]\s+|:\s+|\s{2,}", line):
            part = re.sub(r"\s*\([A-Z0-9]{2,8}\)$", "", part.strip())  # "... System (SLMS)"
            # a heading, not a sentence: short and not ending like one
            if ((_TITLE_LINE.search(part) or _TITLE_LINE_EN.search(part)) and 2 <= len(part.split()) <= 6
                    and len(part) <= limit and not part.endswith((".", "!", "?", ","))):
                return part
    lowered = text[:3000].replace("I", "ı").replace("İ", "i").lower()
    for match in _APP_PHRASE.finditer(lowered):
        words = match.group(0).split()
        while words and words[0] in _FILLER:
            words = words[1:]
        if len(words) >= 2:
            return _tr_title(words)[:limit]
    return None


def requirement_title(note: str, documents: Sequence[DocumentText], limit: int = 60) -> str:
    """Run / project name (page title, zip name): the app name the attached brief gives, else the typed
    note's words, else the document's file name."""
    readable = [doc for doc in documents if doc.ok]
    for doc in readable:
        name = document_app_name(doc.text, limit)
        if name:
            return name
    if len(str(note or "").strip().splitlines()) >= 3:
        # 11 Dec: a brief pasted into the box (not attached) names the app the same way a document does
        name = document_app_name(note, limit)
        if name:
            return name
    words = " ".join(clean_text(note).split())
    if words:
        return words[:limit]
    for doc in readable:
        stem = re.sub(r"[_\-.]+", " ", Path(doc.name).stem)
        return " ".join(stem.split())[:limit] or "Generated Software System"
    return "Generated Software System"

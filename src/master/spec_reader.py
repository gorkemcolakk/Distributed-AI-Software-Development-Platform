"""
S5 (Eren Görkem Çolak, 11 Dec): read what a written specification states, so the Master builds that and
nothing else.

The instructor's sample brief (a 9-page SRS for a two-page library app) showed the gap: the planner read it
almost right (no login, three endpoints, the business rules), but the Master's contract completion then
added sign-up / log-in, author and year fields, borrowing and returning (words from the brief's "Out of
Scope" section), delete and edit, and dropped the /api prefix. A short typed request ("kütüphane sistemi
istiyorum") needs that completion; a document that states the API does not.

This module is deterministic (no model call). From the requirement text it reads:

- the endpoints the document names ("POST /api/books", "GET /api/books?search=<text>"), each with the text
  around it (its request body, status codes, response example), the success status (201), the request
  fields and a list envelope ({"count": 2, "books": [...]});
- the error body key the document uses ({"error": "Book name cannot be empty."});
- whether it says there is no login ("No authentication is required", "giriş yapmadan");
- the text without its out-of-scope parts, so "Borrowing, returning ... are not part of this version" does
  not add borrowing;
- the language (en / tr), so the page speaks the document's language.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
# 'POST /api/books', 'GET /api/books?search=<text>', 'DELETE /books/{id}', 'PUT /books/:id'
_ENDPOINT = re.compile(r"(?<![A-Za-z])(GET|POST|PUT|PATCH|DELETE)\s+(/[A-Za-z0-9_\-./{}:<>]*)(\?[^\s;,]*)?")
# A numbered heading inside flattened text: '5.2 Search books', '6. Non-Functional Requirements'
_HEADING = re.compile(r"(?:(?<=\s)|^)\d{1,2}(?:\.\d{1,2})*\.?\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]")
_SNIPPET_MAX = 900
# 17 Dec: a section that explains its filters before its example answer ran past 900 characters and lost the
# {"count", "bugs"} envelope; the snippet may run on to the next heading up to this length
_SECTION_MAX = 1500
_SUCCESS = re.compile(r"\b(20[0-4])\b")
_ERROR_CODES = re.compile(r"\b(4\d\d)\b")
_ERROR_KEY = re.compile(r"\{\s*\"(error|message|detail|msg)\"\s*:\s*\"")

_FOLD = str.maketrans({"ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g", "ü": "u", "Ü": "u",
                       "ö": "o", "Ö": "o", "ç": "c", "Ç": "c", "â": "a", "Â": "a", "î": "i", "û": "u"})


def fold(text: Any) -> str:
    return str(text or "").translate(_FOLD).lower()


def flatten(text: Any) -> str:
    """One line, single spaces (PDF text breaks lines and doubles spaces between words)."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


# ------------------------------------------------------------------ no login
_NO_AUTH = re.compile(
    r"\b(?:"
    r"no (?:user )?(?:authentication|login|logins|log-?in|sign-?in|user accounts?|accounts?)"
    r"|no user roles or logins?"
    r"|(?:authentication|login|log-?in|sign-?in) (?:is|are) not (?:required|needed)"
    r"|(?:does|do|shall|will) not (?:require|need) (?:a |any )?(?:authentication|login|log-?in|account)"
    r"|without (?:an? )?(?:authentication|login|logging in|log-?in|signing in|sign-?in|account)"
    r"|anyone can use"
    r"|giris (?:ekrani |sistemi |islemi )?(?:olmasin|istemiyorum|istenmesin|istenmiyor|bulunmasin|bulunmayacak)"
    r"|(?:uyelik|oturum|login|kullanici girisi|kayit|hesap)(?: sistemi)? (?:olmasin|istemiyorum|istenmesin)"
    r"|giris (?:yok|gerekmez|gerekmiyor|olmayacak|istemez|yapilmaz|zorunlu degil)"
    r"|giris yapmadan|giris olmadan|kayit olmadan|uye olmadan|oturum acmadan|login olmadan|giris yapmasina gerek"
    r"|kullanici girisi (?:yok|olmayacak|gerekmez|gerekmiyor|istenmiyor)"
    r"|(?:uyelik|oturum acma|login|kullanici hesabi|hesap) (?:yok|olmayacak|gerekmez|istenmiyor)"
    r")\b")
_AUTH_WORDS = re.compile(r"\b(?:login|log in|logins|sign ?in|sign ?up|register\w*|authentication|user accounts?"
                         r"|giris\w*|oturum\w*|kayit ol\w*|uye ol\w*|uyelik\w*)\b")


# ------------------------------------------------------------------ out of scope
_SCOPE_HEADING = re.compile(r"(?im)^[ \t#*]*(?:\d{1,2}(?:\.\d{1,2})*\.?\s+)?(?:out of scope|not in scope|non-?goals?"
                            r"|exclusions?|kapsam d[iı][sş][iı]|kapsam d[iı][sş][iı]nda(?:ki)?(?: [^\n]{0,30})?"
                            r"|kapsamda olmayan(?:lar)?)\s*[:*_ \t]*$")
_SCOPE_SENTENCE = re.compile(r"[^.!?\n]*(?:out of scope|not part of (?:this|the)|not included|are excluded|is excluded"
                             r"|kapsam[iı]nda de[gğ]il|kapsam d[iı][sş][iı]|dahil de[gğ]il)[^.!?\n]*[.!?]?",
                             re.IGNORECASE)


# a heading without a number or "#" that can follow the out-of-scope list
_NEXT_HEADING = re.compile(r"(?i)^\W*(?:acceptance criteria|api(?: \w+)?|endpoints?|(?:functional |non-?functional |business )?(?:requirements|rules)"
                           r"|validation(?: rules)?|data model|database|examples?|test(?:s|ing| cases| scenarios)|deliverables|notes|errors?"
                           r"|user interface|kabul kriterleri|kabul [\u00f6o]l[\u00e7c][\u00fcu]tleri|(?:i[\u015fs] )?kurallar[\u0131i]?|gereksinimler|veri modeli|veritaban[\u0131i]"
                           r"|u[\u00e7c] noktalar[\u0131i]?|do[\u011fg]rulama(?: kurallar[\u0131i])?|hatalar|aray[\u00fcu]z|notlar|testler|teslim(?: edilecekler)?)\W*$")


def _split_scope(text: str) -> Tuple[str, str]:
    """(kept, dropped): the requirement without its out-of-scope section and sentences, and those parts."""
    text = str(text or "")
    kept, dropped, skipping = [], [], False
    number, listed = None, 0  # the section's own number; how many points of a "1. 2. 3." list were read
    for line in text.split("\n"):
        squeezed = re.sub(r"\s+", " ", line).strip()
        if _SCOPE_HEADING.match(squeezed):
            skipping, listed = True, 0
            own = re.match(r"^\W*(\d{1,2})", squeezed)
            number = int(own.group(1)) if own else None
            continue
        if skipping:
            # the section ends at the next heading ('9. Suggested ...', '## Acceptance criteria') or the end marker;
            # "1. Payments  2. E-mails" below it is its own list (12 Dec)
            point = re.match(r"^(\d{1,2})[.)]\s+\S", squeezed)
            in_list = bool(point) and int(point.group(1)) == listed + 1 and int(point.group(1)) != (number or -1) + 1
            if in_list:
                listed += 1
            if (point and not in_list) or re.match(r"^(?:---|#{1,6}\s*\S|\*\*[^*]+\*\*:?$)", squeezed) or _NEXT_HEADING.match(squeezed):
                skipping = False
            else:
                dropped.append(line)
                continue
        kept.append(line)
    joined = "\n".join(kept)
    dropped += [m.group(0) for m in _SCOPE_SENTENCE.finditer(joined)]
    return _SCOPE_SENTENCE.sub(" ", joined), "\n".join(dropped)


def scope_text(text: str) -> str:
    """The requirement without its out-of-scope section and sentences ('Editing or deleting books' in an
    'Out of Scope' list must not add a delete endpoint)."""
    return _split_scope(text)[0]


def dropped_text(text: str) -> str:
    """Only the out-of-scope part."""
    return _split_scope(text)[1]


# 12 Dec: a specification that describes sign-in without naming its addresses still needs it
_SPEC_AUTH = re.compile(r"\b(?:log ?in|logs in|logged in|sign ?in|signs in|sign ?up|password|authenticat\w*|user accounts?"
                        r"|giris yap\w*|kayit ol\w*|uye ol\w*|oturum ac\w*|parola\w*|sifre\w*)\b")


def describes_sign_in(text: str) -> bool:
    return not says_no_auth(text) and bool(_SPEC_AUTH.search(fold(flatten(scope_text(text)))))


def says_no_auth(text: str) -> bool:
    """The requirement states there is no sign-in (in a sentence or in its out-of-scope part)."""
    if _NO_AUTH.search(fold(flatten(text))):
        return True
    return bool(_AUTH_WORDS.search(fold(flatten(_split_scope(text)[1]))))


# 11 Dec ("ne isteniyorsa onu yapsın"): sign-in is added only when the requirement asks for it, talks about
# each person's own records, or has an action that must know who did it (borrowing, booking, ordering,
# joining, reviewing). "Yapılacaklar listesi: görev ekle, sil" is a plain list without accounts.
_WANTS_AUTH = re.compile(
    r"\b(?:"
    r"giris yap\w*|giris ekran\w*|giris sayfa\w*|kullanici girisi|uye girisi|sisteme giris\w*"
    r"|oturum\w*|kayit ol\w*|kaydol\w*|uye\w*|hesab\w*|hesap ac\w*|hesap olustur\w*|sifre\w*|parola\w*"
    r"|login\w*|log in|logs in|sign ?up\w*|sign ?in\w*|signs (?:up|in)|register\w*|registration|accounts?|password\w*"
    r"|members?|membership\w*|authenticat\w*"
    r"|kendi\w*|benim\w*|kisisel\w*|kisiye ozel|her kullanici\w*|kullaniciya ozel|kullanicinin"
    r"|(?:only|sadece|yalniz\w*) (?:the |an? )?(?:admin\w*|yonetici\w*|librarians?|kutuphaneci\w*)|admin\w* (?:can|may|only|kullanici\w*|rol\w*|yetki\w*)"
    r"|user roles?|kullanici rol\w*"
    r"|my|mine|own|personal\w*|each user\w*|per user|every user\w*"
    r"|\w+l[ae]rim(?!iz)\w*"  # gorevlerim, notlarim: the user's own records (not urunlerimiz: "our")
    r"|odunc\w*|borrow\w*|lend\w*|loan\w*|kirala\w*|rent\w*"
    r"|rezervasyon\w*|rezerve\w*|reserv\w*|randevu\w*|appointment\w*|booking\w*"
    r"|siparis\w*|orders|ordering|place\w* (?:an? )?orders?|sepet\w*|shopping cart"
    r"|katil\w*|join\w*|attend\w*|enrol\w*|abone ol\w*|subscri\w*"
    r"|yorum\w*|degerlendir\w*|puan ver\w*|puanla\w*|review\w*|comment\w*|rating\w*"
    r")\b")
_NOT_AUTH = re.compile(r"\bhesap makine\w*|\bhesapla\w*")  # "hesap makinesi" is a calculator, not an account


def wants_auth(text: str) -> bool:
    """The requirement needs signed-in users (see _WANTS_AUTH); an explicit 'no login' always wins."""
    if says_no_auth(text):
        return False
    folded = _NOT_AUTH.sub(" ", fold(flatten(scope_text(text))))
    return bool(_WANTS_AUTH.search(folded))


# ------------------------------------------------------------------ language
_TR_WORDS = re.compile(r"\b(?:ve|bir|icin|ile|olarak|olmali|kullanici|uygulama|sistem\w*|istiyorum|gibi|veya|her"
                       r"|ekle\w*|listele\w*|sayfa\w*|giris|kayit)\b")
_EN_WORDS = re.compile(r"\b(?:the|and|shall|should|must|user|users|page|with|for|when|book|system|of|is|are)\b")


def language(text: str) -> str:
    """'tr' or 'en': the language the requirement is written in (Turkish letters decide a tie)."""
    raw = str(text or "")
    letters = sum(ch.isalpha() for ch in raw) or 1
    turkish_letters = sum(raw.count(ch) for ch in "ışğİŞĞıçöüÇÖÜ")
    folded = fold(raw)
    tr, en = len(_TR_WORDS.findall(folded)), len(_EN_WORDS.findall(raw.lower()))
    if turkish_letters / letters > 0.004 or tr > en:
        return "tr"
    return "en" if en >= 3 or (en >= 1 and not turkish_letters and not tr) else "tr"


# ------------------------------------------------------------------ endpoints
_M = r"(GET|POST|PUT|PATCH|DELETE)"
# 12 Dec: other ways documents write an endpoint, rewritten to "POST /api/books"
_WRITINGS = (
    # POST http://localhost:8000/api/books
    (re.compile(rf"(?<![A-Za-z]){_M}([\s|`*:\"'\])]{{1,12}})https?://[^/\s`|]+(?=/)"), r"\1 "),
    # Method: POST   Endpoint: /api/books
    (re.compile(rf"(?<![A-Za-z]){_M}[\s|`*,;]{{1,6}}(?:[Ee]ndpoint|URL|[Uu]rl|[Pp]ath|[Rr]oute|[Aa]dres|[Uu]\u00e7)[\s`*]*:[\s`*]*(?=/)"), r"\1 "),
    # | POST | /api/books |   **POST** `/api/books`   POST: /api/books
    (re.compile(rf"(?<![A-Za-z]){_M}[\s|`*:\"'\]]{{2,12}}(?=/[A-Za-z0-9_{{:<])"), r"\1 "),
    # | /api/books | POST |    Endpoint: /api/books  Method: POST    /api/books (POST)
    (re.compile(rf"`?(?<![\w/.<])(/[A-Za-z0-9_\-./{{}}:<>]*[A-Za-z0-9}}>])`?\s*(?:\|[\s`*]*|\(\s*|[,;]?\s*(?:HTTP )?(?:[Mm]ethod|[Mm]etot|[Mm]etod|[Yy]\u00f6ntem)\s*:\s*){_M}\b[\s`*)]*"), r" \2 \1 "),
)
_BASE_PATH = re.compile(r"(?i)\b(?:base (?:url|path|uri)|api (?:root|prefix)|prefix|temel (?:url|adres|yol)|k[o\u00f6]k (?:adres|url)|[o\u00f6]n ?ek)"
                        r"\W{0,8}(?:is |olarak )?`?(?:https?://[^/\s`]+)?(/[A-Za-z][\w/.\-]*)")
_UNDER_PATH = re.compile(r"(?i)\b(?:endpoints?|routes?|paths?|urls?|apis?|u\u00e7lar\w*|adresler\w*)\s+(?:(?:are|is|must|should|shall|be|live|start|starts|begin|begins|served|available|prefixed)\s+){1,4}"
                         r"(?:under|with|at|by)\s+`?(/[A-Za-z][\w/.\-]*)"
                         r"|\b(?:u\u00e7lar\w*|adresler\w*)\s+`?(/[A-Za-z][\w/\-]*)`?['\u2019]?\s*(?:ile|alt\u0131nda|\w{0,3} alt\u0131nda)")


_YAML_PATH = re.compile(r"^(\s*)[\"']?(/[^\s:\"']*(?:\{[^}]*\}[^\s:\"']*)*)[\"']?\s*:\s*$")
_YAML_METHOD = re.compile(r"^(\s*)(get|post|put|patch|delete)\s*:\s*$")


def from_openapi(text: str) -> str:
    """12 Dec: an OpenAPI / Swagger file ("/api/contacts:" with "get:" and "post:" under it) as "GET /api/contacts"."""
    if not re.search(r"(?m)^\s*[\"']?/[^\s]*[\"']?\s*:\s*$", str(text or "")):
        return str(text or "")
    out, path = [], None
    for line in str(text).split("\n"):
        at = _YAML_PATH.match(line)
        if at:
            path = (len(at.group(1)), at.group(2))
            continue
        verb = _YAML_METHOD.match(line)
        if verb and path and len(verb.group(1)) > path[0]:
            out.append(f"{verb.group(1)}{verb.group(2).upper()} {path[1]}")
            continue
        out.append(re.sub(r"\b(example|value)\s*:\s*(?=\{)", "Request body: ", line) if path else line)
    return "\n".join(out)


_CURL = re.compile(r"\bcurl\b((?:[^\n\\`]|\\\r?\n|\\.|`(?!``))*)")


def from_curl(text: str) -> str:
    """12 Dec: "curl -X POST http://localhost:8000/api/contacts -d '{...}'" as "POST /api/contacts Request body: {...}"."""
    def plain(match):
        command = re.sub(r"\\\r?\n", " ", match.group(1))
        data = re.search(r"(?:-d|--data(?:-raw|-binary)?|--json)[ =]*(?:'([^']*)'|\"((?:[^\"\\]|\\.)*)\")", command)
        body = (data.group(1) if data.group(1) is not None else data.group(2).replace('\\"', '"')) if data else ""
        rest = command.replace(data.group(0), " ") if data else command
        url = re.search(r"(?:https?://[^/\s'\"]+|(?<=[\s'\"])(?:localhost|127\.0\.0\.1)(?::\d+)?)(/[^\s'\"]*)", rest)
        if not url:
            return match.group(0)
        verb = re.search(r"(?:-X|--request)[ =]*['\"]?(GET|POST|PUT|PATCH|DELETE)\b", rest)
        return (f"\n{verb.group(1) if verb else 'POST' if data else 'GET'} {url.group(1)}"
                + (f" Request body: {body}" if body else "") + "\n")

    return _CURL.sub(plain, text) if re.search(r"\bcurl\b", str(text or "")) else str(text or "")


def _sample_ids(paths: List[str]) -> Dict[str, str]:
    """12 Dec: {"/api/tickets/99": "/api/tickets/{id}"}: an example address with a real id in it. The name comes from
    the same address elsewhere in the document, else it is {id}."""
    known = [p.split("/") for p in paths if "{" in p]
    out = {}
    for path in paths:
        segs = path.split("/")
        at = [i for i, s in enumerate(segs) if i > 1 and re.fullmatch(r"\d{1,9}", s) and not segs[i - 1].startswith("{")]
        if not at:
            continue
        same = next((k for k in known if len(k) == len(segs) and all(
            (i in at and k[i].startswith("{")) or k[i].lower() == segs[i].lower() for i in range(len(segs)))), None)
        for i in at:
            stem = segs[i - 1].lower()
            segs[i] = same[i] if same else "{id}" if i == at[0] else "{%s_id}" % (stem[:-1] if stem.endswith("s") else stem)
        out[path] = "/".join(segs)
    return out


def same_writing(flat: str) -> str:
    """Endpoints in tables, code marks, "Method: / Path:" lines or full URLs as plain "POST /api/books"."""
    for pattern, new in _WRITINGS:
        flat = pattern.sub(new, flat)
    return flat


def base_path(flat: str) -> str:
    """'/api/v1' when the document gives its paths relative to a base URL, else ''."""
    m = _BASE_PATH.search(flat) or _UNDER_PATH.search(flat)
    path = next((g for g in m.groups() if g), "") if m else ""
    return path.rstrip("/.,")


def _norm_path(path: str) -> str:
    path = path.rstrip(".,;:)]")
    parts = []
    for seg in path.split("/"):
        if not seg:
            continue
        if seg.startswith(":"):
            seg = "{" + seg[1:] + "}"
        elif seg.startswith("<") and seg.endswith(">"):
            seg = "{" + seg[1:-1] + "}"
        parts.append(seg)
    return "/" + "/".join(parts)


def _balanced(text: str, start: int) -> Optional[str]:
    """The {...} block that starts at text[start] (braces counted, strings not parsed)."""
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    for i in range(start, min(len(text), start + 3000)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _json_keys(block: Optional[str]) -> List[str]:
    """Top-level keys of a JSON-like block (examples in documents are not always valid JSON)."""
    if not block:
        return []
    try:
        data = json.loads(block)
        if isinstance(data, dict):
            return [str(k) for k in data]
    except (ValueError, TypeError):
        pass
    keys, depth, i = [], 0, 0
    while i < len(block):
        ch = block[i]
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        elif ch == '"' and depth == 1:
            end = block.find('"', i + 1)
            if end < 0:
                break
            after = block[end + 1:end + 4].lstrip()
            if after.startswith(":"):
                keys.append(block[i + 1:end])
            i = end
        i += 1
    return list(dict.fromkeys(keys))


def _item_keys(block: Optional[str], list_key: str) -> List[str]:
    """Keys of the first object inside the list `list_key` of a response example."""
    if not block:
        return []
    m = re.search(r"\"" + re.escape(list_key) + r"\"\s*:\s*\[\s*\{", block)
    if not m:
        return []
    return _json_keys(_balanced(block, m.end() - 1))


def _parsed(block: Optional[str]) -> Any:
    """The example as data; the small things documents get wrong ("...", trailing commas) are repaired."""
    if not block:
        return None
    for text in (block, re.sub(r",\s*([}\]])", r"\1", re.sub(r",?\s*(?:\.\.\.|\u2026)\s*", " ", block))):
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            continue
    return None


def _scalars(value: Any) -> bool:
    """["hot", "easy"]: a field that holds several values, not a list of records."""
    return isinstance(value, list) and bool(value) and not any(isinstance(v, (dict, list)) for v in value)


def value_types(data: Any) -> Dict[str, str]:
    """{"rating": "integer", "price": "real", "done": "boolean"} from an example record."""
    if isinstance(data, list):
        data = next((x for x in data if isinstance(x, dict)), None)
    out: Dict[str, str] = {}
    for key, value in (data.items() if isinstance(data, dict) else ()):
        kind = ("boolean" if isinstance(value, bool) else "integer" if isinstance(value, int) else
                "real" if isinstance(value, float) else "text" if isinstance(value, str) else
                "list" if _scalars(value) else None)
        if kind:
            out[str(key)] = kind
    return out


def _wrapper(data: Any) -> Optional[Dict[str, Any]]:
    """{"key": "data", "extra": {"success": true}} for a record inside another object, e.g.
    {"success": true, "data": {"id": 1, "title": "Dune"}}."""
    if not isinstance(data, dict) or "id" in data:
        return None
    inner = [k for k, v in data.items() if isinstance(v, dict) and len(v) >= 2]
    others = {k: v for k, v in data.items() if not isinstance(v, (dict, list))}
    if any("token" in k.lower() for k in others):
        return None  # a log-in answer with the user inside it: {"access_token": "...", "user": {...}}
    if len(inner) != 1 or len(inner) + len(others) != len(data):
        return None
    return {"key": inner[0], "extra": others}


def _statistics(data: Any, method: str, path: str) -> List[str]:
    """Keys of a summary answer ({"total": 3, "done": 1}): numbers only, no id, not one record's address."""
    if method != "GET" or path.rstrip("/").endswith("}") or not isinstance(data, dict) or not data or "id" in data:
        return []
    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    # {"total": 250.5, "by_category": {"food": 100.0}}: numbers, or numbers per group
    fine = all(number(v) or (isinstance(v, dict) and v and all(number(x) for x in v.values())) for v in data.values())
    return [str(k) for k in data] if fine and any(number(v) or len(data) == 1 or str(k).lower().startswith("by")
                                                  for k, v in data.items()) else []


def _groups(data: Any, method: str) -> Optional[Dict[str, Any]]:
    """{"by": "category", "numbers": {"total": "sum"}} for GET /expenses/summary -> [{"category": "food", "total": 250.5}]."""
    if method != "GET" or not isinstance(data, list) or not data or not all(isinstance(x, dict) for x in data):
        return None
    row = data[0]
    if any(re.search(r"(?i)(?:^|_)id$|Id$", str(k)) for k in row):
        return None
    words = [k for k, v in row.items() if isinstance(v, str)]
    numbers = [k for k, v in row.items() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if len(words) != 1 or not 1 <= len(numbers) <= 3 or len(words) + len(numbers) != len(row):
        return None
    if not any(re.search(r"(?i)total|sum|count|average|avg|toplam|adet|say[i\u0131]|ortalama|number", k) for k in numbers):
        return None
    return {"by": words[0], "numbers": {k: "average" if re.search(r"(?i)average|avg|ortalama", k) else
                                        "sum" if isinstance(row[k], float) or not re.search(
                                            r"(?i)count|adet|say[i\u0131]|number", k) and len(numbers) > 1 or re.search(
                                            r"(?i)amount|sum|tutar", k) else "count" for k in numbers}}


_COUNT_KEYS = ("count", "total", "total_count", "totalcount", "size", "length", "n", "adet", "toplam", "sayi", "say\u0131")


def _envelope(block: Optional[str]) -> Optional[Dict[str, str]]:
    """{"list": "books", "count": "count"} for a response like {"count": 2, "books": [ ... ]}."""
    if not block:
        return None
    m = re.search(r"\"(\w+)\"\s*:\s*\[", block)
    if not m or block.strip().startswith("["):
        return None
    env: Dict[str, Any] = {"list": m.group(1)}
    data = _parsed(block)
    if isinstance(data, dict) and "id" in data and _scalars(data.get(env["list"])):
        return None  # one record with a list field: {"id": 1, "name": "Soup", "tags": ["hot", "easy"]}
    if isinstance(data, dict) and isinstance(data.get(env["list"]), list):
        rows = [r for r in data[env["list"]] if isinstance(r, dict)]
        for key, value in data.items():
            if key == env["list"] or isinstance(value, (dict, list)):
                continue
            if isinstance(value, (bool, str)) or value is None:
                env.setdefault("extra", {})[key] = value  # {"success": true, "data": [...]}
                continue
            summed = next((f for f in (rows[0] if rows else {}) if f != "id" and all(
                isinstance(r.get(f), (int, float)) and not isinstance(r.get(f), bool) for r in rows)
                and abs(sum(r[f] for r in rows) - value) < 1e-6), None)
            if key.lower() in ("page", "limit", "page_size", "per_page", "offset"):
                env.setdefault("echo", []).append(key)
            elif summed and (isinstance(value, float) or value != len(rows) or f"total_{summed}" == key):
                env.setdefault("sums", {})[key] = summed  # {"expenses": [...], "total": 12.5}
            elif "count" not in env:
                env["count"] = key
        return env
    c = re.search(r"\"(count|total|total_count|size|length|n|adet|toplam|sayi|say\u0131)\"\s*:\s*\d", block)
    if c:
        env["count"] = c.group(1)
    return env


def _snippet_bounds(flat: str, start: int, mentions: List[int]) -> Tuple[int, int]:
    """From the heading just before the mention (if close) to the next mention / heading."""
    head = start
    for h in _HEADING.finditer(flat, max(0, start - 80), start):
        head = h.start()
    end = min(len(flat), start + _SECTION_MAX)
    for m in mentions:
        if m > start:
            end = min(end, m)
            break
    # 17 Dec (bug reporting spec): '"description": "1. Open the login page. 2. Enter..."' inside the request
    # example looked like the heading "1. Open" and cut the snippet before the body, the 201 and the response.
    # A numbered line inside an open {...} is part of the example, not a heading.
    for nxt in _HEADING.finditer(flat, start + 5):
        between = flat[start:nxt.start()]
        if between.count("{") > between.count("}"):
            continue
        end = min(end, nxt.start())
        break
    return head, end


# a success body with only these keys says "done"; it is not a record
MESSAGE_KEYS = {"message", "msg", "detail", "status", "success", "ok", "result", "mesaj", "durum", "sonuc"}


def _plain_dict(block: Optional[str]) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(block or "")
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) and all(isinstance(v, (str, int, float, bool)) for v in data.values()) else None


# 12 Dec: 'Returns {"token": "..."}': the words that announce an answer
_RETURNS = r"\b(?:returns?|returning|responds?(?: with)?|answers?(?: with)?|replies(?: with)?|gives(?: back)?|d[\u00f6o]ner|d[\u00f6o]nd[\u00fcu]r\w*)\b"


def _response_block(snippet: str) -> Optional[str]:
    """The response example: the first {...} after 'Response' / 'Saved 201' / '200 OK', else None."""
    for marker in re.finditer(rf"(?i)response|yan[\u0131i]t|\b20[0-4]\b|{_RETURNS}(?=[^{{}}.]{{0,40}}\{{)", snippet):
        brace = snippet.find("{", marker.end())
        if brace >= 0:
            block = _balanced(snippet, brace)
            # a body after a 4xx is an error example, never the success response
            between = snippet[marker.end():brace]
            if block and not _ERROR_CODES.search(between) and not re.match(r"\{\s*\"(?:error|hata|detail)\"", block):
                return block
    return None


def _request_block(snippet: str) -> Optional[str]:
    """The request body example: the first {...} before any response marker."""
    # "400 Bad Request { "error": ... }" is an error example, not the request body
    m = re.search(r"(?i)(?<!bad )\b(?:request(?: body)?|istek(?: g[\u00f6o]vdesi)?|g[\u00f6o]vde(?:si)?)\s*:?\s*(?:json\s*)?\{", snippet)
    if m:
        return _balanced(snippet, m.end() - 1)
    stop = re.search(rf"(?i)\bcase\b|\bstatus\b|response|\bdurum\b|yan[\u0131i]t|\b[245]\d\d\b|{_RETURNS}(?=[^{{}}.]{{0,40}}\{{)", snippet)
    brace = snippet.find("{")
    if brace >= 0 and (stop is None or brace < stop.start()):
        return _balanced(snippet, brace)
    return None


_BODY_WORDS = r"(?:with|takes?|accepts?|expects?|receives?|sends?|containing|request|body|json|payload|fields?|parameters?|alanlar\w*|g[\u00f6o]vde\w*|istek)"
_NOT_FIELDS = {"required", "optional", "json", "none", "public", "protected", "admin", "create", "creates", "list", "lists", "add",
               "adds", "update", "updates", "delete", "deletes", "auth", "new", "single", "id", "zorunlu", "opsiyonel", "ekle", "ekler",
               "guncelle", "guncelleme", "ekleme", "silme", "sil", "yeni", "a", "an", "the", "and", "or", "ve", "optionally", "success", "error", "errors", "response", "returns"}


def _named_body(text: str) -> List[str]:
    """12 Dec: "POST /notes (title, body) creates a note" / "POST /notes with title and body": the body in words."""
    head = re.split(r"(?<=[a-z)])\.(?:\s|$)", text, maxsplit=1)[0]
    m = (re.match(rf"^[\s`*:,\-\u2013\u2014]*(?:{_BODY_WORDS}\s*:?\s*){{0,3}}[(\[]([^()\[\]{{}}]{{3,160}}(?:\([^()]*\)[^()\[\]{{}}]*)*)[)\]]", head, re.IGNORECASE)
         or re.search(rf"(?i)\b{_BODY_WORDS}\s*:?\s*\(([^(){{}}]{{3,160}})\)", head)
         or re.search(rf"(?i)\b{_BODY_WORDS}\s*:?\s+(?:an? |the )?((?:`?\w+`?(?:\s*\([^()]*\))?\s*,\s*)*`?\w+`?(?:\s*\([^()]*\))?\s*,?\s+(?:and|ve)\s+(?:an? |the )?`?\w+`?)", head)
         or re.search(rf"(?i)\b{_BODY_WORDS}\s*:\s*((?:`?\w+`?(?:\s*\([^()]*\))?\s*,\s*)+`?\w+`?)", head))
    m = m or re.match(r"^[^(){}]{0,80}\(([^(){}]{3,160})\)", head)  # "POST /books - add a book (title, author)"
    if not m:
        return []
    names = []
    for part in re.split(r",|;|\b(?:and|ve)\b(?![^()]*\))", re.sub(r"\([^()]*\)", " ", m.group(1))):
        item = re.fullmatch(r"\s*(?:an? |the )?[`\"']?([A-Za-z\u00c7\u011e\u0130\u00d6\u015e\u00dc\u00e7\u011f\u0131\u00f6\u015f\u00fc][\w]*)[`\"'*?]*\s*(?::\s*\w+|required|optional)?\s*", part)
        if not item or item.group(1).lower() in _NOT_FIELDS:
            return []
        names.append(re.sub(r"\W", "_", item.group(1).translate(_FOLD)))
    if len(names) == 1 and names[0].lower() not in ("title", "name", "text", "content", "message", "task", "note", "ad", "baslik", "metin", "isim"):
        return []
    return names[:12]


def _query_names(query: Optional[str]) -> List[str]:
    if not query:
        return []
    return [p.split("=", 1)[0] for p in query.lstrip("?").split("&") if p.split("=", 1)[0]]


def _stated_filters(text: str) -> List[str]:
    """12 Dec: "filter with ?genre= and ?min_price=" or "Query parameters: search, page" in the description."""
    names = re.findall(r"[?&]([A-Za-z_]\w*)=", text) + re.findall(r"(?<![\w/])\?([A-Za-z_]\w*)\b", text)
    for part in re.findall(r"(?i)\b(?:query (?:string )?param\w*|sorgu parametre\w*)\s*:\s*([^.;{\n]{2,120})", text):
        for item in re.split(r",|\band\b|\bve\b|&", re.sub(r"\([^)]*\)", " ", part)):
            word = re.match(r"\s*[`\"']?([A-Za-z_]\w*)", item)
            if word and word.group(1).lower() not in ("none", "no", "yok", "optional", "required", "string", "integer"):
                names.append(word.group(1))
            else:
                break
    return list(dict.fromkeys(names))[:8]


def _is_noise(path: str) -> bool:
    # file names and versions read as paths ('POST /api/books.md'?) are not endpoints
    return bool(re.search(r"\.(?:md|pdf|docx?|txt|html?|js|css|py)$", path, re.IGNORECASE))


# 12 Dec: "GET /books  Authentication: not required" in an app with sign-in: anybody may read this list
_PUBLIC = re.compile(r"\b(?:auth\w*(?: required| needed)?\s*[:|]\s*(?:no\b|none|false|public|not (?:required|needed))"
                     r"|auth\w* (?:is )?not (?:required|needed)|no (?:auth\w*|log ?in|token) (?:is )?(?:required|needed)"
                     r"|without (?:logging in|signing in|log ?in|a token|auth\w*)|public endpoint|publicly available"
                     r"|giris (?:gerekmez|gerektirmez|gerekli degil|zorunlu degil)|giris yapmadan|herkese acik|token gerekmez"
                     r"|(?:is|are) public|(?:anyone|anybody|everyone|everybody) (?:can|may) (?:see|view|list|read)|herkes (?:gorebil\w*|okuyabil\w*|listeleyebil\w*))"
                     r"|[(\[](?:public|no auth|herkes)[)\]]")


_LIST_ANSWER = re.compile(r"(?i)(?:\bresponse\b|yan[\u0131i]t|\b200\b)[^{}\[\]]{0,60}\[\s*\{")


def read_endpoints(text: str) -> List[Dict[str, Any]]:
    """The endpoints the requirement names, in document order, each once, with what the text around its
    richest mention says about it."""
    flat = same_writing(flatten(from_curl(from_openapi(text))).replace("\u201c", '"').replace("\u201d", '"'))
    base = base_path(flat)
    found = [(m.start(), m.group(1), _norm_path(m.group(2)), m.group(3)) for m in _ENDPOINT.finditer(flat)]
    found = [f for f in found if f[2] != "/" and not _is_noise(f[2])]
    if base and not any(f[2].lower().startswith(base.lower() + "/") for f in found):
        found = [(pos, method, base + path, query) for pos, method, path, query in found]
    samples = _sample_ids([f[2] for f in found])
    found = [(pos, method, samples.get(path, path), query) for pos, method, path, query in found]
    mentions = [f[0] for f in found]
    others: Dict[Tuple[str, str], List[str]] = {}  # what the other mentions of the same endpoint say
    by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    order: List[Tuple[str, str]] = []
    for pos, method, path, query in found:
        key = (method, path.lower())
        head, end = _snippet_bounds(flat, pos, mentions)
        snippet = flat[head:end].strip()
        score = snippet.count("{") * 3 + len(_SUCCESS.findall(snippet)) + len(_ERROR_CODES.findall(snippet)) \
            + (2 if query else 0)
        prev = by_key.get(key)
        if prev is None:
            order.append(key)
        score = (score, int(bool(_SUCCESS.search(snippet))))
        if prev is None or score > prev["_score"]:
            if prev is not None:
                others.setdefault(key, []).append(prev["snippet"])
            by_key[key] = {"method": method, "path": path, "query": _query_names(query) or (prev or {}).get("query", []),
                           "snippet": snippet, "_score": score}
        else:
            others.setdefault(key, []).append(snippet)
        if prev is not None and query and method == "GET":  # ?page=1&limit=10 here, ?category=office further down
            by_key[key]["query"] = list(dict.fromkeys([*prev["query"], *_query_names(query)]))
    endpoints = []
    last_envelope: Optional[Tuple[Dict[str, str], List[str]]] = None
    for key in order:
        ep = by_key[key]
        snippet = ep.pop("snippet")
        ep.pop("_score")
        # the snippet starts at the mention's heading: only text from the mention on says status / bodies
        at = snippet.find(ep["method"] + " ")
        body_text = snippet[at:] if at >= 0 else snippet
        success = _SUCCESS.findall(body_text)
        ep["status"] = int(success[0]) if success else None
        ep["errors"] = sorted({int(c) for c in _ERROR_CODES.findall(body_text)})
        if ep["method"] == "GET" and not ep["query"] and not ep["path"].endswith("}"):
            ep["query"] = _stated_filters(body_text)
        # the address itself is not part of the body ("PUT /orders/{id}/status { "status": "served" }")
        after = re.sub(rf"^{ep['method']}\s+\S+", "", body_text)
        request = _request_block(after) if ep["method"] in ("POST", "PUT", "PATCH") else None
        ep["request"] = _json_keys(request) if request else list(ep["query"])
        if not ep["request"] and ep["method"] in ("POST", "PUT", "PATCH"):
            ep["request"] = _named_body(after)
        response = _response_block(body_text)
        if response is None and ep["method"] == "GET" and "{" in after:  # "GET /posts - one post { ... }"
            block = _balanced(after, after.find("{"))
            if block and "id" in _json_keys(block) and not _ERROR_CODES.search(after[:after.find("{")]):
                response = block
        answer = _parsed(response)
        wrap = _wrapper(answer)
        if wrap:  # {"success": true, "data": {...}}: the record is the inner object
            ep["wrap"] = wrap
            answer = answer[wrap["key"]]
            response = json.dumps(answer, ensure_ascii=False)
        ep["value_types"] = {**value_types(answer if not isinstance(answer, dict) or "id" in answer else
                                           next((v for v in answer.values() if isinstance(v, list)), answer)),
                             **value_types(_parsed(request))}
        if isinstance(answer, dict) and "id" in answer and ep["method"] == "GET":
            # {"id": 1, "title": "...", "comments": [{...}]}: one record with the records that belong to it
            inside = [k for k, v in answer.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
            if inside:
                ep["children"] = inside
                answer = {k: v for k, v in answer.items() if k not in inside}
                response = json.dumps(answer, ensure_ascii=False)
        statistics = _statistics(answer, ep["method"], ep["path"])
        envelope = None if statistics else _envelope(response)
        same_as_before = envelope is None and ep["method"] == "GET" and bool(re.search(r"(?i)same format", body_text))
        if same_as_before and last_envelope:
            envelope = dict(last_envelope[0])
        fields = _item_keys(response, envelope["list"]) if envelope and response else _json_keys(response)
        if same_as_before and last_envelope and not fields:
            fields = list(last_envelope[1])
        fields = [f for f in fields if f not in [v for v in (envelope or {}).values() if isinstance(v, str)]]
        if _LIST_ANSWER.search(body_text) and not envelope:
            ep["shape"] = "list"  # "200 [ { ... } ]"
        if statistics:
            ep["stats"], fields = statistics, []
            ep["sums"] = [str(k) for k, v in answer.items() if isinstance(v, float)
                          or isinstance(v, dict) and any(isinstance(x, float) for x in v.values())]
        groups = _groups([answer] if isinstance(answer, dict) and _LIST_ANSWER.search(body_text) else answer, ep["method"])
        if groups:
            ep["groups"], ep["stats"], fields = groups, [groups["by"], *groups["numbers"]], []
            ep["value_types"] = {}  # the totals are computed, not columns of the record
            ep.pop("shape", None)
            ep.pop("example", None)
        if fields and not envelope and set(fields) <= MESSAGE_KEYS:  # {"message": "Deleted."}: no data columns
            body = _plain_dict(response)
            if body:
                ep["done_body"] = body
            fields = []
        elif not envelope and _plain_dict(response):
            ep["example"] = _plain_dict(response)  # its state value ("open", "closed") is the document's word
        if isinstance(answer, dict) and any("token" in str(k).lower() for k in answer):
            ep["example"], fields = answer, []
        if envelope:
            ep["envelope"] = envelope
            last_envelope = (envelope, fields)
        ep["response_fields"] = fields
        if ep["method"] == "GET":
            ep.update(_order_and_limit(body_text))
            if _PUBLIC.search(fold(body_text)):
                ep["public"] = True
        messages = error_messages(body_text)
        for more in others.get(key) or []:  # "Scenario: wrong status ... PATCH /tickets/1 ... 400 {...}", one per case
            more = more[max(0, more.find(ep["method"] + " ")):]
            extra = [m for m in error_messages(more) if all(m["message"] != x["message"] for x in messages)]
            if extra:
                messages.extend(extra)
                ep["errors"] = sorted({*ep["errors"], *(m["status"] for m in extra)})
            if ep["status"] is None and _SUCCESS.search(more):
                ep["status"] = int(_SUCCESS.search(more).group(1))
            if ep["method"] in ("POST", "PUT", "PATCH") and _SUCCESS.search(more):
                block = _request_block(re.sub(rf"^{ep['method']}\s+\S+", "", more))
                ep["request"] = list(dict.fromkeys([*ep["request"], *(_json_keys(block) if block else [])]))
        if messages:
            for item in messages:  # "DELETE /books/{id}: 409 This book is on loan."
                if ep["method"] == "DELETE" and item["status"] == 409 and re.search(
                        r"(?i)\b(?:loan|borrowed|rented|in use|booked|has|have|\u00f6d\u00fcn\u00e7\w*|kirada|kullan\u0131mda)\b", item["message"]):
                    item["kind"] = "in_use"
            ep["messages"] = messages
        ep["spec"] = snippet[:_SNIPPET_MAX]
        endpoints.append(ep)
    _spread_messages(endpoints, flat)
    return endpoints


_FIELD_TYPES = (("integer", r"\b(?:integer|int|whole number|tam say\w*)\b"), ("real", r"\b(?:decimal|float|real|double|number|numeric|money|price|ondal\w*|say[i\u0131])\b"),
                ("boolean", r"\b(?:boolean|bool|true/false|yes/no)\b"), ("text", r"\b(?:text|string|varchar|date|email|metin|tarih)\b"))
_FIELD_HEADERS = ("field", "fields", "column", "property", "attribute", "name", "field name", "alan", "alan adi", "sutun", "kolon")


def _typed(words: str) -> Optional[str]:
    folded = fold(words)
    return next((kind for kind, pattern in _FIELD_TYPES if re.search(pattern, folded)), None)


def _field_name(text: str) -> Optional[str]:
    name = re.sub(r"[`*\"']", "", text).strip()
    if re.fullmatch(r"[A-Za-z\u00c7\u011e\u0130\u00d6\u015e\u00dc\u00e7\u011f\u0131\u00f6\u015f\u00fc][\w]*(?: \w+){0,2}", name) and len(name) <= 30:
        snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name) if "_" not in name and not name.isupper() else name
        return re.sub(r"[^a-z0-9_]+", "_", fold(snake)).strip("_") or None
    return None


def declared_fields(text: str, names: List[str]) -> List[Dict[str, str]]:
    """
    The fields a document lists for a record without a JSON example: "Product: id, name (required, max 80
    characters), quantity (integer), category." or a markdown table with a Field column. `names` are the
    record's words ("product", "products").
    """
    out: List[Dict[str, str]] = []

    def add(name: Optional[str], kind: Optional[str]):
        if name and not any(o["name"] == name for o in out):
            out.append({"name": name, "type": kind or ""})

    words = "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True))
    source = scope_text(text)
    for m in re.finditer(rf"(?im)^[\s\-*#\u2022\d.]*\**(?:an? |each |every |the )?(?:{words})\w{{0,3}}\**"
                         rf"(?:\s+(?:record|table|entity|object|fields?|has|have|contains?|includes?|alanlar\w*|tablosu|kayd\w*)){{0,3}}\s*(?::|\bhas\b|\()\s*(.+)$", source):
        listed = re.split(r"\.(?:\s|$)", m.group(1), maxsplit=1)[0]
        parts = re.split(r",\s*(?:and\s+|ve\s+)?(?![^()]*\))|\s+(?:and|ve)\s+(?![^()]*\))", listed.rstrip(") "))
        found = []
        for part in parts:
            head, _, note = part.partition("(")
            name = _field_name(re.sub(r"(?i)^(?:an? |the )", "", head.strip()))
            if name is None or (head.strip()[:1].isupper() and len(head.split()) > 1):
                found = []
                break
            found.append((name, _typed(note)))
        if len(found) >= 2:
            for name, kind in found:
                add(name, kind)
            return out
    heading, columns = "", None
    for line in source.split("\n"):
        if line.count("|") < 2:
            if line.strip():
                heading = fold(line) if columns is None or re.match(r"\s*#|\s*\d", line) or line.rstrip().endswith(":") else heading
            columns = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        folded = [fold(c).strip(" `*") for c in cells]
        if columns is None:
            columns = next((i for i, c in enumerate(folded) if c in _FIELD_HEADERS), -1)
            kinds = next((i for i, c in enumerate(folded) if c in ("type", "tip", "tur", "veri tipi", "data type")), None)
            if kinds is None or not re.search(rf"\b(?:{words})", heading):
                columns = -1
            continue
        if columns < 0 or columns >= len(cells) or re.fullmatch(r"[\s:\-]*", cells[columns]):
            continue
        add(_field_name(cells[columns]), _typed(cells[kinds] if kinds is not None and kinds < len(cells) else ""))
    return out


# "Empty title 400 Bad Request { "error": "Book name cannot be empty." }": each error case with its message
_ERROR_ROW = re.compile(r"([^{}\n|]{0,60}?)\b([45]\d\d)\b(?!\s*(?:char|karakter|letter|harf))(?:(?!\b[1-5]\d\d\b(?!\s*(?:char|karakter|letter|harf)))[^{}\n]){0,90}?(?P<body>\{[^{}]{3,400}\})")
# {"error": "..."} or {"success": false, "message": "..."}: which key carries the message
_MESSAGE_FIRST = ("message", "error", "detail", "msg", "hata", "mesaj", "description")


def _error_body(body: str) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    """(key, message, other flags) of an error example, None when it carries no text."""
    data = _parsed(body)
    if not isinstance(data, dict):
        m = re.search(r"\"(\w+)\"\s*:\s*\"([^\"]{1,200})\"", body)
        data = {m.group(1): m.group(2)} if m else {}
    texts = [k for k, v in data.items() if isinstance(v, str) and v.strip()]
    if not texts:
        return None
    key = next((k for k in _MESSAGE_FIRST if k in texts), texts[0])
    return key, data[key].strip(), {k: v for k, v in data.items() if isinstance(v, (bool, int))}


def _error_rows(text: str):
    """(words before the status, status, key, message, flags) of each error example."""
    for m in _ERROR_ROW.finditer(str(text or "")):
        body = _error_body(m.group("body"))
        if body:
            yield (m.group(1), int(m.group(2)), *body)
_LONG_WORDS = re.compile(r"(?i)\b(\d{1,5})\s*(?:characters?|chars?|karakter\w*)")
_EMPTY_WORDS = re.compile(r"(?i)\b(?:empty|blank|required|missing|bo[sş]\w*|gerekli|zorunlu)\b")
# 12 Dec: 409 cases that are not "the same record again"
_DELETE_REFUSED = re.compile(r"(?i)\b(?:can\W?not|can't|could not|must not|not allowed to)\b.{0,30}\b(?:delet|remov)\w*|\bsilinemez\b|\bsilinemiyor\b|\bsilemezsiniz\b")
_NO_ROOM = re.compile(r"(?i)\b(?:full|sold out|capacity|quota|stock|no (?:seats?|places?|spots?)|kontenjan\w*|kapasite\w*|stok\w*|doldu|dolu|yer (?:yok|kalmad\w*))\b")
_DUPLICATE_WORDS = re.compile(r"(?i)\b(?:already|duplicate|exists|zaten|mevcut|ayn[iı])\b")


_NEWEST = re.compile(r"(?i)\b(?:newest|latest|most recent(?:ly)?|en (?:son|yeni)|son eklenen)\b")
_ALPHABETIC = re.compile(r"(?i)\balphabetic\w*|\balfabe\w*|\b(?:sorted|ordered) by (?:name|title)\b")
_RANKED = re.compile(r"(?i)\b(?:sorted|ordered|sort)\s+by\s+([a-z_]{2,30})\s*\(([^()]{3,120})\)")
# "matched as a case-insensitive 'contains' on the bug name", "name contains", "search in the title"
_SEARCH_ON_NAME = re.compile(r"(?i)\b(?:contains\W{0,3}\s+(?:on|in)\s+the\s+(?:\w+\s+)?(?:name|title)|matched\b[^.]{0,60}\bon the (?:\w+ )?(?:name|title))\b")
_NUMBER_WORDS = {"three": 3, "five": 5, "ten": 10, "\u00fc\u00e7": 3, "be\u015f": 5, "on": 10}
_NUMBER = r"(\d{1,3}|three|five|ten|\u00fc\u00e7|be\u015f|on)"
_LIMIT = re.compile(rf"(?i)\b{_NUMBER}\s+(?:most recent|newest|latest|last)\w*|"
                    rf"\b(?:last|latest|newest|most recent|son|en son|en yeni)(?: eklenen)?\s+{_NUMBER}\b")


def _order_and_limit(text: str) -> Dict[str, Any]:
    """{"order": "newest" | "main", "limit": 3} of a list: "the 3 most recently added", "sorted alphabetically"."""
    words = re.sub(r"\{.*?\}", " ", text)  # not the example records
    out: Dict[str, Any] = {}
    m = _LIMIT.search(words)
    if m:
        n = (m.group(1) or m.group(2)).lower()
        out["limit"] = _NUMBER_WORDS.get(n) or int(n)
    if _ALPHABETIC.search(words):
        out["order"] = "main"
    elif m or _NEWEST.search(words):
        out["order"] = "newest"
    # 17 Dec: "sorted by severity (critical, high, normal, trivial) and then alphabetically by name"
    rank = _RANKED.search(words)
    if rank:
        values = [v.strip().lower() for v in re.split(r",|\bor\b|\band\b", rank.group(2)) if v.strip()]
        if len(values) >= 2 and all(re.fullmatch(r"[a-z_]{1,30}", v) for v in values):
            out["rank"] = {"field": rank.group(1).lower(), "values": values}
    if _SEARCH_ON_NAME.search(words):
        out["search_on"] = "main"
    return out


def error_messages(text: str) -> List[Dict[str, Any]]:
    """
    11 Dec: the document's error cases of one endpoint, each {"status", "case", "message", "kind"}; kind is
    "empty", "too_long" (with "limit") or "duplicate" when the case / message says so. The Master's safety net
    answers with exactly these messages (the instructor's tests compare them).
    """
    out: List[Dict[str, Any]] = []
    for before, status, _key, message, _flags in _error_rows(text):
        # the case is the last few words before the status ("... Empty title 400 Bad Request {...}")
        words = re.sub(r"(?i)\b(?:case|status|response body|response|durum|yan[iı]t)\b", " ", before).split()
        case = " ".join(w for w in words[-6:] if re.search(r"\w", w))
        item: Dict[str, Any] = {"status": status, "case": case, "message": message}
        both = f"{case} {message}"
        short = re.search(r"(?i)\b(?:at least|min\w*|too short|shorter|en az|k[\u0131i]sa)\b", both)
        long = None if short else _LONG_WORDS.search(message) or _LONG_WORDS.search(case)
        if status in (400, 422) and not short and (long or re.search(r"(?i)\btoo long|uzun\b", both)):
            item["kind"] = "too_long"
            if long:
                item["limit"] = int(long.group(1))
        elif status == 404:
            item["kind"] = "not_found"
        elif status in (401, 403):
            pass  # "Authentication required." is about the sign-in, not about an empty field
        elif _DELETE_REFUSED.search(both):
            item["kind"] = "in_use"
        elif status == 409 and _NO_ROOM.search(message):
            item["kind"] = "no_room"
        elif status == 409 or _DUPLICATE_WORDS.search(both):
            item["kind"] = "duplicate"
        elif _EMPTY_WORDS.search(both):
            item["kind"] = "empty"
        if not any(o["status"] == status and o["message"] == message for o in out):
            out.append(item)
    return out


def error_key(text: str) -> Optional[str]:
    """'error' when the document's error bodies look like {"error": "..."}; None when it shows none."""
    flat = flatten(text)
    flat = flat.replace("\u201c", '"').replace("\u201d", '"')
    # "Hata yanıtları { "hata": "..." } biçimindedir": the format itself is stated
    stated = re.findall(r"(?i)\b(?:errors?|error (?:responses?|format|body)|hata\w*(?: yan[\u0131i]t\w*| format\w*| g[\u00f6o]vde\w*)?)\b[^{}.]{0,60}\{\s*\"(\w+)\"\s*:\s*\"[^\"]*\"\s*\}", flat)
    if stated:
        return stated[0]
    # the key of the bodies shown after a 4xx / 5xx status ("hata" in a Turkish document), else the usual names
    keys = [key for _, _, key, _, _ in _error_rows(flat)] or _ERROR_KEY.findall(flat)
    if not keys:
        return None
    return max(set(keys), key=keys.count)


def error_flags(text: str) -> Dict[str, Any]:
    """What every error body carries besides its message: {"success": false}; "status" / "code" equal to the
    HTTP status is written as "$status"."""
    flat = flatten(text).replace("\u201c", '"').replace("\u201d", '"')
    rows = [{k: ("$status" if v == status and not isinstance(v, bool) else v) for k, v in flags.items()}
            for _, status, _, _, flags in _error_rows(flat)]
    if not rows:
        return {}
    return {k: v for k, v in rows[0].items() if all(r.get(k) == v for r in rows)}


def _move_to_linked(endpoints: List[Dict[str, Any]]):
    """"An unknown menu item returns 404" next to PUT /orders/{id}/status is about adding an order with a menu_id."""
    for ep in endpoints:
        for item in list(ep.get("messages") or []):
            said = fold(item["message"])
            if item["status"] != 404 or _resource(ep["path"]) in said:
                continue
            for other in endpoints:
                linked = [str(r)[:-3] for r in other.get("request") or [] if str(r).endswith("_id")]
                if other is not ep and other["method"] == "POST" and any(x.replace("_", " ") in said for x in linked):
                    ep["messages"].remove(item)
                    if not any(m["message"] == item["message"] for m in other.get("messages") or []):
                        other.setdefault("messages", []).append(item)
                        other["errors"] = sorted({*(other.get("errors") or []), 404})
                    if not any(m["status"] == 404 for m in ep["messages"]):
                        ep["errors"] = [e for e in ep.get("errors") or [] if e != 404]
                    break


def _spread_messages(endpoints: List[Dict[str, Any]], flat: str):
    """A general "Errors" section (after the endpoint table, or before it) belongs to the endpoints it talks
    about: 400 cases to the ones that add records, 404 to the ones that take an {id}."""
    own = [m["message"] for ep in endpoints for m in ep.get("messages") or []
           if not (ep["method"] in ("GET", "DELETE") and m.get("kind") in ("empty", "too_long", "duplicate")
                   or ep["method"] in ("GET", "DELETE") and m["status"] in (400, 422) and "{" in ep["path"])]
    loose = [m for m in error_messages(flat) if m["message"] not in own]
    if not loose:
        _move_to_linked(endpoints)
        return
    for ep in endpoints:
        if ep.get("messages"):
            ep["messages"] = [m for m in ep["messages"] if m["message"] in own]
    writers = [ep for ep in endpoints if ep["method"] == "POST" and "{" not in ep["path"] and not _is_sign_in(ep["path"])]
    with_id = [ep for ep in endpoints if "{" in ep["path"]]
    for item in loose:
        if item.get("kind") == "in_use":
            targets = [ep for ep in endpoints if ep["method"] == "DELETE"]
        elif item.get("kind") == "no_room":  # "This event is full." is about joining it, not about adding events
            targets = [ep for ep in endpoints if ep["method"] == "POST" and not _is_sign_in(ep["path"]) and (
                "{" in ep["path"] or any(str(r).endswith("_id") for r in ep.get("request") or []))] or writers
        else:
            targets = with_id if item["status"] == 404 else writers if item["status"] in (400, 409, 422) else []
        named = [ep for ep in targets if _resource(ep["path"]) in fold(item["message"] + " " + item["case"])]
        for ep in named or targets:
            ep.setdefault("messages", []).append(dict(item))
            ep["errors"] = sorted({*(ep.get("errors") or []), item["status"]})
    _move_to_linked(endpoints)


def _is_sign_in(path: str) -> bool:
    return "{" not in path and bool(re.search(r"(?i)/(?:login|log-in|signin|sign-in|register|signup|sign-up|logout|token|giris|kayit)/?$", path))


def _resource(path: str) -> str:
    """'product' for /api/products/{id}."""
    segs = [x for x in path.lower().strip("/").split("/") if x and not x.startswith("{") and x not in ("api", "v1", "v2")]
    word = segs[0] if segs else "?"
    return word[:-3] + "y" if word.endswith("ies") else word[:-1] if word.endswith("s") else word


# ------------------------------------------------------------------ public
def read_spec(text: str) -> Dict[str, Any]:
    """
    What the requirement states:
    {"is_spec": bool (it names at least two endpoints), "endpoints": [...], "error_key": "error" | None,
     "no_auth": bool, "lang": "en" | "tr", "scope_text": str}
    """
    endpoints = read_endpoints(text)
    return {
        "is_spec": len(endpoints) >= 2,
        "endpoints": endpoints,
        "error_key": error_key(text),
        "error_flags": error_flags(text),
        "no_auth": says_no_auth(text),
        "lang": language(text),
        "scope_text": scope_text(text),
    }


def condensed(text: str, limit: int = 12000) -> str:
    """The requirement for the agents: blank runs and doubled spaces removed, lines kept, at most `limit`."""
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in str(text or "").split("\n")]
    out: List[str] = []
    blank = False
    for line in lines:
        if not line:
            blank = True
            continue
        # PDF text puts single words on their own lines (often with blank lines between): a short line
        # that does not start a list item or a numbered heading continues the previous sentence
        prev = next((x for x in reversed(out) if x), "")
        joins = (bool(prev) and len(line.split()) <= 2 and not re.match(r"^(?:[-•*]|\d+[.)]|---)", line)
                 and not prev.endswith((":", ".", "!", "?")) and not prev.startswith("---"))
        if joins:
            while out and out[-1] == "":
                out.pop()
            out[-1] = f"{out[-1]} {line}"
        else:
            if blank and out:
                out.append("")
            out.append(line)
        blank = False
    joined = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return joined if len(joined) <= limit else joined[:limit].rstrip() + "\n[...]"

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
                            r"|kapsamda olmayan(?:lar)?)\s*:?[ \t]*$")
_SCOPE_SENTENCE = re.compile(r"[^.!?\n]*(?:out of scope|not part of (?:this|the)|not included|are excluded|is excluded"
                             r"|kapsam[iı]nda de[gğ]il|kapsam d[iı][sş][iı]|dahil de[gğ]il)[^.!?\n]*[.!?]?",
                             re.IGNORECASE)


def _split_scope(text: str) -> Tuple[str, str]:
    """(kept, dropped): the requirement without its out-of-scope section and sentences, and those parts."""
    text = str(text or "")
    kept, dropped, skipping = [], [], False
    for line in text.split("\n"):
        squeezed = re.sub(r"\s+", " ", line).strip()
        if _SCOPE_HEADING.match(squeezed):
            skipping = True
            continue
        if skipping:
            # the section ends at the next numbered heading ('9. Suggested ...') or the document's end marker
            if re.match(r"^(?:\d{1,2}\.\s+\S|---)", squeezed):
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


def _envelope(block: Optional[str]) -> Optional[Dict[str, str]]:
    """{"list": "books", "count": "count"} for a response like {"count": 2, "books": [ ... ]}."""
    if not block:
        return None
    m = re.search(r"\"(\w+)\"\s*:\s*\[", block)
    if not m or block.strip().startswith("["):
        return None
    env = {"list": m.group(1)}
    c = re.search(r"\"(count|total|total_count|size|length|n|adet|toplam|sayi|say\u0131)\"\s*:\s*\d", block)
    if c:
        env["count"] = c.group(1)
    return env


def _snippet_bounds(flat: str, start: int, mentions: List[int]) -> Tuple[int, int]:
    """From the heading just before the mention (if close) to the next mention / heading."""
    head = start
    for h in _HEADING.finditer(flat, max(0, start - 80), start):
        head = h.start()
    end = min(len(flat), start + _SNIPPET_MAX)
    for m in mentions:
        if m > start:
            end = min(end, m)
            break
    nxt = _HEADING.search(flat, start + 5)
    if nxt:
        end = min(end, nxt.start())
    return head, end


# a success body with only these keys says "done"; it is not a record
MESSAGE_KEYS = {"message", "msg", "detail", "status", "success", "ok", "result", "mesaj", "durum", "sonuc"}


def _plain_dict(block: Optional[str]) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(block or "")
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) and all(isinstance(v, (str, int, float, bool)) for v in data.values()) else None


def _response_block(snippet: str) -> Optional[str]:
    """The response example: the first {...} after 'Response' / 'Saved 201' / '200 OK', else None."""
    for marker in re.finditer(r"(?i)response|yan[\u0131i]t|\b20[0-4]\b", snippet):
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
    stop = re.search(r"(?i)\bcase\b|\bstatus\b|response|\bdurum\b|yan[\u0131i]t|\b[245]\d\d\b", snippet)
    brace = snippet.find("{")
    if brace >= 0 and (stop is None or brace < stop.start()):
        return _balanced(snippet, brace)
    return None


def _query_names(query: Optional[str]) -> List[str]:
    if not query:
        return []
    return [p.split("=", 1)[0] for p in query.lstrip("?").split("&") if p.split("=", 1)[0]]


def _is_noise(path: str) -> bool:
    # file names and versions read as paths ('POST /api/books.md'?) are not endpoints
    return bool(re.search(r"\.(?:md|pdf|docx?|txt|html?|js|css|py)$", path, re.IGNORECASE))


def read_endpoints(text: str) -> List[Dict[str, Any]]:
    """The endpoints the requirement names, in document order, each once, with what the text around its
    richest mention says about it."""
    flat = flatten(text)
    found = [(m.start(), m.group(1), _norm_path(m.group(2)), m.group(3)) for m in _ENDPOINT.finditer(flat)]
    found = [f for f in found if f[2] != "/" and not _is_noise(f[2])]
    mentions = [f[0] for f in found]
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
        if prev is None or score > prev["_score"]:
            by_key[key] = {"method": method, "path": path, "query": _query_names(query) or (prev or {}).get("query", []),
                           "snippet": snippet, "_score": score}
        elif query and not prev["query"]:
            prev["query"] = _query_names(query)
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
        request = _request_block(body_text) if ep["method"] in ("POST", "PUT", "PATCH") else None
        ep["request"] = _json_keys(request) if request else list(ep["query"])
        response = _response_block(body_text)
        envelope = _envelope(response)
        same_as_before = envelope is None and ep["method"] == "GET" and bool(re.search(r"(?i)same format", body_text))
        if same_as_before and last_envelope:
            envelope = dict(last_envelope[0])
        fields = _item_keys(response, envelope["list"]) if envelope and response else _json_keys(response)
        if same_as_before and last_envelope and not fields:
            fields = list(last_envelope[1])
        fields = [f for f in fields if f not in ((envelope or {}).values())]
        if fields and not envelope and set(fields) <= MESSAGE_KEYS:  # {"message": "Deleted."}: no data columns
            body = _plain_dict(response)
            if body:
                ep["done_body"] = body
            fields = []
        elif not envelope and _plain_dict(response):
            ep["example"] = _plain_dict(response)  # its state value ("open", "closed") is the document's word
        if envelope:
            ep["envelope"] = envelope
            last_envelope = (envelope, fields)
        ep["response_fields"] = fields
        if ep["method"] == "GET":
            ep.update(_order_and_limit(body_text))
        messages = error_messages(body_text)
        if messages:
            ep["messages"] = messages
        ep["spec"] = snippet[:_SNIPPET_MAX]
        endpoints.append(ep)
    return endpoints


# "Empty title 400 Bad Request { "error": "Book name cannot be empty." }": each error case with its message
_ERROR_ROW = re.compile(r"([^{}\n|]{0,60}?)\b([45]\d\d)\b[^{}\n]{0,40}?\{\s*\"(?P<key>\w+)\"\s*:\s*\"(?P<text>[^\"]{1,200})\"\s*\}")
_LONG_WORDS = re.compile(r"(?i)\b(\d{1,5})\s*(?:characters?|chars?|karakter\w*)")
_EMPTY_WORDS = re.compile(r"(?i)\b(?:empty|blank|required|missing|bo[sş]\w*|gerekli|zorunlu)\b")
_DUPLICATE_WORDS = re.compile(r"(?i)\b(?:already|duplicate|exists|zaten|mevcut|ayn[iı])\b")


_NEWEST = re.compile(r"(?i)\b(?:newest|latest|most recent(?:ly)?|en (?:son|yeni)|son eklenen)\b")
_ALPHABETIC = re.compile(r"(?i)\balphabetic\w*|\balfabe\w*|\b(?:sorted|ordered) by (?:name|title)\b")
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
    return out


def error_messages(text: str) -> List[Dict[str, Any]]:
    """
    11 Dec: the document's error cases of one endpoint, each {"status", "case", "message", "kind"}; kind is
    "empty", "too_long" (with "limit") or "duplicate" when the case / message says so. The Master's safety net
    answers with exactly these messages (the instructor's tests compare them).
    """
    out: List[Dict[str, Any]] = []
    for m in _ERROR_ROW.finditer(str(text or "")):
        # the case is the last few words before the status ("... Empty title 400 Bad Request {...}")
        words = re.sub(r"(?i)\b(?:case|status|response body|durum|yan[iı]t)\b", " ", m.group(1)).split()
        case, status, message = " ".join(words[-5:]), int(m.group(2)), m.group("text").strip()
        item: Dict[str, Any] = {"status": status, "case": case, "message": message}
        both = f"{case} {message}"
        long = _LONG_WORDS.search(message)
        if status == 400 and (long or re.search(r"(?i)\btoo long|uzun\b", case)):
            item["kind"] = "too_long"
            if long:
                item["limit"] = int(long.group(1))
        elif status == 404:
            item["kind"] = "not_found"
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
    # the key of the bodies shown after a 4xx / 5xx status ("hata" in a Turkish document), else the usual names
    keys = [m.group("key") for m in _ERROR_ROW.finditer(flat)] or _ERROR_KEY.findall(flat)
    if not keys:
        return None
    return max(set(keys), key=keys.count)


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

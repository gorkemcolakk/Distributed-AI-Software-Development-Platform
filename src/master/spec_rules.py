"""
S5 (Eren Görkem Çolak, 12 Dec): the rules a requirement states about its values, read without a model.

Until now only "the main field is empty" and "the main field is too long" were enforced. Everything else a
document says ("Rating must be between 1 and 5", "Amount must be positive", "en fazla 3 kitap ödünç alınabilir")
reached the Backend agent as text and nobody checked that it was built. This module turns such sentences into
small records, so the Master's implementation enforces them and the smoke test tries them:

    {"table": "reviews", "field": "rating", "kind": "range", "min": 1, "max": 5,
     "message": "Rating must be between 1 and 5.", "status": 400}

kinds: required, range (min / max, either may be missing, "above" = the min itself is refused), max_length,
min_length, one_of (values), email, date, not_past, after (the date is later than the field in "than").
limits: {"table": "loans", "max": 3, "message", "status"}: a user's active rows in a link table.

A rule is only made when the same sentence names a field of the contract and the field's type fits (a number
range never lands on a text field), so a sentence that merely contains a number does not invent a rule.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from src.master.app_model import FIELD_LABELS, RESERVED, SAFE_FIELDS, TABLE_LABELS, build_app_model, field_label, humanize, ident, singular, singular_tr
from src.master.spec_reader import condensed, fold, scope_text

_WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10, "bir": 1, "iki": 2,
                 "uc": 3, "dort": 4, "bes": 5, "alti": 6, "on": 10}
_N = r"(-?\d+(?:\.\d+)?)"
_NW = r"(\d{1,4}|" + "|".join(_WORD_NUMBERS) + r")"
_CHARS = r"\s*(?:characters?|chars?|letters?|karakter\w*|harf\w*)"
_MAX = r"(?:max(?:imum)?(?: length)?(?: of| is)?|at most|up to|no (?:more|longer) than|(?:not|cannot|can't) (?:exceed|be longer than|be more than)|en fazla|en cok|maksimum)"
_MIN = r"(?:min(?:imum)?(?: length)?(?: of| is)?|at least|no (?:less|shorter) than|en az|minimum)"

# (kind, pattern) on folded text; the order matters: a longer reading wins over a shorter one it contains
_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple((k, re.compile(p)) for k, p in (
    ("len_between", rf"\b(?:between )?(\d+)\s*(?:and|to|-|–|ile)\s*(\d+){_CHARS}"),
    ("digits", r"(?<!at least )(?<!at most )(?<!en az )(?<!en fazla )\b(?:exactly |tam )?(\d{1,2})[ -]*(?:digits?|digit number|hane\w*|rakam\w*)\b"),
    ("length", rf"\b(?:exactly|tam(?: olarak)?)\s*(\d+){_CHARS}"),
    ("max_length", rf"\b{_MAX}\s*:?\s*(\d+){_CHARS}"),
    ("max_length", rf"\b(\d+){_CHARS}\s*(?:max\w*\b|or (?:less|fewer)|at most|limit\w*|asamaz|gecemez|uzun olamaz|veya daha az)"),
    ("longer", rf"\b(?:must|should|has to|have to|shall) be (?:longer|more) than (\d+){_CHARS}"),
    ("max_length", rf"\b(?:longer than|more than|exceeds?|exceeding|over)\s*(\d+){_CHARS}|\b(\d+){_CHARS}\s*(?:uzun|fazla)\w*"),
    ("min_length", rf"\b(?:shorter than|less than|fewer than|under)\s*(\d+){_CHARS}|\b(\d+){_CHARS}\s*(?:kisa|az)\w*"),
    ("min_length", rf"\b{_MIN}\s*:?\s*(\d+){_CHARS}"),
    ("min_length", rf"\b(\d+){_CHARS}\s*(?:or more|kisa olamaz|den az olamaz)"),
    ("between", rf"\bbetween {_N} and {_N}"),
    ("between", rf"\b(?:in the range|range|from)\s*:?\s*(?:of )?{_N}\s*(?:to|-|–|and)\s*{_N}"),
    ("between", rf"\b{_N}\s*(?:ile|ila|-|–|ve)\s*{_N}\s*aras\w*"),
    ("between", rf"\b{_N}\s*(?:to|-|–)\s*{_N}\b(?!\s*(?:-|/|\d))"),
    ("above", rf"\b(?:greater|more|higher|bigger|larger) than (?!or equal){_N}"),
    ("above", r"\b(?:must|should|has to|have to|shall) be (?:a )?positive\b|\bpositive (?:number|integer|value|amount)|\bpozitif\b()"),
    ("above", r"\b(?:greater|more|higher|bigger) than zero\b()|\bsifirdan (?:buyuk|fazla)\b()"),
    ("at_least", r"\bsifirdan (?:kucuk|az) olamaz\b()|\bat least zero\b()"),
    ("above", rf"\b{_N}\s*'?\s*(?:dan|den|tan|ten)\s*buyuk\b"),
    ("at_least", r"\b(?:not|cannot|can't|never) be negative\b|\bnon-?negative\b|\bnegati[fv]e? olamaz\b|\bnegative (?:\w+ )?(?:is |are )?not allowed\b()"),
    ("at_least", rf"\b(?:greater than or equal to|{_MIN[3:-1]})\s*:?\s*{_N}(?!{_CHARS})"),
    ("at_least", rf"\b{_N}\s*(?:or (?:more|greater|higher|above)|veya daha (?:fazla|buyuk))"),
    ("at_least", rf">=\s*{_N}"),
    ("at_most", rf"\b(?:less than or equal to|{_MAX[3:-1]})\s*:?\s*{_N}(?!\d|{_CHARS})"),
    ("at_most", rf"<=\s*{_N}"),
    ("one_of", r"\b(?:one of(?: the following| these)?(?: values)?|either)\s*:?\s*[\[(]?\s*(.+)$"),
    ("one_of", r"\bsunlardan biri(?:\s*olmali\w*|\s*olabilir)?\s*:?\s*[\[(]?\s*(.+)$"),
    ("one_of", r"\(\s*(\w+(?:\s*[/|]\s*\w+){1,6})\s*\)"),
    ("email", r"\b(?:valid|invalid|not a valid) e-?mail\b|\be-?mail(?: address| format)? (?:is |must be |should be )?(?:not valid|invalid|valid)\b|\be-?posta(?: adresi)? (?:gecersiz|gecerli)|\bgecer(?:li|siz) (?:bir )?e-?posta\b"),
    ("date", r"\b(?:valid|invalid|not a valid) date\b|\bgecer(?:li|siz) (?:bir )?tarih\b"),
    ("not_past", r"\b(?:not|cannot|can't) be (?:in the past|a past date|earlier than today)\b|\bmust be in the future\b"
                 r"|\bgecmis (?:bir )?tarih\w* (?:olamaz|secilemez|girilemez)|\bgecmiste olamaz"),
    ("not_past", r"\bgecmis (?:bir )?(?:tarih|gun)\w*\b[^.;]{0,40}?\b(?:alinamaz|yapilamaz|olusturulamaz|eklenemez|acilamaz|verilemez|kabul edilmez)"
                 r"|\b(?:not|cannot|can't) be (?:made|booked|created|scheduled|placed|added)(?: \w+){0,2} (?:in the past|past dates?)"
                 r"|\bpast dates? (?:is|are) not (?:allowed|accepted)|\bno past dates?\b"),
    ("unique", r"\bunique\b(?! id\b)|\bbenzersiz\b|\bessiz\b"),
    ("required", r"(?<!not )\b(?:required|mandatory)\b(?! field)|\b(?:not|cannot|can't|never) be (?:empty|blank|null|left (?:empty|blank))\b"
                 r"|\bnot empty\b|\bzorunlu\w*\b(?! degil)|\bbos (?:olamaz|birakilamaz|birakilmamali|gecilemez|olmamali)|\bgereklidir\b"
                 r"|^\s*(?:empty|missing|blank|bos|eksik)\b"),
))
# Words in a "(a/b)" list that describe a type, not allowed values
_TYPE_WORDS = {"string", "text", "integer", "int", "number", "float", "boolean", "bool", "null", "none", "date", "yes",
               "no", "true", "false", "optional", "required", "unique", "and", "or", "get", "post", "put", "delete",
               "metin", "sayi", "tarih", "evet", "hayir", "zorunlu", "opsiyonel"}
_LIMIT = re.compile(rf"\b{_MAX}\s+{_NW}\s+((?:(?:active|open|current|upcoming|pending|ongoing|different|unreturned|other"
                    rf"|aktif|acik|farkli|bekleyen|devam eden|adet|tane)\s+){{0,2}})(\w+)\b")
_NOT_A_LIMIT = re.compile(r"\b(?:show\w*|list\w*|display\w*|return\w*|recent\w*|latest|newest|page|sayfa\w*|goster\w*"
                          r"|listelen\w*|son eklenen\w*|characters?|karakter\w*)\b")
NUMERIC = ("INTEGER", "REAL")
_DATE_NAME = re.compile(r"date|tarih|day|deadline|due")
SKIPPED_FIELDS = {"id", "user_id", "token"}


def _clauses(text: str) -> List[str]:
    """Sentences / bullet lines of the requirement; a line that only continues the previous one is joined."""
    text = condensed(scope_text(text), 60000)
    text = re.sub(r"(?<![}\]])\n+(?=[a-zçğıöşü(])", " ", text)  # not "... }" + "starCount must be ..."
    parts = re.split(r"\n+|(?<=[.!?;])\s+(?=\S)", text)
    return [re.sub(r"\s+", " ", p).strip() for p in parts if p.strip()]


_ORIGINAL = {SAFE_FIELDS.get(w, w + "_value"): w for w in RESERVED}
# the words a Turkish requirement uses for a field the planner named in English ("Not 0 ile 100 arasında olmalı")
_TR_ALSO = {"score": ("not(?:u|lar|lari)?", r"puan\w{0,4}"), "grade": ("not(?:u|lar|lari)?",), "mark": ("not(?:u|lar|lari)?",), "points": (r"puan\w{0,4}",),
            "rating": (r"puan\w{0,4}",), "number": (r"numara\w{0,4}", "no"), "student_number": (r"numara\w{0,4}",), "price": (r"fiyat\w{0,4}", r"ucret\w{0,4}"),
            "daily_rate": (r"(?:gunluk )?(?:ucret|fiyat)\w{0,4}",), "amount": (r"tutar\w{0,4}", r"miktar\w{0,4}"), "plate_number": (r"plaka\w{0,4}",)}


def _field_pattern(name: str, also: Tuple[str, ...] = ()) -> "re.Pattern[str]":
    """Matches the field in folded text by its name (book_id, "book id") or its Turkish label with suffixes;
    `also` holds more patterns for it."""
    words = list(also) + [re.escape(name), re.escape(name.replace("_", " ")), re.escape(name.replace("_", ""))]
    if name in _ORIGINAL:
        words.append(re.escape(_ORIGINAL[name]))
    if name.endswith("_id"):
        words.append(re.escape(name[:-3].replace("_", " ")))
    label = fold(FIELD_LABELS.get(name) or "")
    if label:
        stem = re.escape(label[:-1]) + "[kg]" if label.endswith("k") else re.escape(label)
        words.append(stem + (r"(?:i|in|ini|inin|si|lari)?" if len(label) <= 3 else r"\w{0,6}"))
    return re.compile(r"\b(?:" + "|".join(dict.fromkeys(words)) + r")\b")


def _fields(contract: Dict[str, Any]) -> Dict[str, Dict[str, Tuple[str, "re.Pattern[str]"]]]:
    """table -> {field: (sql type, pattern)} of the contract's record tables, plus "users" for sign-up fields."""
    model = build_app_model(contract)
    out = {}
    for table, info in model.tables.items():
        names = [f for f in info["fields"] if f not in SKIPPED_FIELDS and f != "durum"]
        also: Tuple[str, ...] = ()
        if info["main"] in ("title", "name", "full_name") and not {"title", "name"} <= set(names):
            # "Book name must be 200 characters or fewer." is about books.title, "Kurs adı" about courses.title
            also = ("names?", "titles?", r"ad(?:i|ini|inin)?", r"isim\w{0,3}", r"ismi\w{0,3}", r"basli[kg]\w{0,4}")
        more = _TR_ALSO if contract.get("lang") != "en" else {}
        out[table] = {f: (info["fields"][f], _field_pattern(f, (also if f == info["main"] else ()) + more.get(f, ()))) for f in names}
    account = (contract.get("auth") or {}).get("fields") or []
    if account:
        out["users"] = {ident(f): ("TEXT", _field_pattern(ident(f), (re.escape(ident(f)) + "s",))) for f in account}
    return out


def _named_fields(clause: str, start: int, end: int, fields) -> List[str]:
    """The field(s) a rule at clause[start:end] is about: the nearest one before it (with the ones joined to it
    by a comma / "and"), else the nearest one right after it ("Negative amount")."""
    spans = sorted({(m.start(), m.end(), name) for name, (_, pat) in fields.items() for m in pat.finditer(clause)},
                   key=lambda s: (s[0], -(s[1])))
    # "book title" names title, not book_id and title: a longer match hides the ones inside it
    spans = [s for s in spans if not any(o is not s and o[0] <= s[0] and s[1] <= o[1] and (o[1] - o[0]) > (s[1] - s[0])
                                         for o in spans)]
    before = [s for s in spans if s[1] <= start]
    if before:
        picked = [before[-1]]
        for prev in reversed(before[:-1]):
            gap = clause[prev[1]:picked[-1][0]]
            if re.fullmatch(r"\s*(?:,|and|ve|&|or|,\s*and|the|\s)*\s*", gap) and prev[2] != picked[-1][2]:
                picked.append(prev)
            else:
                break
        return [s[2] for s in reversed(picked)]
    after = [s for s in spans if s[0] >= start and s[0] - end <= 25]
    return [after[0][2]] if after else []


def _number(text: Any):
    value = float(text)
    return int(value) if value == int(value) else value


def _values(text: str, original: str) -> List[str]:
    """["low", "medium", "high"] from 'low, medium or high.' (the spelling of the original sentence)."""
    text = re.split(r"[.;)\]]|\b(?:and it|otherwise|aksi|olmali\w*|olabilir)\b", text, maxsplit=1)[0]
    items = [re.sub(r"^[\s\"'“”`]+|[\s\"'“”`]+$", "", p)
             for p in re.split(r"\s*(?:,|/|\||\bor\b|\band\b|\bveya\b|\bya da\b|\bve\b)\s*", text)]
    items = [i for i in items if i]
    if not 2 <= len(items) <= 12 or any(len(i.split()) > 3 or i in _TYPE_WORDS for i in items):
        return []
    out = []
    for item in items:
        pos = fold(original).find(item)
        out.append(original[pos:pos + len(item)] if pos >= 0 and len(fold(original)) == len(original) else item)
    return out


def _clause_rules(clause: str, fields) -> List[Dict[str, Any]]:
    """The rules one sentence states about the fields of one table."""
    folded = fold(clause)
    found: List[Dict[str, Any]] = []
    taken: List[Tuple[int, int]] = []
    for kind, pattern in _PATTERNS:
        for m in pattern.finditer(folded):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            names = _named_fields(folded, m.start(), m.end(), fields)
            if kind == "not_past" and not any(_DATE_NAME.search(n) for n in names):
                # "Appointments cannot be made in the past": the table's only date field
                dates = [n for n in fields if _DATE_NAME.search(n)]
                names = dates if len(dates) == 1 else []
            nums = [g for g in m.groups() if g] if kind not in ("one_of",) else []
            rule: Dict[str, Any] = {}
            if kind == "len_between":
                rule = {"kind": "max_length", "max": int(nums[1]), "min": int(nums[0])}
            elif kind in ("digits", "length"):
                rule = {"kind": kind, "count": int(nums[0])}
            elif kind == "longer":
                rule = {"kind": "min_length", "min": int(nums[0]) + 1}
            elif kind in ("max_length", "min_length"):
                rule = {"kind": kind, "max" if kind == "max_length" else "min": int(nums[0])}
            elif kind == "between":
                low, high = _number(nums[0]), _number(nums[1])
                rule = {"kind": "range", "min": low, "max": high} if low < high else {}
            elif kind == "above":
                rule = {"kind": "range", "min": _number(nums[0]) if nums else 0, "above": True}
            elif kind == "at_least":
                rule = {"kind": "range", "min": _number(nums[0]) if nums else 0}
            elif kind == "at_most":
                rule = {"kind": "range", "max": _number(nums[0])}
            elif kind == "one_of":
                values = _values(m.group(1), clause)
                rule = {"kind": "one_of", "values": values} if values else {}
            else:
                rule = {"kind": kind}
            if not rule:
                continue
            used = False
            for name in names:
                sql = fields[name][0]
                numeric = sql in NUMERIC
                if rule["kind"] == "range" and (not numeric or name.endswith("_id")):
                    continue
                if rule["kind"] in ("max_length", "min_length", "email", "date", "one_of") and numeric:
                    continue
                if rule["kind"] == "length" and numeric or rule["kind"] == "digits" and (
                        sql == "REAL" or name.endswith("_id") or _DATE_NAME.search(name)):
                    continue
                if rule["kind"] in ("date", "not_past") and not _DATE_NAME.search(name):
                    continue
                if rule["kind"] == "email" and "mail" not in name and "posta" not in name:
                    continue
                if rule["kind"] == "max_length" and rule.get("min"):
                    found.append({"field": name, "kind": "min_length", "min": rule["min"]})
                found.append(dict({k: v for k, v in rule.items() if not (rule["kind"] == "max_length" and k == "min")},
                                  field=name))
                used = True
            if used:
                taken.append((m.start(), m.end()))
    # "end_date must be after start_date"
    for m in re.finditer(r"\b(?:after|later than|sonra)\b", folded):
        before = _named_fields(folded, m.start(), m.start(), fields)
        rest = [(n, p.search(folded, m.end())) for n, (_, p) in fields.items()]
        rest = sorted((hit.start(), n) for n, hit in rest if hit)
        if before and rest and rest[0][1] != before[-1] and all(re.search(r"date|tarih|time|saat|_at$|check_?(?:in|out)|start|end|baslangic|bitis|giris|cikis|from|until", n)
                                                                 for n in (before[-1], rest[0][1])):
            found.append({"field": before[-1], "kind": "after", "than": rest[0][1]})
    return found


def _required_columns(text: str, fields) -> List[str]:
    """Fields marked Yes in the "Required" column of a markdown table."""
    out: List[str] = []
    column = None
    for line in str(text or "").split("\n"):
        if line.count("|") < 2:
            column = None
            continue
        cells = [fold(c).strip(" `*") for c in line.strip().strip("|").split("|")]
        if column is None:
            column = next((i for i, c in enumerate(cells) if c in ("required", "required?", "zorunlu", "zorunlu mu")), None)
            column = -1 if column is None else column
            continue
        if column > 0 and column < len(cells) and cells[column] in ("yes", "y", "true", "required", "evet", "zorunlu", "x", "✓"):
            if ident(cells[0]) in fields:
                out.append(ident(cells[0]))
    return out


def _default_message(rule: Dict[str, Any], lang: str) -> str:
    name, kind = rule["field"], rule["kind"]
    low, high = rule.get("min"), rule.get("max")
    if lang == "en":
        label = humanize(name[:-3] if name.endswith("_id") else name)
        if kind == "range":
            if low is not None and high is not None:
                return f"{label} must be between {low} and {high}."
            if high is not None:
                return f"{label} must be at most {high}."
            if rule.get("above"):
                return f"{label} must be positive." if low == 0 else f"{label} must be greater than {low}."
            return f"{label} cannot be negative." if low == 0 else f"{label} must be at least {low}."
        return {"required": f"{label} is required.", "max_length": f"{label} must be at most {high} characters.",
                "min_length": f"{label} must be at least {low} characters.", "email": f"{label} must be a valid email address.",
                "unique": f"{label} already exists.",
                "date": f"{label} must be a valid date.", "not_past": f"{label} cannot be in the past.",
                "one_of": f"{label} must be one of: {', '.join(rule.get('values') or [])}.",
                "after": f"{label} must be after {str(rule.get('than') or '').replace('_', ' ')}."}[kind]
    label = field_label(name)
    if kind == "range":
        if low is not None and high is not None:
            return f"{label} {low} ile {high} arasında olmalı."
        if high is not None:
            return f"{label} en fazla {high} olabilir."
        if rule.get("above"):
            return f"{label} sıfırdan büyük olmalı." if low == 0 else f"{label} {low} değerinden büyük olmalı."
        return f"{label} negatif olamaz." if low == 0 else f"{label} en az {low} olmalı."
    return {"required": f"{label} boş olamaz.", "max_length": f"{label} en fazla {high} karakter olabilir.",
            "min_length": f"{label} en az {low} karakter olmalı.", "email": f"{label} geçerli bir e-posta olmalı.",
            "unique": f"{label} zaten kayıtlı.", "date": f"{label} geçerli bir tarih olmalı.", "not_past": f"{label} geçmiş bir tarih olamaz.",
            "one_of": f"{label} şunlardan biri olmalı: {', '.join(rule.get('values') or [])}.",
            "after": f"{label}, {FIELD_LABELS.get(str(rule.get('than'))) or humanize(rule.get('than'))} değerinden sonra olmalı."}[kind]


def _merge(rules: List[Dict[str, Any]], rule: Dict[str, Any]):
    """Adds the rule unless the field has one of that kind; "at least 1" and "at most 5" become one range."""
    for have in rules:
        if have["table"] == rule["table"] and have["field"] == rule["field"] and have["kind"] == rule["kind"]:
            for key in ("min", "max", "above", "values"):
                if key in rule and key not in have and have["kind"] == "range":
                    have[key] = rule[key]
            if rule.get("message") and not have.get("message"):
                have.update(message=rule["message"], status=rule["status"])
            return
    rules.append(rule)


def _tables_for(contract: Dict[str, Any], fields, clause: str, owner: Optional[str]) -> List[str]:
    """Which tables a sentence may be about: the endpoint's table, the tables it names, else all of them."""
    if owner:
        return [owner] if owner in fields else []
    folded = fold(clause)
    named = []
    for table in fields:
        words = {table.replace("_", " "), singular(table).replace("_", " "), re.sub(r"(?:lar|ler)$", "", table)}
        label = fold(TABLE_LABELS.get(table) or "")
        if label and len(label) > 4:
            words.add(re.sub(r"(?:lar|ler|larim|lerim)$", "", label))
        if any(re.search(r"\b" + re.escape(w) + r"\w{0,4}\b", folded) for w in words if w):
            named.append(table)
    records = [t for t in fields if t != "users"]
    if "users" in fields and re.search(r"\b(?:passwords?|parola\w*|sifre\w*|e-?mails?|usernames?|kullanici adi\w*|e-?posta\w*)\b", folded):
        return [t for t in (named or records) if t != "users"] + ["users"]
    return named or records


def _endpoint_tables(contract: Dict[str, Any]) -> List[Tuple[Dict[str, Any], Optional[str]]]:
    """(contract endpoint, the table its body goes to) for the endpoints that write."""
    from src.master.app_model import auth_paths
    model = build_app_model(contract)
    auth = auth_paths(contract) or ()
    out = []
    for ep in contract.get("endpoints") or []:
        if not isinstance(ep, dict) or str(ep.get("method") or "").upper() not in ("POST", "PUT", "PATCH"):
            continue
        if str(ep.get("path") or "").rstrip("/") in auth:
            out.append((ep, "users"))
            continue
        info = model.endpoint(ep.get("method"), ep.get("path")) or {}
        out.append((ep, info.get("link") if info.get("role") == "link" else info.get("table")))
    return out


def read_rules(text: str, contract: Optional[Dict[str, Any]], status: int = 400) -> List[Dict[str, Any]]:
    """The value rules of the requirement for this contract (see the module docstring)."""
    if not isinstance(contract, dict):
        return []
    fields = _fields(contract)
    lang = "en" if contract.get("lang") == "en" else "tr"
    rules: List[Dict[str, Any]] = []
    said: List[Tuple[str, Dict[str, Any]]] = []  # (table, error case) that still need their rule
    # 1) the document's own error cases: the message says the rule and is answered word for word
    for ep, table in _endpoint_tables(contract):
        for item in ep.get("messages") or []:
            if not isinstance(item, dict) or item.get("status") not in (400, 422) or table not in fields:
                continue
            for part in (str(item.get("message") or ""), str(item.get("case") or "")):
                made = _clause_rules(part, fields[table])
                for rule in made:
                    _merge(rules, dict(rule, table=table, message=item["message"], status=item["status"]))
                if made:
                    item["fields"] = [r["field"] for r in made]  # which field the message is about
                    break
            else:
                said.append((table, item))
    # 2) sentences of the text
    clauses = _clauses(text)
    for at, clause in enumerate(clauses):
        tables = _tables_for(contract, fields, clause, None)
        hits = [(t, _clause_rules(clause, fields[t])) for t in tables]
        hits = [(t, r) for t, r in hits if r]
        sentence = _own_words(clause) if len(hits) == 1 and len(hits[0][1]) == 1 else None
        if sentence and not contract.get("spec"):  # ... The system shall display "Book title is required."
            shown = _shown_text(clause) or (_shown_text(clauses[at + 1]) if at + 1 < len(clauses) and not any(
                _clause_rules(re.sub(r"[\"\u201c].*", "", clauses[at + 1]), fields[t]) for t in fields) else None)
            sentence = shown or sentence
        for table, made in hits:
            for rule in made:
                _merge(rules, dict(rule, table=table, **({"sentence": sentence} if sentence else {})))
    for table in fields:
        for name in _required_columns(text, fields[table]):
            _merge(rules, {"table": table, "field": name, "kind": "required"})
    # 3) the words of an error case the document gives without saying the rule ("Invalid rating.")
    for rule in rules:
        if rule.get("message"):
            continue
        pattern = fields[rule["table"]][rule["field"]][1]
        if rule["kind"] == "required":  # {"error": "Missing required fields."}: one message for all of them
            match = next((i for t, i in said if t == rule["table"] and i.get("kind") == "empty" and not any(
                p.search(fold(i.get("message"))) for _, p in fields[t].values())), None)
            if match is None and not rule.get("sentence"):
                # 17 Dec: "Severity missing or not one of the four values -> Please select a severity level.":
                # the document's own case for the field, not an invented "Severity is required."
                named = [i for t, i in said if t == rule["table"] and i.get("kind") not in ("too_long", "duplicate", "not_found")
                         and pattern.search(fold(f"{i.get('case')} {i.get('message')}"))]
                match = next((i for i in named if i.get("kind") == "empty"), None) or next(iter(named), None)
        elif rule["kind"] == "unique":
            twice = [i for ep, t in _endpoint_tables(contract) if t == rule["table"] for i in ep.get("messages") or []
                     if i.get("kind") == "duplicate"]
            # the case that names the field, else the one that names no field ("This recipe already exists.")
            match = next((i for i in twice if pattern.search(fold(i.get("message")))), None) or next(
                (i for i in twice if not any(p.search(fold(i.get("message"))) for _, p in fields[rule["table"]].values())), None)
            rule.pop("sentence", None)
            codes = [c for ep, t in _endpoint_tables(contract) if t == rule["table"] for c in ep.get("errors") or []]
            rule["status"] = match["status"] if match else 409 if 409 in codes or 400 not in codes else 400
            rule["message"] = match["message"] if match else _default_message(rule, lang)
            continue
        else:
            match = next((i for t, i in said if t == rule["table"]
                          and i.get("kind") == "too_long"), None) if rule["kind"] == "max_length" and len(
                [r for r in rules if r["table"] == rule["table"] and r["kind"] == "max_length"]) == 1 else None
            match = match or next((i for t, i in said if t == rule["table"]
                          and i.get("kind") not in ("empty", "too_long", "duplicate", "not_found")
                          and pattern.search(fold(f"{i.get('case')} {i.get('message')}"))), None)
        rule["message"] = match["message"] if match else rule.get("sentence") or _default_message(rule, lang)
        rule["status"] = match["status"] if match else status
    for rule in rules:
        rule.pop("sentence", None)
    return rules


_SHOWN_WORDS = r"(?:display|show|return|message|say|warn|g[\u00f6o]ster|mesaj|uyar[\u0131i]|hata|yaz)\w*\b"
_SHOWN = re.compile(rf"(?i)(?:\b{_SHOWN_WORDS}[^\"\u201c\u201d.]{{0,60}}[\"\u201c](?P<after>[^\"\u201c\u201d]{{4,120}})[\"\u201d]"
                    rf"|[\"\u201c](?P<before>[^\"\u201c\u201d]{{4,120}})[\"\u201d]\s*(?:\w+\s+){{0,2}}?{_SHOWN_WORDS})")


def _shown_text(clause: str) -> Optional[str]:
    """'Book title is required.' of 'The system shall display "Book title is required."', also '"..." mesajı göster'."""
    m = _SHOWN.search(clause)
    return (m.group("after") or m.group("before")).strip() if m else None


def _own_words(clause: str) -> Optional[str]:
    """The document's sentence as the message ("Kapasite 1 ile 500 arasında olmalıdır."), when it is one."""
    clause = re.sub(r"^(?:Acceptance criteria|Rules?|Validation|Business rules?|Notes?|Kural(?:lar)?|Kabul kriterleri|Not)\s*:\s*", "", clause, flags=re.I)
    clause = clause[:1].upper() + clause[1:] if re.match(r"(?:the|a|an) ", clause) else clause
    text = re.sub(r"^(?:[-\u2022*]\s*|[A-Z]{1,4}-?\d+\s*[:.)]?\s+|\d+(?:\.\d+)*[.)]?\s+)+", "", clause).strip()
    if not 12 <= len(text) <= 120 or not text.endswith(".") or not (text[0].isupper() or re.match(r"[a-z]+(?:[A-Z]|_[a-z])", text)) or re.search(r"[|(){}\"/`]", text):
        return None
    return text


_DEFAULT = re.compile(r"(?:\b(?:default(?:s)?(?: value)?(?: is| to)?|by default|varsayilan(?: deger\w*| olarak)?)\s*[:=]?\s*[\"'`]?)([\w.\-]+(?: [\w\-]+)??)"
                      r"(?=[\"'`]?\s*(?:$|[,;)|.\]]|\s-))")


def read_defaults(text: str, contract: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """12 Dec: "priority (low, medium or high; default medium)": {table: {"priority": "medium"}} for new records."""
    if not isinstance(contract, dict):
        return {}
    fields = {t: f for t, f in _fields(contract).items() if t != "users"}
    out: Dict[str, Dict[str, Any]] = {}
    for clause in re.split(r"\n+|(?<=[.!?])\s+(?=\S)", scope_text(text)):
        folded = fold(clause)
        for m in _DEFAULT.finditer(folded):
            for table in _tables_for(contract, fields, clause, None):
                names = _named_fields(folded, m.start(), m.end(), fields[table])
                if len(names) != 1 or names[0] in out.get(table, {}):
                    continue
                sql, value = fields[table][names[0]][0], m.group(1).strip(" .")
                if sql in NUMERIC:
                    value = {"true": 1, "yes": 1, "evet": 1, "false": 0, "no": 0, "hayir": 0}.get(value, value)
                    if isinstance(value, str) and not re.fullmatch(_N, value):
                        continue
                    value = _number(value)
                elif value in ("null", "none", "empty", "now", "current", "today", "bos", "bugun") or _DATE_NAME.search(names[0]):
                    continue
                else:
                    at = folded.find(value, m.start(1))
                    value = clause[at:at + len(value)] if len(folded) == len(clause) and at >= 0 else value
                out.setdefault(table, {})[names[0]] = value
    return out


# 12 Dec: "I want to see my expenses and their total", "ortalaması gösterilsin": a line under the list
_SUM = re.compile(r"\b(?:totals?|sum|summed|toplam\w*)\b(?! (?:number|count|sayi\w*|kac|adet\w*))")
_AVERAGE = re.compile(r"\b(?:averages?|mean|ortalama\w*)\b")
_ADDS_UP = ("amount", "tutar", "total", "price", "fiyat", "cost", "expense", "income", "salary", "maas", "fee", "ucret", "calories", "kalori",
            "distance", "mesafe", "duration", "sure", "hours", "minutes")
_ONLY_AVERAGES = ("score", "grade", "rating", "puan", "points", "weight")


def read_totals(text: str, contract: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The sums / averages a plain requirement asks for: [{"table": "expenses", "field": "amount", "op": "sum"}].
    (A document with endpoints states its own: {"expenses": [...], "total": 12.5}.)"""
    if not isinstance(contract, dict) or contract.get("spec"):
        return []
    model, fields, out = build_app_model(contract), _fields(contract), []
    listed = {ep.get("table") for ep in model.endpoints if ep.get("role") in ("list", "search", "mine")}
    numbers = {t: [n for n, (kind, _) in names.items() if kind in NUMERIC and not n.endswith("_id") and n not in ("year", "age")]
               for t, names in fields.items() if t in listed}
    for clause in _clauses(text):
        folded = fold(clause)
        for op, words in (("sum", _SUM), ("avg", _AVERAGE)):
            m = words.search(folded)
            if not m or re.search(r"\b(?:toplamaz|toplama|toplamda|toplanti\w*)\b", m.group(0)):
                continue
            found = [(t, n) for t, names in numbers.items() for n in names if fields[t][n][1].search(folded)]
            if not found:
                found = [(t, n) for t, names in numbers.items() for n in names if n in _ADDS_UP or n.split("_")[-1] in _ADDS_UP
                         or op == "avg" and n in _ONLY_AVERAGES]
                named = [(t, n) for t, n in found if re.search(r"\b" + re.escape(singular(t).replace("_", " ")), folded)
                         or any(len(w) > 3 and w in folded for w in [fold(singular_tr(model.tables[t]["label"] or ""))])]
                found = named or (found if len({t for t, _ in found}) == 1 else [])
            for table, field in found[:1]:
                if any(o["table"] == table and o["op"] == op for o in out) or op == "sum" and field.startswith("total"):
                    continue
                out.append({"table": table, "field": field, "op": op})
    return out


def read_limits(text: str, contract: Optional[Dict[str, Any]], status: int = 409) -> List[Dict[str, Any]]:
    """"A member can borrow at most 3 books at a time": how many active rows of a link table a user may have."""
    if not isinstance(contract, dict):
        return []
    model = build_app_model(contract)
    if not model.auth:
        return []
    lang = "en" if contract.get("lang") == "en" else "tr"
    out: List[Dict[str, Any]] = []
    messages = [m for ep in contract.get("endpoints") or [] if isinstance(ep, dict)
                for m in ep.get("messages") or [] if isinstance(m, dict)]
    for clause in _clauses(text) + [str(m.get("message") or "") for m in messages]:
        folded = fold(clause)
        if _NOT_A_LIMIT.search(folded):
            continue
        for m in _LIMIT.finditer(folded):
            count = _WORD_NUMBERS.get(m.group(1)) or int(m.group(1))
            table = _limit_table(model, [w for w in m.group(2).split()] + [m.group(3)], folded)
            if not table or count < 1 or any(o["table"] == table for o in out):
                continue
            own = next((x for x in messages if x.get("status") in (400, 403, 409, 422)
                        and re.search(r"\b(?:limit\w*|at most|maximum|more than|en fazla|en cok)\b", fold(x.get("message")))
                        and x.get("kind") != "too_long"), None)
            sentence = _own_words(clause)
            if own is None and sentence:
                own = {"status": status, "message": sentence}
            name = model.tables[table]["label"] if lang == "tr" else table.replace("_", " ")
            out.append({"table": table, "max": count, "status": own["status"] if own else status,
                        "message": own["message"] if own else (f"You can have at most {count} active {name}." if lang == "en"
                                                                else f"En fazla {count} açık kaydınız olabilir ({name}).")})
    return out


# 12 Dec: rules between two records: an event that is full, a product without enough stock, a book on loan
_FULL = re.compile(r"\b(?:is full|are full|already full|full (?:events?|courses?|classes|sessions?)|sold out|fully booked"
                   r"|no (?:more |free |available |empty )*(?:seats?|places?|spots?|capacity)"
                   r"|(?:capacity|quota) (?:is |has been |was )?(?:reached|exceeded|full)|exceed\w* (?:the |its )?(?:\w+ )?capacity"
                   r"|doldu\w*|dolunca|dolmus\w*|dolu|kontenjan\w* (?:dol\w*|asil\w*|asam\w*|yok\w*|yetersiz)"
                   r"|kapasite\w* (?:dol\w*|asil\w*|asam\w*|yetersiz)|yer (?:yok|kalma\w*))\b")
_STOCK = re.compile(r"\b(?:(?:not enough|insufficient|out of|no) stock|stocks? (?:is |are |must be |should be |level )*(?:not enough"
                    r"|insufficient|decreas\w*|reduc\w*|lowered|updated)|(?:decreas|reduc|lower|subtract|deduct)\w*[^.]{0,40}\bstock"
                    r"|yetersiz stok|stok\w* (?:yetersiz|yeterli degil|yok\w*|azal\w*|dus\w*|kalma\w*|yetmez\w*)|stoktan dus\w*)")
# 12 Dec: a room booked for some days, a court for some hours: free again before and after
PERIODS = (("check_in", "check_out"), ("checkin", "checkout"), ("check_in_date", "check_out_date"), ("checkin_date", "checkout_date"),
           ("start_date", "end_date"), ("start_time", "end_time"), ("start_at", "end_at"), ("starts_at", "ends_at"), ("start", "end"),
           ("from_date", "to_date"), ("pickup_date", "dropoff_date"), ("pickup_date", "return_date"), ("arrival_date", "departure_date"),
           ("baslangic_tarihi", "bitis_tarihi"), ("baslangic_saati", "bitis_saati"), ("baslangic", "bitis"), ("giris_tarihi", "cikis_tarihi"),
           ("giris", "cikis"), ("alis_tarihi", "iade_tarihi"))
_OVERLAP = re.compile(r"\b(?:overlap\w*|already (?:booked|reserved|rented|taken)|not available|unavailable|(?:these|those|this|same|selected) (?:dates?|period|time\w*|hours?)"
                      r"|double.?book\w*|cakis\w*|ayni (?:tarih|saat|gun|zaman)\w*|bu (?:tarih|saat)\w*|musait degil|dolu|zaten (?:rezerve|dolu|kirada|kiralan\w*))\b")
_IN_USE = re.compile(r"\b(?:borrowed|on loan|rented|booked|in use|with (?:an? )?(?:active|open)|has (?:an? )?(?:active|open)|have (?:active|open)"
                     r"|odunc\w*|kirada\w*|kiradaki|aktif|acik|kullanimda\w*)\b.{0,60}\b(?:(?:can ?not|can ?t|must not|may not)\b.{0,15}\b(?:delet|remov)\w*"
                     r"|silinemez\w*|silinmemeli\w*|silinmesin|silinemesin)"
                     r"|\b(?:can ?not|can ?t|must not|may not)\b.{0,15}\b(?:delet|remov)\w*.{0,60}\b(?:borrowed|on loan|rented|booked|in use)\b")
_ABOUT_OWNER = re.compile(r"\b(?:owner|own|admin|other user\w*|baska\w*|kendi\w*|yonetici\w*)\b")
ROOM_FIELDS = ("capacity", "kontenjan", "kapasite", "quota", "max_participants", "max_attendees", "seats", "total_seats", "max_students",
         "max_capacity", "participant_limit", "places", "slots")
_STOCKS = ("copies", "available_copies", "total_copies", "copy_count", "kopya_sayisi", "stock", "stok", "stock_quantity", "in_stock", "stock_count", "stok_adedi", "stok_miktari", "quantity", "adet", "miktar")
_AMOUNTS = ("quantity", "qty", "adet", "miktar", "amount", "count", "seats", "tickets", "ticket_count", "bilet_sayisi", "number_of_tickets")


def read_guards(text: str, contract: Optional[Dict[str, Any]], status: int = 409) -> List[Dict[str, Any]]:
    """
    Rules between a record and the ones that use it, each {"kind", "table", "fk", "target", "field", "amount", "status",
    "message"}: "capacity" (an event with capacity 50 takes 50 attendances), "stock" (an order needs the product's
    stock and lowers it) and "in_use" (a borrowed book cannot be deleted).
    """
    if not isinstance(contract, dict):
        return []
    model = build_app_model(contract)
    lang = "en" if contract.get("lang") == "en" else "tr"
    raw = {(str(e.get("method") or "").upper(), str(e.get("path") or "")): e for e in contract.get("endpoints") or []
           if isinstance(e, dict)}
    clauses = _clauses(text)
    out: List[Dict[str, Any]] = []

    def said(test, endpoints) -> Optional[Dict[str, Any]]:
        return next((m for ep in endpoints for m in raw.get((ep["method"], ep["path"]), {}).get("messages") or []
                     if m.get("status") in (400, 403, 409, 422) and test(fold(m.get("message")))), None)

    for table, info in model.tables.items():
        makers = [ep for ep in model.endpoints if (ep.get("role") == "create" and ep.get("table") == table)
                  or (ep.get("role") == "link" and ep.get("link") == table)]
        period = next((p for p in PERIODS if p[0] in info["fields"] and p[1] in info["fields"]), None)
        own = said(lambda m: bool(_OVERLAP.search(m)) and not _FULL.search(m), makers) or said(lambda m: bool(_OVERLAP.search(m)), makers)
        clause = next((c for c in clauses if _OVERLAP.search(fold(c))), None)
        if period and makers and info["links"] and (own or clause):
            fk = next((k for k, t in info["links"].items() if model.tables[t]["visibility"] != "private"), next(iter(info["links"])))
            same_day = next((n for n in ("date", "tarih", "day", "gun") if n in info["fields"]), None)
            out.append({"kind": "overlap", "table": table, "fk": fk, "target": info["links"][fk], "field": None, "amount": None,
                        "from": period[0], "to": period[1], "day": same_day, "status": own["status"] if own else status,
                        "message": own["message"] if own else ("Already booked for this period." if lang == "en" else
                                                               "Bu tarihler için zaten bir kayıt var.")})
        for fk, target in info["links"].items():
            fields = model.tables[target]["fields"]
            for kind, words, names in (("capacity", _FULL, ROOM_FIELDS), ("stock", _STOCK, _STOCKS)):
                field = next((n for n in names if fields.get(n) in NUMERIC), None)
                clause = next((c for c in clauses if words.search(fold(c))), None)
                own = said(lambda m: bool(words.search(m)), makers)
                if kind == "stock" and not clause and not own and info["exclusive"] and field and not said(lambda m: "already" in m or "zaten" in m, makers):
                    clause = "copies"  # 12 Dec: a book with 3 copies can be borrowed three times
                if not makers or field is None or (clause is None and own is None):
                    continue
                amount = next((n for n in _AMOUNTS if info["fields"].get(n) in NUMERIC), None)
                label = humanize(singular(target)) if lang == "en" else None
                default = ((f"{label} is full." if kind == "capacity" else "Not enough stock.") if lang == "en" else
                           "Kontenjan dolu." if kind == "capacity" else "Stok yetersiz.")
                sentence = _own_words(clause) if clause and words.search(fold(clause)) and len(clause) <= 60 and not re.search(
                    r"(?i)\b(?:if|when|must|should|decreas|reduc|azal|düş|eğer|ise)", clause) else None
                out.append({"kind": kind, "table": table, "fk": fk, "target": target, "field": field, "amount": amount,
                            "status": own["status"] if own else status, "message": own["message"] if own else sentence or default})
            remove = [ep for ep in model.endpoints if ep.get("role") == "delete" and ep.get("table") == target]
            own = next((m for ep in remove for m in raw.get((ep["method"], ep["path"]), {}).get("messages") or []
                        if m.get("kind") == "in_use"), None)
            names = {singular(target), re.sub(r"(?:lar|ler)$", "", target),
                     fold(singular_tr(model.tables[target]["label"] or ""))}
            clause = next((c for c in clauses if _IN_USE.search(fold(c)) and not _ABOUT_OWNER.search(fold(c))
                           and any(len(n) >= 3 and re.search(r"\b" + re.escape(n.replace("_", " ")), fold(c)) for n in names)), None)
            if own is None and clause and info["visibility"] == "private":
                own = {"status": status, "message": _own_words(clause) or (
                    "This record is in use." if lang == "en" else "Bu kayıt kullanımda, silinemez.")}
            if remove and own and not any(g["kind"] == "in_use" and g["target"] == target for g in out):
                out.append({"kind": "in_use", "table": table, "fk": fk, "target": target, "field": None, "amount": None,
                            "status": own["status"], "message": own["message"]})
    room = _room(model, clauses, lang, status) if not any(g["kind"] == "capacity" for g in out) else None
    return out + ([room] if room else [])


# 12 Dec: "The lot has 20 spots", "20 araçlık", "kapasitesi 20", "at most 20 cars can be inside"
_ROOM = re.compile(r"\b(?:has|have|with|holds?|fits?|only|is|of|for)\s+(?:only |at most |up to |a (?:total |maximum )?(?:capacity )?(?:of )?|space for |room for )?"
                   r"(\d{1,4})\s+(?:(?:parking|free|total|available)\s+)?(?:spots?|spaces?|places?|slots?|seats?|lots?)\b"
                   r"|\bcapacity(?: of(?: the \w+(?: \w+)?)?)?(?: is|:)?\s+(\d{1,4})\b"
                   r"|\b(\d{1,4})\s+(?:\w+l[iu]k\b|\w* ?yer(?:i)? (?:var|bulun|olan)|kisilik|aracl\w+)|\bkapasite\w*\s*:?\s*(\d{1,4})\b")


def _room(model, clauses: List[str], lang: str, status: int) -> Optional[Dict[str, Any]]:
    """The whole app has a fixed number of places: the main table never has more active rows."""
    tables = [t for t, i in model.tables.items() if not i["is_link"]]
    if len(tables) != 1 or not any(ep.get("role") == "create" and ep.get("table") == tables[0] for ep in model.endpoints) or (
            set(ROOM_FIELDS) & set(model.tables[tables[0]]["fields"])):
        return None
    count = next((int(next(g for g in m.groups() if g)) for c in clauses for m in [_ROOM.search(fold(c))] if m), None)
    full = next((c for c in clauses if _FULL.search(fold(c))), None)
    if not count or full is None or count < 5:
        return None
    shown = _shown_text(full)
    return {"kind": "room", "table": tables[0], "target": tables[0], "fk": None, "field": None, "amount": None, "max": count, "status": status,
            "message": shown if shown else "It is full." if lang == "en" else "Yer kalmadı."}


_PER_USER = re.compile(r"\b(?:users?|members?|customers?|students?|patients?|each|per|kullanici\w*|uye\w*|musteri\w*|ogrenci\w*|hasta\w*|kisi\w*)\b")


def _limit_table(model, words: List[str], clause: str) -> Optional[str]:
    """The link table a "at most 3 <words>" sentence is about: the links to the named thing, or itself."""
    for word in reversed(words):
        table = model.resolve_table(word)
        if table is None:
            for name in model.tables:
                stem = re.sub(r"(?:lar|ler|larim|lerim)$", "", fold(TABLE_LABELS.get(name) or ""))
                own = re.sub(r"(?:lar|ler)$", "", name)
                if (len(stem) >= 3 and word.startswith(stem)) or (own != name and len(own) >= 3 and word.startswith(own)):
                    table = name
                    break
        if table is None:
            continue
        links = [t for t in model.links_to(table) if model.tables[t]["visibility"] == "private"]
        if links:
            return next((t for t in links if model.tables[t]["exclusive"]), links[0])
        if model.tables[table]["visibility"] == "private" and (model.tables[table]["is_link"] or _PER_USER.search(clause)):
            return table  # "a user can have at most 2 active appointments"
    return None


# ------------------------------------------------------------------ the check itself
# Source of the function the generated backend and the smoke test's samples share (kept free of imports).
CHECK_SOURCE = '''def {name}(rule, data):
    """True when data breaks the rule ("Rating must be between 1 and 5")."""
    kind, value = rule["kind"], data.get(rule["field"])
    if value is None or str(value).strip() == "":
        return kind == "required"
    text = str(value).strip()
    if kind == "range":
        try:
            number = float(value)
        except (TypeError, ValueError):
            return True
        low, high = rule.get("min"), rule.get("max")
        if low is not None and (number < low or (rule.get("above") and number == low)):
            return True
        return high is not None and number > high
    if kind == "max_length":
        return len(text) > rule["max"]
    if kind == "min_length":
        return len(text) < rule["min"]
    if kind == "digits":
        return not text.isdigit() or len(text) != rule["count"]
    if kind == "length":
        return len(text) != rule["count"]
    if kind == "one_of":
        return text.casefold() not in [str(v).casefold() for v in rule["values"]]
    if kind == "email":
        name, at, host = text.partition("@")
        return not (name and at and "." in host.strip(".") and " " not in text)
    if kind in ("date", "not_past"):
        try:
            day = date.fromisoformat(text[:10])
        except ValueError:
            return True
        return kind == "not_past" and day < date.today()
    if kind == "after":
        other = str(data.get(rule["than"]) or "").strip()
        return bool(other) and text <= other
    return False
'''


def check_source(name: str) -> str:
    return CHECK_SOURCE.replace("{name}", name)


def describe(rules: List[Dict[str, Any]], limits: List[Dict[str, Any]],
             guards: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    """One line per rule for the Backend agent: 'reviews.rating: between 1 and 5, else 400 "..."'."""
    out = []
    for r in rules:
        low, high = r.get("min"), r.get("max")
        what = {"required": "required (not empty)", "max_length": f"at most {high} characters",
                "min_length": f"at least {low} characters", "digits": f"exactly {r.get('count')} digits",
                "length": f"exactly {r.get('count')} characters", "email": "a valid email", "date": "a valid date (YYYY-MM-DD)",
                "unique": "unique", "not_past": "not in the past", "one_of": f"one of {r.get('values')}", "after": f"after {r.get('than')}",
                "range": (f"between {low} and {high}" if low is not None and high is not None else
                          f"at most {high}" if low is None else
                          f"greater than {low}" if r.get("above") else f"at least {low}")}[r["kind"]]
        out.append(f'{r["table"]}.{r["field"]}: {what}, else HTTPException({r["status"]}, "{r["message"]}")')
    for limit in limits:
        out.append(f'{limit["table"]}: at most {limit["max"]} active rows per user, else '
                   f'HTTPException({limit["status"]}, "{limit["message"]}")')
    for g in guards or []:
        if g["kind"] == "room":
            out.append(f'at most {g["max"]} active {g["table"]} rows in total, else HTTPException({g["status"]}, "{g["message"]}")')
            continue
        if g["kind"] == "overlap":
            out.append(f'two active {g["table"]} rows of one {singular(g["target"])} never overlap ({g["from"]} < other.{g["to"]} and '
                       f'{g["to"]} > other.{g["from"]}), else HTTPException({g["status"]}, "{g["message"]}")')
            continue
        what = {"capacity": f'active {g["table"]} of one {singular(g["target"])} never exceed {g["target"]}.{g["field"]}',
                "stock": f'a new {g["table"]} row needs enough {g["target"]}.{g["field"]} and lowers it',
                "in_use": f'a {singular(g["target"])} with active {g["table"]} rows cannot be deleted'}[g["kind"]]
        out.append(f'{what}, else HTTPException({g["status"]}, "{g["message"]}")')
    return out

"""
12 Dec (S5): user roles. "Only admins can add or delete books", "(admin only)", "sadece yönetici kitap ekleyebilsin":

- read_roles(requirement, contract): contract["roles"] = {"name": "admin", "other": "user", "status": 403, "message": ...,
  "assign": "first" (the first user who signs up is the admin) | "sent" (the sign-up body has a role field) |
  "seed" (the document gives the admin's account), "field": "role", "seed": {...} | None,
  "only": [{"method", "path", "message"}], "sees_all": [private tables whose every row the admin sees]}.
- with_roles(code, contract): the skeleton's plumbing refuses everybody else with 403 before the endpoint runs, so the
  rule holds whoever wrote the endpoint (agent or Master).
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from src.master.app_model import auth_paths, build_app_model, ident, TABLE_LABELS, singular
from src.master.spec_reader import fold, language, same_writing, scope_text

_ADMIN = r"(?:admin(?:istrator|istrators|s|ler|lar|ler?in)?|yonetici(?:ler|nin|lerin)?|librarians?|kutuphaneci(?:ler)?|managers?|moderators?|moderator(?:ler)?)"
_OTHER = (r"(?:(?:normal |regular |ordinary |standard |other |registered |diger |kayitli )*(?:users?|members?|customers?|students?|visitors?|readers?|guests?"
          r"|kullanici(?:lar)?|uye(?:ler)?|musteri(?:ler)?|ogrenci(?:ler)?|ziyaretci(?:ler)?|okuyucu(?:lar)?|herkes|everyone|anyone|everybody))")
_WHO = re.compile(rf"\b(?:(?P<admin>{_ADMIN})|(?P<other>{_OTHER}))\b")
# one endpoint says it itself: "(admin only)", "| Admin |", "Auth: admin", "requires admin"
_MARKED = re.compile(rf"[(\[|]\s*\**(?:only |for |sadece |yalniz(?:ca)? )?{_ADMIN}\**(?:[ -](?:only|role|rolu|yetkisi|user|token|required|gerekli))*\s*[)\]|]"
                     rf"|\b{_ADMIN}[ -](?:only\b|(?:role |access |rights |privileges? )?(?:is |are )?(?:required|needed)|yetkisi (?:gerekli|gerekir|ister))"
                     rf"|\b(?:requires?|needs?) (?:an? |the )?{_ADMIN}\b|\b(?:auth\w*|roles?|access|permissions?|yetki|rol)\s*:\s*{_ADMIN}\b")
_VERBS = (
    ("create", r"\b(?:add\w*|creat\w*|insert\w*|publish\w*|register new|ekle\w*|olustur\w*|yayinla\w*|tanimla\w*)\b"),
    ("update", r"\b(?:edit\w*|updat\w*|chang\w*|modif\w*|duzenle\w*|guncelle\w*|degistir\w*)\b"),
    ("delete", r"\b(?:delet\w*|remov\w*|sil(?:e\w*|sin\w*|me\w*|ip|mek|ebil\w*|inir|er|inmesi)?|kaldir\w*)\b"),
    ("manage", r"\b(?:manag(?:e|es|ed|ing) (?!system|panel)|maintain\w*|yonet(?:ir|sin|ebil\w*|mek|ebilir|ebilsin)\w*)"),
    ("see_all", r"\b(?:see|view|list|access|gor\w*|listele\w*)\b(?=[^,;.]{0,25}\b(?:all|every|tum|butun|herkesin)\b)"
                r"|\b(?:all|every|tum|butun|herkesin)\b(?=[^,;.]{0,40}\b(?:see|view|gor\w*|listele\w*)\b)"),
)
_VERBS = tuple((k, re.compile(p)) for k, p in _VERBS)
_CANNOT = re.compile(r"\b(?:can ?not|can't|must not|may not|not allowed|\w+(?:emez|amaz|emesin|amasin|emezler|amazlar))\b")
_FIRST = re.compile(rf"\b(?:first|ilk)\b[^.;]{{0,40}}\b{_ADMIN}\b")
_SEED = (re.compile(r"\b([\w.\-]*admin[\w.\-]*(?:@[\w.\-]+\w)?)\s*/\s*([^\s,;)\"'`]{4,})"),
         re.compile(r"(?:user ?name|e-?mail|kullan\w+ ad\w+|e-?posta)\W{1,6}([\w.\-]*admin[\w.\-]*(?:@[\w.\-]+\w)?)\W{1,6}(?:(?:and|ve|with|the)\s+)*(?:password|parola|\S?ifre)\W{1,6}([^\s,;)\"'`]{4,})", re.I))
ROLE_FIELDS = ("role", "rol", "user_role", "user_type", "kullanici_tipi", "account_type")


# 12 Dec (real model run): "Task Manager API" is the app's name; its users could not add a task (403, managers only)
_APP_NAME = re.compile(r"(?i)\b(?:(?:tasks?|to-?dos?|passwords?|files?|contacts?|expenses?|inventory|notes?|recipes?|books?|budget|habits?|movies?|events?|stock|time"
                       r"|documents?|bookmarks?|collection|playlist|schedule|finance|money|appointments?|reservations?|products?|orders?|courses?|grades?)"
                       r"[ -](?:managers?|administrator|moderator)\b(?! (?:can|may|must|should|is|are|has|role|only|account)\b)"
                       r"|\w+[ -](?:manager|administrator)(?= (?:api|apps?|application|system|tool|project|website|web|program|service|software|specification)\b))")


def _named_tables(model, folded: str) -> List[str]:
    out = []
    for table in model.tables:
        words = {table.replace("_", " "), singular(table).replace("_", " ")}
        label = fold(TABLE_LABELS.get(table) or "")
        if len(label) > 3:
            words.add(re.sub(r"(?:lar|ler|larim|lerim)$", "", label))
        if any(re.search(r"\b" + re.escape(w) + r"\w{0,5}\b", folded) for w in words if len(w) > 2):
            out.append(table)
    return out


def _segments(sentence: str) -> List[Tuple[str, str]]:
    """"Admins can add books, members can borrow them" -> [("admin", "admins can add books, "), ("other", ...)]."""
    marks = list(_WHO.finditer(sentence))
    marks = [m for i, m in enumerate(marks) if i == 0 or m.lastgroup != marks[i - 1].lastgroup]
    out = []
    for i, m in enumerate(marks):
        # "Books can be deleted by admins only", "Kitap ekleme işlemini sadece yönetici yapar": the action comes first
        before = sentence[:m.start()]
        action_first = i == 0 and re.search(r"\b(?:only|by|sadece|yalniz\w*)(?: (?:the|an?|by|for))*\s*$", before)
        end = marks[i + 1].start() if i + 1 < len(marks) else None
        out.append(("admin" if m.group("admin") else "other", sentence[0 if action_first else m.start():end]))
    return out


def acts_as_subject(part: str) -> bool:
    """"The manager can edit ..." is a rule; "manager (text), phone: editing an employee ..." lists a field."""
    return not re.search(rf"\b{_ADMIN}\s*(?:\(|:\s*(?:text|string|integer|metin))", part)


def _word(text: str, default: str) -> str:
    """The role's name as the document writes it ("admin", "librarian", "yönetici")."""
    for m in re.finditer(r"[\w\u00c0-\u024f]+", text):
        if re.fullmatch(_ADMIN, fold(m.group(0))):
            word = m.group(0).lower()
            if fold(word).startswith("admin"):
                return "admin"
            word = re.sub(r"(?:lerin|larin|ler|lar|nin)$", "", word)
            return word[:-1] if word.endswith("s") else word
    return default


def read_roles(requirement: str, contract: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The requirement's admin rule (see the module docstring), or None."""
    contract = contract if isinstance(contract, dict) else {}
    model = build_app_model(contract)
    text = _APP_NAME.sub("app", scope_text(requirement))
    if not model.auth or not re.search(rf"\b{_ADMIN}\b", fold(text)):
        return None
    signing = {p.rstrip("/") for p in auth_paths(contract) or ()}
    raw = [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict) and str(ep.get("path") or "").rstrip("/") not in signing]
    english = contract.get("lang", language(requirement)) == "en"
    only: Dict[Tuple[str, str], Optional[str]] = {}
    general = None  # the 403 text of one endpoint is used for the others too
    for ep in raw:
        refused = next((str(m.get("message")) for m in ep.get("messages") or [] if m.get("status") == 403
                        and re.search(rf"\b{_ADMIN}\b|\bpermission|\bforbidden|\byetki", fold(m.get("message")))), None)
        about_role = refused and re.search(rf"\b{_ADMIN}\b", fold(refused))
        if about_role or _MARKED.search(_APP_NAME.sub("app", fold(ep.get("spec") or ""))):
            only[(str(ep.get("method")).upper(), str(ep.get("path")))] = refused
        general = general or refused

    def targets(act: str, tables: List[str]) -> List[Tuple[str, str]]:
        acts = ("create", "update", "delete") if act == "manage" else (act,)
        return [(ep["method"], ep["path"]) for ep in model.endpoints if ep.get("table") in tables and ep.get("role") in acts]

    granted, sees_all, last = set(), [], []
    for sentence in re.split(r"\n+|(?<=[.!?;])\s+(?=\S)", text):
        folded = re.sub(r"\s+", " ", fold(sentence))
        if re.search(r"\b(?:get|post|put|patch|delete) /", same_writing(folded)) or not _WHO.search(folded):
            continue
        whole = _named_tables(model, folded)
        for who, part in _segments(folded):
            acts = [k for k, p in _VERBS if p.search(part)]
            if not acts:
                continue
            named = _named_tables(model, part) or whole or last  # "Only admins can add books. They can also delete them."
            last = named or last
            if who == "admin" and not acts_as_subject(part):
                continue
            links = {t for t in named if model.tables[t]["links"]}
            main = [t for t in named if t not in links] or named
            forbidden = bool(_CANNOT.search(part))
            for act in acts:
                if act == "see_all":
                    if who == "admin":
                        sees_all += [t for t in named if model.tables[t]["visibility"] == "private"]
                    continue
                keys = targets(act, named if len(named) == len(links) else main)
                if who == "admin" and not forbidden or who == "other" and forbidden:
                    for key in keys:
                        only.setdefault(key, None)
                elif who == "other":
                    granted.update(keys)
    for key in granted:  # "Users can add reviews."
        if only.get(key) is None:
            only.pop(key, None)
    if not only and not sees_all:
        return None
    name = _word(text, "admin")
    sign_up = next((ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)
                    and str(ep.get("path") or "").rstrip("/") == (model.auth_paths or ("",))[0]), {})
    field = next((ident(x) for x in sign_up.get("request") or [] if ident(x) in ROLE_FIELDS), None)
    seed = next((m for p in _SEED for m in [p.search(text)] if m), None)
    default = f"Only {name}s can do this." if english else f"Bu işlemi yalnızca {name} yapabilir."
    shown = next((str(v) for ep in contract.get("endpoints") or [] if isinstance(ep, dict) for k, v in (ep.get("example") or {}).items()
                  if ident(k) in ROLE_FIELDS and isinstance(v, str) and fold(v) != fold(name)), None) if contract.get("spec") else None
    listed = re.search(rf"\b(?:roles?|roller)\b[^.\n]{{0,20}}?[:(]\s*[^.\n]*?\b({_OTHER})\b", fold(text))
    return {"name": name, "other": shown or (re.sub(r"(?:lar|ler|s)$", "", listed.group(1)) if listed else "user" if english else "kullanici"),
            "status": 403, "message": general or default,
            "assign": "first" if _FIRST.search(fold(text)) else "sent" if field else "seed" if seed else "first",
            "field": field or "role", "seed": {"identity": seed.group(1), "password": seed.group(2).rstrip(".")} if seed else None,
            "only": [{"method": m, "path": p, "message": text_ or general or default} for (m, p), text_ in only.items()],
            "sees_all": list(dict.fromkeys(sees_all))}


def describe_roles(roles: Optional[Dict[str, Any]]) -> str:
    """One paragraph for the agents' task descriptions."""
    if not roles:
        return ""
    who = {"first": f"the first user who signs up gets the role '{roles['name']}', everybody after that '{roles['other']}'",
           "sent": f"sign-up sends \"{roles['field']}\": '{roles['name']}' or '{roles['other']}'",
           "seed": f"the {roles['name']} account already exists ({(roles.get('seed') or {}).get('identity')} / "
                   f"{(roles.get('seed') or {}).get('password')}), everybody who signs up is '{roles['other']}'"}[roles["assign"]]
    routes = ", ".join(f"{x['method']} {x['path']}" for x in roles["only"])
    return f" Roles: {who}." + (f" The {roles['name']} sees every row of {', '.join(roles['sees_all'])}." if roles.get("sees_all") else "") + (
        f" Only the {roles['name']} may call {routes}; everybody else gets HTTP {roles['status']}." if routes else "")


_BLOCK = '''ADMIN = <name>
ADMIN_ONLY = <only>  # (method, address, answer to everybody else)
ADMIN_ACCOUNT = <seed>


def _new_role(sent: Any = None) -> str:
    """The role of a user who signs up."""
    if <assign> == "sent":
        return ADMIN if str(sent or "").strip().lower() == ADMIN.lower() else str(sent or "").strip() or <other>
    first = <assign> == "first" and not query("SELECT id FROM users LIMIT 1")
    return ADMIN if first else <other>


@app.middleware("http")
async def _roles(request, call_next):  # runs before every endpoint
    for method, address, message in ADMIN_ONLY:
        if request.method == method and re.fullmatch(address, request.url.path.rstrip("/") or "/"):
            try:
                user = current_user(request.headers.get("authorization"))
            except HTTPException as exc:
                return <error_401>
            if str(user.get("role") or "").lower() != ADMIN.lower():
                return <error_403>
            break
    return await call_next(request)


def _admin_account():
    """The administrator's account the requirement gives."""
    if ADMIN_ACCOUNT and not query("SELECT id FROM users WHERE username = ?", (ADMIN_ACCOUNT[0],)):
        hashed = hashlib.sha256(ADMIN_ACCOUNT[1].encode()).hexdigest()
        insert("users", {"username": ADMIN_ACCOUNT[0], <identity>: ADMIN_ACCOUNT[0], "password_hash": hashed, "password": hashed, "role": ADMIN})


_admin_account()
'''


def with_roles(code: str, contract: Dict[str, Any]) -> str:
    """The skeleton with the role column, the role a new user gets and the 403 for everybody but the admin."""
    roles = contract.get("roles")
    if not roles or "def current_user(" not in code or "_init_db()\n\n\n" not in code:
        return code
    only = [(x["method"], re.sub(r"\\\{[^/]*?\\\}", "[^/]+", re.escape(x["path"].rstrip("/"))), x["message"]) for x in roles["only"]]
    spec = "_error_body" in code
    identity = str((contract.get("auth") or {}).get("identity") or "username")
    seed = roles.get("seed")
    block = _BLOCK
    for mark, value in (("<name>", repr(roles["name"])), ("<only>", repr(only)), ("<other>", repr(roles["other"])),
                        ("<assign>", repr(roles["assign"])), ("<identity>", repr(identity)),
                        ("<seed>", repr((seed["identity"], seed["password"])) if seed and roles["assign"] == "seed" else "None"),
                        ("<error_401>", "await _error_body(request, exc)" if spec else 'JSONResponse({"detail": exc.detail}, 401)'),
                        ("<error_403>", f"await _error_body(request, HTTPException({roles['status']}, message))" if spec
                         else f'JSONResponse({{"detail": message}}, {roles["status"]})')):
        block = block.replace(mark, value)
    code = code.replace("import hashlib\n", "import hashlib\nimport re\n", 1)
    if not re.search(r"(?m)^from fastapi\.responses import .*JSONResponse", code):
        code = code.replace("from fastapi.responses import FileResponse, HTMLResponse\n",
                            "from fastapi.responses import FileResponse, HTMLResponse, JSONResponse\n", 1)
    columns = re.search(r'    for column in \(([^)]*)\):  # schema\.sql may have', code)
    if columns and "'role'" not in columns.group(1) and '"role"' not in columns.group(1):
        code = code[:columns.end(1)] + ', "role"' + code[columns.end(1):]
    code = code.replace('"password_hash": hashed, "password": hashed})', '"password_hash": hashed, "password": hashed, "role": _new_role()})', 1)
    sent = f'data.get({roles["field"]!r})' if roles["assign"] == "sent" else ""
    code = code.replace('dict(data, password_hash=hashed, password=hashed)', f'dict(data, password_hash=hashed, password=hashed, role=_new_role({sent}))', 1)
    return code.replace("_init_db()\n\n\n", "_init_db()\n\n\n" + block + "\n\n", 1)

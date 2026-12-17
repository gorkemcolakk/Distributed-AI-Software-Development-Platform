"""
S5 (Eren Görkem Çolak, 4 Dec): the Master completes the planner's contract before any agent sees it.

The planner (qwen2.5:7b) writes a good contract most of the time, but every distributed test so far showed a
gap the agents could not repair later: the event app had no "attend" table (2 Dec), the book club lost its
reviews (30 Nov), a library had borrowing but no return, a to-do app had no way to mark a task done. Each gap
became a missing button in the delivered app. And when the planner failed (Ollama off, cut JSON) there was no
contract at all, so nothing could run.

This module is deterministic (no model call) and runs on every plan:

- kind: "data" (an app that stores records, the usual case) or "tool" (a game, calculator, converter, timer
  that runs in the page and stores at most its results). The planner says it; the requirement's words can
  correct an obvious miss ("hesap makinesi", "oyun" with no records to keep).
- data apps always have sign up / log in, a list and an add endpoint for every main table, a "my list" for
  every private link table, and the actions the requirement names: borrow / return (iade), join / cancel
  (iptal), complete (tamamla), rate / comment (puan, yorum), search (ara), delete (sil), edit (düzenle).
  Tables the endpoints need (loans for "borrow") are declared, so the Database agent creates them too.
- tool apps get one results table (scores of a game, history of a calculator) and no sign-in unless the
  requirement asks for users.
- fallback_contract(): a working plan when the planner gave nothing usable.

Everything is capped (entities, endpoints) so the small worker models still fit their context windows.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional, Tuple

from src.master import spec_reader, spec_rules
from src.master.app_model import (AUTH_TABLES, LOGIN_SEGMENTS, PASSWORD_FIELDS, PREFIX_SEGMENTS, REGISTER_SEGMENTS, PRIVATE_TABLES, PUBLIC_LINK_TABLES, STATE_FIELD, STATE_FIELD_NAMES,
                                  build_app_model, ident, is_account_entity, password_field, repeats_password, route_key, RESERVED, SAFE_FIELDS, safe_field, safe_table, singular, table_label)

MAX_ENTITIES = 6          # 5 from the planner + one the requirement's words need (loans, reviews...)
MAX_ENDPOINTS = 12        # besides POST /register and POST /login
AUTH_PATHS = ("/register", "/login")

_FOLD = str.maketrans({"ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g", "ü": "u", "Ü": "u",
                       "ö": "o", "Ö": "o", "ç": "c", "Ç": "c", "â": "a", "Â": "a", "î": "i", "û": "u"})


def fold(text: Any) -> str:
    """Lower case without Turkish letters, so 'İade', 'iade' and 'IADE' all read 'iade'."""
    return str(text or "").translate(_FOLD).lower()


def _words(*patterns: str) -> "re.Pattern[str]":
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b")


# Matched on fold()ed text. Turkish verbs take suffixes: 'iade edebilmeli', 'silinsin', 'katılabilmeli'.
TOOL_WORDS = _words(r"oyun\w*", r"game\w*", r"hesap makinesi\w*", r"calculator\w*", r"hesaplayici\w*",
                    r"hesaplama arac\w*", r"donusturucu\w*", r"cevirici\w*", r"converter\w*", r"kronometre\w*",
                    r"stopwatch\w*", r"zamanlayici\w*", r"timer\w*", r"pomodoro\w*", r"geri sayim\w*",
                    r"bulmaca\w*", r"puzzle\w*", r"xox", r"tic.?tac.?toe", r"sudoku\w*", r"zar at\w*", r"dice",
                    r"quiz\w*", r"bilgi yarismasi\w*", r"yilan\w*", r"snake", r"hafiza oyun\w*",
                    r"vucut kitle\w*", r"bmi", r"sifre olusturucu\w*", r"password generator", r"metronom\w*",
                    r"cizim\w*", r"drawing", r"piyano\w*", r"tas kagit makas", r"adam asmaca", r"hangman",
                    r"yazi tura\w*", r"para atma\w*", r"para at", r"coin ?flip\w*", r"flip a coin", r"zar", r"zarlar\w*",
                    r"sayi tahmin\w*", r"tahmin oyun\w*", r"vki", r"eslestirme oyun\w*", r"trivia")
GAME_WORDS = _words(r"oyun\w*", r"game\w*", r"bulmaca\w*", r"puzzle\w*", r"xox", r"tic.?tac.?toe", r"sudoku\w*",
                    r"quiz\w*", r"bilgi yarismasi\w*", r"yilan\w*", r"snake", r"tahmin\w*", r"zar at\w*",
                    r"tas kagit makas", r"adam asmaca", r"hangman")
TWO_PLAYER_WORDS = _words(r"xox", r"tic.?tac.?toe", r"iki kisilik", r"iki oyunculu", r"two.?player\w*",
                          r"2 kisilik", r"2 oyunculu")
# Things that are played or used, never records to manage: these make a tool even next to record words
PLAY_WORDS = _words(r"oyna(?!t)\w*", r"play(?!list)\w*", r"xox", r"tic.?tac.?toe", r"sudoku\w*", r"yilan oyun\w*", r"snake game",
                    r"adam asmaca", r"hangman", r"tas kagit makas", r"hafiza oyun\w*", r"memory game",
                    r"bulmaca\w*", r"puzzle\w*", r"hesap makinesi\w*", r"calculator\w*", r"kronometre\w*",
                    r"pomodoro\w*", r"birim donusturucu\w*", r"unit converter", r"yazi tura\w*", r"para atma\w*", r"para at",
                    r"coin ?flip\w*", r"flip a coin", r"zar at\w*", r"dice roll\w*", r"sayi tahmin\w*")
RECORD_WORDS = _words(r"kayit\w*", r"ekle\w*", r"listele\w*", r"yonetim\w*", r"yonet\w*", r"takip\w*",
                      r"sistem\w*", r"stok\w*", r"siparis\w*", r"randevu\w*", r"rezervasyon\w*", r"odunc\w*",
                      r"kullanici\w*", r"musteri\w*", r"urun\w*", r"envanter\w*", r"kitap\w*", r"ogrenci\w*",
                      r"personel\w*", r"hasta\w*", r"etkinlik\w*", r"tarif\w*", r"crud", r"database",
                      r"veritaban\w*", r"inventory", r"booking\w*", r"library")
USER_WORDS = _words(r"giris yap\w*", r"oturum ac\w*", r"kayit ol\w*", r"uye ol\w*", r"uyelik\w*", r"kullanici\w*",
                    r"login", r"log in", r"sign ?up", r"sign ?in", r"register\w*", r"hesap ac\w*",
                    r"hesab\w* olustur\w*", r"profil\w*")
BORROW_WORDS = _words(r"odunc\w*", r"borrow\w*", r"lend\w*", r"loan\w*")
RENT_WORDS = _words(r"kirala\w*", r"kiralik\w*", r"rent\w*")
RETURN_WORDS = _words(r"iade\w*", r"geri ver\w*", r"geri getir\w*", r"teslim et\w*", r"return\w*",
                      r"give back")
JOIN_WORDS = _words(r"katil\w*", r"join\w*", r"attend\w*", r"enrol\w*", r"abone ol\w*")
# "kursa kaydolsun" / "etkinliğe kayıt olabilsin" is about the course, "siteye kaydolsun" about the account
ENROLL_WORDS = _words(r"(?:kurs|ders|etkinli|egitim|atolye|seminer|turnuva|kulub|kulup)\w* (?:kaydol\w*|kayit ol\w*)", r"enrol\w*")
CAPACITY_WORDS = _words(r"kontenjan\w*", r"kapasite\w*", r"capacity", r"capacities")
ORDER_WORDS = _words(r"siparis\w*", r"satin al\w*", r"(?<!in )(?<!alphabetical )orders?(?! (?:to|by))", r"purchase\w*", r"buy")
# 12 Dec: "başlangıç ve bitiş tarihi girsin", "with start and end dates", "check-in and check-out"
PERIOD_WORDS = re.compile(r"\bbaslangic\w*\b.{0,30}\bbitis\w*|\bstart(?:ing|s)?\b.{0,30}\bend(?:ing|s)?\b|\bcheck.?in\b.{0,30}\bcheck.?out\b"
                          r"|\btarih aralig\w*|\bdate range|\bbetween (?:two )?dates\b|\bfrom date\b.{0,20}\bto date\b|\bgiris\b.{0,10}\bcikis tarih\w*")
LEAVE_WORDS = _words(r"leaves?", r"left", r"exits?", r"checks? out", r"ayril\w*", r"cikis yap\w*", r"cikar\w*", r"cikinca", r"ciksin")
CANCEL_WORDS = _words(r"iptal\w*", r"vazgec\w*", r"cancel\w*")
COMPLETE_WORDS = _words(r"tamamla\w*", r"bitir\w*", r"bitti\w*", r"yapildi\w*", r"complete\w*", r"done",
                        r"mark\w* as")
REVIEW_WORDS = _words(r"yorum\w*", r"degerlendir\w*", r"review\w*", r"comment\w*", r"puan ver\w*",
                      r"puanla\w*", r"oyla\w*", r"yildiz\w*", r"rate", r"rating\w*")
SEARCH_WORDS = _words(r"arama\w*", r"ara", r"arayabil\w*", r"aranabil\w*", r"aransin", r"aranir",
                      r"search\w*", r"filtre\w*", r"bulabil\w*", r"sorgula\w*")
DELETE_WORDS = _words(r"sil", r"silebil\w*", r"silme\w*", r"silin\w*", r"silsin", r"kaldir\w*", r"delete\w*",
                      r"remove\w*")
EDIT_WORDS = _words(r"duzenle\w*", r"guncelle\w*", r"degistir\w*", r"edit\w*", r"update\w*")
# A team / family / class shares its list; without these words a to-do list or a notebook is each user's own
TEAM_WORDS = _words(r"ekip\w*", r"takim\w*", r"team\w*", r"grup\w*", r"group\w*", r"paylas\w*", r"share\w*",
                    r"ortak\w*", r"herkes\w*", r"aile\w*", r"family", r"assign\w*", r"atan\w*", r"atay\w*",
                    r"ata", r"atama\w*", r"collaborat\w*", r"isbirli\w*", r"sinif\w*")

# Link tables named after the verb that makes them (loans -> POST /books/{id}/borrow). Verbs that are also
# sign-in words (register) are left out: POST /events/{id}/register would read as an auth endpoint.
LINK_VERBS = {"loans": "borrow", "borrowings": "borrow", "rentals": "rent", "attendances": "attend",
              "participations": "join", "enrollments": "enroll", "bookings": "book", "reservations": "reserve",
              "orders": "order", "likes": "like", "favorites": "favorite", "follows": "follow", "votes": "vote",
              "applications": "apply", "subscriptions": "subscribe", "adoptions": "adopt"}
BOOKING_TABLES = ("appointments", "reservations", "bookings", "orders", "tickets", "registrations", "enrollments",
                  "attendances", "participations", "applications", "memberships", "subscriptions", "rentals")
TASK_TABLES = ("tasks", "todos", "todo_items", "goals", "habits", "chores", "assignments", "items")
# Records one person keeps for themselves; the planner copies the prompt's "shared" example onto them
PERSONAL_TABLES = ("tasks", "todos", "todo_items", "chores", "notes", "expenses", "incomes", "transactions",
                   "budgets", "habits", "habit_logs", "diaries", "diary_entries", "journals", "journal_entries",
                   "reminders", "goals", "workouts", "meals")
# A yes/no "done" column: the page would show a text box to type "true" into
DONE_FIELDS = ("completed", "is_completed", "done", "is_done", "finished", "is_finished", "tamamlandi")
SQL_TO_CONTRACT = {"INTEGER": "integer", "REAL": "real", "TEXT": "text"}


def decide_kind(model_kind: Any, text: str) -> str:
    """'tool' for a game / calculator / converter that runs in the page, 'data' for an app that keeps records.
    The planner decides; the requirement's words only overrule an obvious miss."""
    said = fold(model_kind).strip()
    tool_hit, record_hit = bool(TOOL_WORDS.search(text)), bool(RECORD_WORDS.search(text))
    if PLAY_WORDS.search(text):
        return "tool"
    if said in ("tool", "game", "calculator", "utility", "arac", "oyun"):
        return "data" if record_hit and not tool_hit else "tool"
    if said in ("data", "crud", "records", "app", "application", "veri"):
        return "tool" if tool_hit and not record_hit else "data"
    return "tool" if tool_hit and not record_hit else "data"


# ------------------------------------------------------------------ small contract helpers
def _keys(contract: Dict[str, Any]) -> set:
    return {route_key(ep.get("method"), ep.get("path")) for ep in contract.get("endpoints") or []}


def _entity(contract: Dict[str, Any], table: str) -> Optional[Dict[str, Any]]:
    return next((e for e in contract.get("entities") or [] if ident(e.get("table") or e.get("name")) == table), None)


def _field_names(entity: Dict[str, Any]) -> List[str]:
    return [ident(f.get("name") if isinstance(f, dict) else f) for f in entity.get("fields") or []]


def _add_field(entity: Dict[str, Any], name: str, kind: str = "text"):
    if name not in _field_names(entity):
        entity.setdefault("fields", []).append({"name": name, "type": kind})


def _create_fields(info: Dict[str, Any]) -> List[str]:
    """What the user types to add a record: the table's own fields (not id, owner, state or timestamps)."""
    skip = {"id", "user_id", info.get("state_field")} | set(STATE_FIELD_NAMES)
    return [f for f in info["fields"] if f not in skip and not f.endswith(("_at", "_id"))][:8]


def _endpoint(method: str, path: str, description: str, request: Optional[List[str]] = None,
              response: Optional[str] = None) -> Dict[str, Any]:
    ep = {"method": method, "path": path, "description": description}
    if request:
        ep["request"] = list(request)
    if response:
        ep["response"] = response
    return ep


def _ensure_auth(contract: Dict[str, Any]):
    keys = _keys(contract)
    for path, desc, response in (("/register", "sign up", "User"), ("/login", "log in", "token")):
        if ("POST", path) not in keys:
            contract["endpoints"].append(_endpoint("POST", path, desc, ["username", "password"], response))


def _drop_auth(contract: Dict[str, Any]):
    contract["endpoints"] = [ep for ep in contract["endpoints"]
                             if str(ep.get("path") or "").rstrip("/") not in AUTH_PATHS]
    contract["entities"] = [e for e in contract["entities"]
                            if not is_account_entity(e.get("table") or e.get("name"), _field_names(e))]


def _non_auth(contract: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [ep for ep in contract["endpoints"] if str(ep.get("path") or "").rstrip("/") not in AUTH_PATHS]


def _cap(contract: Dict[str, Any], additions: List[Tuple[int, Dict[str, Any]]]):
    """The planner's endpoints first, then the Master's additions by priority, up to MAX_ENDPOINTS."""
    keys = _keys(contract)
    room = MAX_ENDPOINTS - len(_non_auth(contract))
    for _, ep in sorted(additions, key=lambda item: item[0]):
        key = route_key(ep["method"], ep["path"])
        if room <= 0 or key in keys:
            continue
        contract["endpoints"].insert(len(_non_auth(contract)), ep)
        keys.add(key)
        room -= 1


def _roles(model, table: str, roles: Tuple[str, ...], attr: str = "table") -> bool:
    return any(ep.get("role") in roles and ep.get(attr) == table for ep in model.endpoints)


# ------------------------------------------------------------------ data apps
def _add_link_entity(contract: Dict[str, Any], table: str, name: str, target: str, extra: List[Tuple[str, str]]):
    if _entity(contract, table) is not None or len(contract["entities"]) >= MAX_ENTITIES:
        return False
    fields = [{"name": f"{singular(target)}_id", "type": "integer"}, {"name": "user_id", "type": "integer"}]
    fields += [{"name": n, "type": k} for n, k in extra]
    contract["entities"].append({"name": name, "table": table, "fields": fields})
    return True


def _main_shared_table(model) -> Optional[str]:
    bases = [t for t, i in model.tables.items() if not i["is_link"]]
    shared = [t for t in bases if model.tables[t]["visibility"] == "shared"]
    return (shared or bases or [None])[0]


def _requirement_links(contract: Dict[str, Any], text: str) -> List[Tuple[int, Dict[str, Any]]]:
    """Link tables the requirement's verbs need and the planner left out (borrowing, joining, reviews)."""
    model = build_app_model(contract)
    target = _main_shared_table(model)
    if target is None or model.tables[target]["visibility"] != "shared":
        return []
    additions = []
    linked = model.links_to(target)
    exclusive = [t for t in linked if model.tables[t]["exclusive"]]
    membership = [t for t in linked if model.tables[t]["membership"]]
    path = f"/{target}/{{id}}"
    if (BORROW_WORDS.search(text) or RENT_WORDS.search(text)) and not exclusive:
        rent = bool(RENT_WORDS.search(text)) and not BORROW_WORDS.search(text)
        table, verb = ("rentals", "rent") if rent else ("loans", "borrow")
        if _add_link_entity(contract, table, table.title(), target,
                            [(STATE_FIELD, "text"), ("due_date", "text"), ("return_date", "text")]):
            additions += [(2, _endpoint("POST", f"{path}/{verb}", f"{verb} a {singular(target)}", None,
                                        singular(table).title())),
                          (2, _endpoint("GET", f"/{table}", f"the logged-in user's {table}", None,
                                        f"list of {singular(table).title()}"))]
    enroll = ENROLL_WORDS.search(text) and not membership and not exclusive and not BORROW_WORDS.search(text)
    if enroll and _add_link_entity(contract, "enrollments", "Enrollment", target, [(STATE_FIELD, "text")]):
        additions += [(2, _endpoint("POST", f"{path}/enroll", f"enroll in a {singular(target)}", None, "Enrollment")),
                      (2, _endpoint("GET", "/enrollments", "what the logged-in user enrolled in", None,
                                    "list of Enrollment"))]
    if JOIN_WORDS.search(text) and not enroll and not membership and not exclusive and not BORROW_WORDS.search(text):
        if _add_link_entity(contract, "participations", "Participation", target, [(STATE_FIELD, "text")]):
            additions += [(2, _endpoint("POST", f"{path}/join", f"join a {singular(target)}", None, "Participation")),
                          (2, _endpoint("GET", "/participations", "what the logged-in user joined", None,
                                        "list of Participation"))]
    # 12 Dec: "ürün sipariş etsin": an order is for one thing with a price or a stock, and says how many
    priced = {"price", "stock", "fiyat", "stok"} & set(model.tables[target]["fields"])
    if ORDER_WORDS.search(text) and priced and not linked and not any(
            t in model.tables for t in ("orders", "purchases", "sales", "order_items")):
        if _add_link_entity(contract, "orders", "Order", target, [("quantity", "integer"), (STATE_FIELD, "text")]):
            additions += [(2, _endpoint("POST", f"{path}/order", f"order a {singular(target)}", ["quantity"], "Order")),
                          (2, _endpoint("GET", "/orders", "the logged-in user's orders", None, "list of Order"))]
    has_review = any(t in PUBLIC_LINK_TABLES for t in model.tables) or any(
        f in ("rating", "comment", "review", "stars", "puan", "yorum") for i in model.tables.values() for f in i["fields"])
    if REVIEW_WORDS.search(text) and not has_review:
        if _add_link_entity(contract, "reviews", "Review", target, [("rating", "integer"), ("comment", "text")]):
            additions += [(3, _endpoint("POST", f"{path}/reviews", f"rate and comment a {singular(target)}",
                                        ["rating", "comment"], "Review")),
                          (3, _endpoint("GET", f"{path}/reviews", f"reviews of a {singular(target)}", None,
                                        "list of Review"))]
    return additions


def _core_endpoints(model) -> List[Tuple[int, Dict[str, Any]]]:
    """Every main table can be listed and added to; every link can be made and the user sees their own."""
    additions = []
    for table, info in model.tables.items():
        title = singular(table).title()
        if not info["is_link"]:
            if not _roles(model, table, ("create",)):
                additions.append((1, _endpoint("POST", f"/{table}", f"add a {singular(table)}",
                                               _create_fields(info), title)))
            if not _roles(model, table, ("list", "search", "mine")):
                additions.append((1, _endpoint("GET", f"/{table}", f"list {table}", None, f"list of {title}")))
            continue
        target = next(iter(info["links"].values()))
        made = _roles(model, table, ("link",), "link") or _roles(model, table, ("create",))
        if not made:
            verb = LINK_VERBS.get(table)
            extra = [f for f in _create_fields(info)]
            if verb:
                additions.append((2, _endpoint("POST", f"/{target}/{{id}}/{verb}", f"{verb} a {singular(target)}",
                                               extra, title)))
            else:
                additions.append((2, _endpoint("POST", f"/{target}/{{id}}/{table}",
                                               f"add a {singular(table)} to a {singular(target)}", extra, title)))
        listed = _roles(model, table, ("list", "search", "mine", "by_user")) or _roles(model, table, ("nested",), "link")
        if not listed:
            if info["visibility"] == "private":
                additions.append((2, _endpoint("GET", f"/{table}", f"the logged-in user's {table}", None,
                                               f"list of {title}")))
            else:
                additions.append((2, _endpoint("GET", f"/{target}/{{id}}/{table}", f"{table} of a {singular(target)}",
                                               None, f"list of {title}")))
    return additions


def _action_endpoints(model, text: str) -> List[Tuple[int, Dict[str, Any]]]:
    additions = []
    closed = {ep.get("table") for ep in model.endpoints if ep.get("role") == "close"} | \
             {ep.get("link") for ep in model.endpoints if ep.get("role") == "close_via"}
    if RETURN_WORDS.search(text):
        for table, info in model.tables.items():
            if info["exclusive"] and table not in closed:
                additions.append((4, _endpoint("POST", f"/{table}/{{id}}/return", f"return a {singular(table)}",
                                               None, singular(table).title())))
                closed.add(table)
    table = _main_shared_table(model)
    if LEAVE_WORDS.search(text) and len([t for t, i in model.tables.items() if not i["is_link"]]) == 1 and not any(
            i["is_link"] for i in model.tables.values()) and not any(
            ep.get("role") in ("delete", "close", "state") for ep in model.endpoints):
        additions.append((4, _endpoint("DELETE", f"/{table}/{{id}}", f"the {singular(table)} leaves")))  # 12 Dec: a car park
    if CANCEL_WORDS.search(text):
        candidates = [t for t, i in model.tables.items() if i["membership"] and t not in closed]
        candidates += [t for t in BOOKING_TABLES if t in model.tables and t not in closed and t not in candidates
                       and not model.tables[t]["exclusive"]]
        if candidates:
            table = candidates[0]
            additions.append((4, _endpoint("POST", f"/{table}/{{id}}/cancel", f"cancel a {singular(table)}", None,
                                           singular(table).title())))
    to_do = [t for t in ("tasks", "todos", "todo_items", "chores") if t in model.tables]
    if COMPLETE_WORDS.search(text) or to_do:  # a to-do list without "done" is not a to-do list
        stated = {ep.get("table") for ep in model.endpoints if ep.get("role") == "state"}
        # a team's shared task list is completed too, so task tables count whatever their visibility
        candidates = [t for t, i in model.tables.items() if (t in TASK_TABLES or i["visibility"] == "private")
                      and not i["exclusive"] and not i["membership"] and t not in PUBLIC_LINK_TABLES]
        candidates.sort(key=lambda t: (t not in TASK_TABLES, model.tables[t]["visibility"] != "private",
                                       model.tables[t]["is_link"]))
        if not COMPLETE_WORDS.search(text):
            candidates = [t for t in candidates if t in to_do]
        if candidates and candidates[0] not in stated:
            table = candidates[0]
            additions.append((5, _endpoint("POST", f"/{table}/{{id}}/complete", f"mark a {singular(table)} done",
                                           None, singular(table).title())))
    bases = [t for t, i in model.tables.items() if not i["is_link"]]
    if DELETE_WORDS.search(text):
        for table in bases:
            if not _roles(model, table, ("delete",)):
                additions.append((7, _endpoint("DELETE", f"/{table}/{{id}}", f"delete a {singular(table)}")))
    if EDIT_WORDS.search(text):
        for table in bases:
            if not _roles(model, table, ("update",)):
                additions.append((8, _endpoint("PUT", f"/{table}/{{id}}", f"edit a {singular(table)}",
                                               _create_fields(model.tables[table]), singular(table).title())))
    return additions


def _searchable(contract: Dict[str, Any], model, text: str):
    """'kitap arama' with only GET /books: the list endpoint also takes a query (?q=), no new endpoint."""
    if not SEARCH_WORDS.search(text) or any(ep.get("role") == "search" for ep in model.endpoints):
        return
    target = _main_shared_table(model)
    for ep in contract["endpoints"]:
        if (str(ep.get("method")).upper() == "GET" and route_key("GET", ep.get("path")) == ("GET", f"/{target}")
                and not ep.get("request")):
            ep["request"] = ["q"]
            ep["description"] = (ep.get("description") or f"list {target}") + " (q: search)"
            return


def _declare(contract: Dict[str, Any]):
    """Every table the endpoints use is an entity with its fields, visibility and Turkish label, so all agents
    (the Database agent's schema, the page, the tests) see the same tables."""
    model = build_app_model(contract)
    for table, info in model.tables.items():
        entity = _entity(contract, table)
        if entity is None:
            if len(contract["entities"]) >= MAX_ENTITIES + 1:
                continue
            entity = {"name": singular(table).title(), "table": table, "fields": []}
            contract["entities"].append(entity)
            for name, kind in info["fields"].items():
                _add_field(entity, name, SQL_TO_CONTRACT.get(kind, "text"))
        for fk in info["links"]:
            _add_field(entity, fk, "integer")
        if info.get("state_field") and not set(_field_names(entity)) & set(STATE_FIELD_NAMES):
            _add_field(entity, info["state_field"], "text")
        if "user_id" not in _field_names(entity) and model.auth:
            _add_field(entity, "user_id", "integer")
        entity["visibility"] = info["visibility"]
        entity["label"] = info["label"] if entity.get("label") is None else entity["label"]


# 4 Dec (live planner): "kitap ekleyebilsin" came back as books {id, title} - the model copied the prompt's
# example. A thin table of a well-known kind gets its usual fields, and its add form asks for them too.
DOMAIN_FIELDS = {
    "books": [("author", "text"), ("year", "integer")], "events": [("date", "text"), ("location", "text")],
    "tasks": [("due_date", "text")], "todos": [("due_date", "text")], "notes": [("content", "text")],
    "products": [("price", "real"), ("stock", "integer")], "recipes": [("ingredients", "text"), ("instructions", "text")],
    "appointments": [("date", "text"), ("note", "text")], "movies": [("year", "integer"), ("genre", "text")],
    "pets": [("species", "text"), ("age", "integer")], "courses": [("instructor", "text"), ("date", "text")],
    "classes": [("instructor", "text"), ("date", "text")], "rooms": [("capacity", "integer"), ("price", "real")],
    "vehicles": [("model", "text"), ("plate", "text")], "cars": [("model", "text"), ("plate", "text")],
    "expenses": [("amount", "real"), ("date", "text")], "posts": [("content", "text")],
    "customers": [("phone", "text"), ("email", "text")], "patients": [("phone", "text")],
    "students": [("number", "text")], "songs": [("artist", "text")], "employees": [("position", "text")],
    "doctors": [("specialty", "text")], "menu_items": [("price", "real")], "dishes": [("price", "real")],
}
TITLE_TABLES = ("books", "events", "tasks", "todos", "notes", "recipes", "movies", "posts", "courses", "classes",
                "songs", "jobs", "projects", "goals", "items")


def _own_fields(entity: Dict[str, Any]) -> List[str]:
    return [f for f in _field_names(entity) if f not in ("id", "user_id") and not f.endswith("_id")
            and f not in STATE_FIELD_NAMES]


def _enrich_fields(contract: Dict[str, Any], text: str = ""):
    model = build_app_model(contract)
    for entity in contract["entities"]:
        table = ident(entity.get("table") or entity.get("name"))
        info = model.tables.get(table)
        if info is None or info["is_link"]:
            continue
        own = _own_fields(entity)
        added = []
        if not own:
            name = "title" if table in TITLE_TABLES else "name"
            _add_field(entity, name, "text")
            added.append(name)
        if len(own) < 3:
            for name, kind in DOMAIN_FIELDS.get(table, []):
                # 11 Dec: only a field the requirement names ("due date"), never one it did not ask for
                if name not in _field_names(entity) and _named_in(name, text) and not any(
                        name in x.split("_") for x in own):  # not "plate" next to plate_number
                    _add_field(entity, name, kind)
                    added.append(name)
        if CAPACITY_WORDS.search(text) and table == _main_shared_table(model) and not any(
                f in spec_rules.ROOM_FIELDS for i in model.tables.values() for f in i["fields"]):
            _add_field(entity, "capacity", "integer")  # "kontenjan dolunca katılım alınmasın" needs the number
            added.append("capacity")
        if not added:
            continue
        for ep in contract["endpoints"]:
            found = model.endpoint(ep.get("method"), ep.get("path")) or {}
            if found.get("role") in ("create", "update") and found.get("table") == table:
                ep["request"] = list(dict.fromkeys(list(ep.get("request") or []) + added))


def _req_name(item: Any) -> str:
    return ident(item if isinstance(item, str) else (item or {}).get("name") if isinstance(item, dict) else item)


def _personal_tables(contract: Dict[str, Any], text: str):
    """4 Dec (live planner): a to-do app came back with tasks "shared" (copied from the prompt's books example),
    so every user would see everyone's tasks. A personal record stays private unless the requirement talks
    about a team / family / sharing."""
    if TEAM_WORDS.search(text):
        return
    for entity in contract["entities"]:
        table = ident(entity.get("table") or entity.get("name"))
        if table in PERSONAL_TABLES and str(entity.get("visibility") or "").lower() == "shared":
            entity["visibility"] = "private"


def _done_flag_to_action(contract: Dict[str, Any]):
    """4 Dec (live planner): "tamamlandı olarak işaretle" came back as tasks {completed} + PUT /tasks/{id}
    {completed}. On the page that is a text box to type "true" into. The flag becomes the state column
    (durum = 'tamamlandı', shown as a badge) and POST /tasks/{id}/complete (a 'Tamamla' button)."""
    model = build_app_model(contract)
    for entity in contract["entities"]:
        table = ident(entity.get("table") or entity.get("name"))
        flags = [f for f in _field_names(entity) if f in DONE_FIELDS]
        info = model.tables.get(table)
        if not flags or info is None or info["is_link"]:
            continue
        entity["fields"] = [f for f in entity["fields"] if ident(f.get("name")) not in flags]
        kept = []
        for ep in contract["endpoints"]:
            found = model.endpoint(ep.get("method"), ep.get("path")) or {}
            if found.get("table") == table and ep.get("request"):
                before = list(ep["request"])
                ep["request"] = [r for r in before if _req_name(r) not in flags]
                if found.get("role") == "update" and not ep["request"]:
                    continue  # it only marked the row done: POST /{table}/{id}/complete does that now
            kept.append(ep)
        contract["endpoints"] = kept
        if not any(e.get("role") == "state" and e.get("table") == table for e in model.endpoints):
            contract["endpoints"].append(_endpoint("POST", f"/{table}/{{id}}/complete",
                                                   f"mark a {singular(table)} done", None, singular(table).title()))


def _complete_data(contract: Dict[str, Any], text: str, no_auth: bool = False) -> Optional[Dict[str, Any]]:
    # 11 Dec: "No authentication is required" / "giriş yapmadan" means no sign-in screen, whatever the planner wrote
    if no_auth:
        _drop_auth(contract)
        for entity in contract["entities"]:  # nobody signs in, so nothing belongs to one user
            entity["visibility"] = "shared"
    else:
        _ensure_auth(contract)
        _personal_tables(contract, text)
    _done_flag_to_action(contract)
    _enrich_fields(contract, text)
    additions = _requirement_links(contract, text)
    model = build_app_model(contract)
    if not model.tables:
        return None  # nothing to store: the plan is unusable
    _cap(contract, additions)
    model = build_app_model(contract)
    _cap(contract, _core_endpoints(model))
    model = build_app_model(contract)
    _cap(contract, _action_endpoints(model, text))
    model = build_app_model(contract)
    _searchable(contract, model, text)
    _period_fields(contract, text)
    _declare(contract)
    return contract


def _period_fields(contract: Dict[str, Any], text: str):
    """12 Dec: a rental / booking "with start and end date" keeps both dates, so two of them can be compared."""
    if not PERIOD_WORDS.search(text):
        return
    model = build_app_model(contract)
    if any(a in i["fields"] and b in i["fields"] for i in model.tables.values() for a, b in spec_rules.PERIODS):
        return
    table = next((t for t in ("rentals", "reservations", "bookings") if t in model.tables and model.tables[t]["links"]), None)
    entity = _entity(contract, table) if table else None
    if entity is None:
        return
    for name in ("start_date", "end_date"):
        _add_field(entity, name, "text")
    for ep in contract["endpoints"]:
        found = model.endpoint(ep.get("method"), ep.get("path")) or {}
        if found.get("role") == "link" and found.get("link") == table or found.get("role") == "create" and found.get("table") == table:
            ep["request"] = list(dict.fromkeys(list(ep.get("request") or []) + ["start_date", "end_date"]))


# ------------------------------------------------------------------ tools
def _complete_tool(contract: Dict[str, Any], text: str) -> Dict[str, Any]:
    if USER_WORDS.search(text):
        _ensure_auth(contract)
    else:
        _drop_auth(contract)
    # 4 Dec (live planner): the calculator came back as POST /calculate {expression} -> result. A tool's logic
    # runs in the page; the backend only stores results, so endpoints of tables nobody declared are dropped.
    model = build_app_model(contract)
    declared = {t for t, i in model.tables.items() if not i["implied"]}
    contract["endpoints"] = [ep for ep in contract["endpoints"]
                             if str(ep.get("path") or "").rstrip("/") in AUTH_PATHS
                             or (model.endpoint(ep.get("method"), ep.get("path")) or {}).get("table") in declared]
    if not declared:
        if TWO_PLAYER_WORDS.search(text):
            table, name, fields = "games", "Game", [("player1", "text"), ("player2", "text"), ("winner", "text")]
        elif GAME_WORDS.search(text):
            table, name, fields = "scores", "Score", [("player_name", "text"), ("score", "integer")]
        else:
            table, name, fields = "results", "Result", [("input", "text"), ("result", "text")]
        contract["entities"] = [e for e in contract["entities"]
                                if is_account_entity(e.get("table") or e.get("name"), _field_names(e))]
        contract["entities"].append({"name": name, "table": table,
                                     "fields": [{"name": n, "type": k} for n, k in fields]})
    model = build_app_model(contract)
    first = next(iter(model.tables))
    info = model.tables[first]
    additions = []
    # the XOX plan saved {player1, player2} but never the winner: the save call carries every field
    for ep in contract["endpoints"]:
        found = model.endpoint(ep.get("method"), ep.get("path")) or {}
        if found.get("role") == "create" and found.get("table") == first:
            ep["request"] = list(dict.fromkeys(list(ep.get("request") or []) + _create_fields(info)))
    if not _roles(model, first, ("create",)):
        additions.append((1, _endpoint("POST", f"/{first}", f"save a {singular(first)}", _create_fields(info),
                                       singular(first).title())))
    if not _roles(model, first, ("list", "search", "mine")):
        additions.append((1, _endpoint("GET", f"/{first}", f"list saved {first}", None,
                                       f"list of {singular(first).title()}")))
    _cap(contract, additions)
    for entity in contract["entities"]:
        if not is_account_entity(entity.get("table") or entity.get("name"), _field_names(entity)):
            entity.setdefault("visibility", "shared")
    _declare(contract)
    return contract


# ------------------------------------------------------------------ written specifications
# 11 Dec: the instructor's sample brief states its API ("POST /api/books", "GET /api/books?search=<text>",
# "GET /api/books/recent") with status codes, bodies and messages. Then the contract is exactly that API:
# the document's paths (prefix kept), its request fields, nothing added (no sign-in unless the document has
# it, no extra fields, no borrow / delete / edit), and per endpoint what the document says about it.
QUERY_ONLY = ("search", "q", "query", "filter", "keyword", "term", "page", "limit", "offset", "sort", "order")
SPEC_ENDPOINT_KEYS = ("status", "errors", "envelope", "messages", "done_body", "example", "order", "limit", "stats", "sums", "groups",
                      "wrap", "public", "shape", "children", "spec", "rank", "search_on")


def _stripped_key(method: Any, path: Any) -> Tuple[str, str]:
    m, p = route_key(method, path)
    segs = [s for s in p.strip("/").split("/") if s]
    while segs and segs[0] in ("api", "v1", "v2"):
        segs = segs[1:]
    return m, "/" + "/".join(segs)


def _planner_match(spec_ep: Dict[str, Any], planner: List[Dict[str, Any]]) -> Dict[str, Any]:
    key = route_key(spec_ep["method"], spec_ep["path"])
    for ep in planner:
        if route_key(ep.get("method"), ep.get("path")) == key:
            return ep
    stripped = _stripped_key(spec_ep["method"], spec_ep["path"])
    for ep in planner:
        if _stripped_key(ep.get("method"), ep.get("path")) == stripped:
            return ep
    return {}


def _named_in(name: str, text: str) -> bool:
    """The field name (or its words: created_at -> 'created at') appears in the text."""
    folded = fold(text)
    return bool(re.search(r"\b" + re.escape(name) + r"\b", folded)
                or re.search(r"\b" + re.escape(name.replace("_", " ")) + r"\b", folded)
                or ("_" in name and re.search(r"\b" + re.escape(name.replace("_", "")) + r"\b", folded)))


def _english_labels(contract: Dict[str, Any]):
    """An English requirement gets English names on the page (the planner is told to write Turkish labels)."""
    for entity in contract.get("entities") or []:
        table = ident(entity.get("table") or entity.get("name"))
        entity["label"] = table.replace("_", " ").capitalize()
        for field in entity.get("fields") or []:
            if isinstance(field, dict):
                field.pop("label", None)


def _guess_type(name: str) -> str:
    if name == "id" or name.endswith("_id") or name in ("count", "quantity", "year", "age", "capacity", "stock", "yil",
                                                        "adet", "yas", "kapasite", "stok", "miktar", "sayfa_sayisi"):
        return "integer"
    if name in ("price", "amount", "total", "rating", "score_avg", "fiyat", "tutar", "ucret", "puan", "salary", "maas", "wage", "cost", "budget", "butce", "balance",
                "bakiye", "weight", "kilo", "gpa", "fee") or name.endswith(("_price", "_fiyati", "_amount", "_cost", "_fee", "_total")):
        return "real"
    return "text"


def _spec_auth(spec: Dict[str, Any], requirement: str) -> Optional[Dict[str, Any]]:
    """12 Dec: the document's own sign-in: its addresses (/api/auth/signup), what the user types (email,
    password, name) and what the answers look like. Adds the endpoint(s) the document forgot to name."""
    eps = spec["endpoints"]
    posts = [ep for ep in eps if ep["method"] == "POST" and "{" not in ep["path"]]

    def last(ep):
        return ep["path"].rstrip("/").rsplit("/", 1)[-1].lower()

    login = next((ep for ep in posts if last(ep) in LOGIN_SEGMENTS), None)
    register = next((ep for ep in posts if last(ep) in REGISTER_SEGMENTS), None)
    if register is None:  # POST /api/users {"username", "password"}: creating a user is signing up
        register = next((ep for ep in posts if ep is not login and last(ep) in ("users", "user", "accounts", "members")
                         and any(ident(r) in PASSWORD_FIELDS for r in ep.get("request") or [])), None)
    if login is None and register is None and not spec_reader.describes_sign_in(requirement):
        return None
    if spec["no_auth"] and login is None:
        return None
    known = login or register
    prefix = (known["path"].rsplit("/", 1)[0] if known else
              next((ep["path"][:m.end()] for ep in eps for m in [re.match(r"/api(?:/v\d+)?", ep["path"])] if m), ""))
    typed = [ident(r) for r in (known or {}).get("request") or []] or ["username", "password"]
    secret = password_field(typed)
    # the sign-in name is the username or e-mail when the body has one ({"name", "email", "password"})
    identity = (next((f for f in typed if re.search(r"user_?name|mail|posta|kullanici", f)), None)
                or next((f for f in typed if f != secret and not repeats_password(f)), "username"))
    for item, name in ((register, "register"), (login, "login")):
        if item is None:
            item = {"method": "POST", "path": f"{prefix}/{name}", "request": [identity, secret], "query": [],
                    "status": 201 if name == "register" else 200, "errors": [], "response_fields": []}
            eps.insert(0 if name == "register" else 1, item)
        if not item.get("request"):
            item["request"] = [identity, secret]
        if name == "register":
            register = item
        else:
            login = item
    signs_in_with = next((ident(f) for f in login["request"] if ident(f) != secret), identity)
    fields = list(dict.fromkeys([ident(f) for f in register["request"]] + [signs_in_with, secret]))
    def token_at(value, way=()):  # {"data": {"accessToken": "..."}}: where the answer has the token
        for k, v in (value.items() if isinstance(value, dict) else ()):
            if "token" in ident(k) and "type" not in ident(k) or ident(k) == "jwt":
                return [*way, k]
            found = token_at(v, (*way, k))
            if found:
                return found
        return None

    token = token_at(login.get("example"))
    if token and login.get("wrap"):
        token = [login["wrap"]["key"], *token]
    return {"register": register["path"].rstrip("/"), "login": login["path"].rstrip("/"), "identity": signs_in_with,
            "password": secret, "fields": fields, "token": token or ["token"]}


def declared_or_own(entity: Dict[str, Any], declared: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    return declared or [f for f in entity["fields"] if isinstance(f, dict)]


# 12 Dec: whose records a list shows, when the document's sentences or a Turkish table name say it
_ONLY_OWN = re.compile(r"\b(?:only|just|sadece|yalniz\w*)\b.{0,60}\b(?:own|kendi\w*)\b|\b(?:own|kendi\w*)\b.{0,60}\b(?:only|sadece|yalniz\w*)\b")
_PERSONAL_TR = ("randevu", "rezervasyon", "siparis", "gorev", "not", "harcama", "gider", "odunc", "hatirlatici", "sepet")


def _is_personal(table: str, requirement: str) -> bool:
    own = re.sub(r"(?:lar|ler)$", "", table)
    if own in _PERSONAL_TR:
        return True
    names = {table.replace("_", " "), singular(table).replace("_", " "), own.replace("_", " ")}
    for clause in re.split(r"[.\n;]", spec_reader.fold(requirement)):
        # "You can only edit your own posts." is about changing them: everybody may still read every post
        if re.search(r"\b(?:edit|update|delete|change|modify|remove|duzenle\w*|guncelle\w*|sil\w*|degistir\w*)\b", clause) and not re.search(
                r"\b(?:see|view|list|read|access|gor\w*|listele\w*|eris\w*)\b", clause):
            continue
        if _ONLY_OWN.search(clause) and any(re.search(r"\b" + re.escape(n), clause) for n in names if len(n) >= 3):
            return True
    return False


def _snake(name: Any) -> str:
    """"due_date" for "dueDate", "book_title" for "Book Title"."""
    text = str(name or "")
    return safe_field(fold(text if text.isupper() else re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)))


def _own_names(spec: Dict[str, Any]) -> Dict[str, str]:
    """12 Dec: a document may write its fields as "dueDate" or "ISBN". The tables, rules and helpers use due_date
    and isbn; the returned {"due_date": "dueDate"} brings the document's spelling back where a client sees it:
    the request bodies, the answers, the page and the smoke test."""
    names: Dict[str, str] = {}

    def snake(key: Any) -> Any:
        key = str(key)
        new = _snake(key)
        if new != key and not key.startswith("$"):
            names.setdefault(new, key)
        return new

    # ?limit=10&order=desc are the page's questions, not fields, unless a record has a field of that name
    sent = {str(k).lower() for ep in spec["endpoints"] for part in ("request" if ep.get("method") != "GET" else "", "response_fields", "example")
            for k in (ep.get(part) or [])}

    def record(value: Any) -> Any:
        return {snake(k): record(v) if isinstance(v, dict) else v for k, v in value.items()} if isinstance(value, dict) else value

    for ep in spec["endpoints"]:
        for key in ("request", "query", "response_fields"):
            if ep.get(key):
                asked = key == "query" or (key == "request" and ep.get("method") == "GET")
                ep[key] = [x if asked and x in ("limit", "order") and x not in sent else snake(x) for x in ep[key]]
        if ep.get("value_types"):
            ep["value_types"] = {snake(k): v for k, v in ep["value_types"].items()}
        if ep.get("example"):
            ep["example"] = record(ep["example"])
        sums = (ep.get("envelope") or {}).get("sums")
        if sums:
            ep["envelope"]["sums"] = {k: snake(v) if isinstance(v, str) else v for k, v in sums.items()}
    return names


def _seed_tables(contract: Dict[str, Any], endpoints: List[Dict[str, Any]], auth: Optional[Dict[str, Any]]):
    """12 Dec: the document's records with the fields its examples show, before the endpoints get their meaning:
    POST /students/{id}/grades keeps "grades" (not the students), POST /quotes/{id}/like raises quotes.likes."""
    signing = {(auth or {}).get("register"), (auth or {}).get("login")}

    def entity_for(table: str) -> Dict[str, Any]:
        entity = _entity(contract, table)
        if entity is None:
            entity = {"name": singular(table).title(), "table": table, "fields": []}
            contract["entities"].append(entity)
        return entity

    for ep in endpoints:
        segs = [s.lower() for s in ep["path"].strip("/").split("/") if s]
        while segs and segs[0] in PREFIX_SEGMENTS:
            segs = segs[1:]
        if not segs or ep["path"].rstrip("/") in signing or segs[0].startswith(("{", ":")) or segs[0] in AUTH_TABLES:
            continue
        shown = {**{ident(f): _guess_type(ident(f)) for f in ep.get("_fields") or []}, **ep["_types"]}
        nested = len(segs) == 3 and segs[1].startswith(("{", ":")) and not segs[2].startswith(("{", ":"))
        if len(segs) == 1 or (len(segs) == 2 and segs[1].startswith(("{", ":"))):
            table = safe_table(segs[0])
        elif nested and ep["method"] in ("GET", "POST") and shown:
            table = ident(segs[2]).replace("-", "_")
            parent = {ident(f) for other in endpoints for f in other.get("_fields") or []
                      if other["path"].rstrip("/") == ep["path"].rsplit("/", 2)[0].rstrip("/")}
            records = re.search(r"(?:[^s]s|lar|ler)$", table) and table not in STATE_FIELD_NAMES
            if not records or ep.get("stats") or set(shown) - {"id"} <= parent or _entity(contract, table):
                continue
            stem = re.sub(r"(?<=...)(?:lar|ler)$", "", ident(segs[0]))  # "ogrenci_id" for /ogrenciler/{id}/notlar
            fk = f"{stem}_id" if f"{stem}_id" in shown or stem != ident(segs[0]) else f"{singular(ident(segs[0]))}_id"
            shown = {fk: "integer", **shown}
        else:
            continue
        if not shown:
            continue
        entity = entity_for(table)
        have = {ident(f.get("name")) for f in entity["fields"] if isinstance(f, dict)}
        for name, kind in shown.items():
            if name not in have and (kind in ("integer", "list") or nested):  # only what the meaning depends on
                entity["fields"].append({"name": name, "type": kind})


def _complete_from_spec(contract: Dict[str, Any], spec: Dict[str, Any], requirement: str = "") -> Optional[Dict[str, Any]]:
    planner = contract["endpoints"]
    names = _own_names(spec)
    if names:
        contract["names"] = names
    auth = _spec_auth(spec, requirement)
    contract["spec"], contract["lang"] = True, spec["lang"]
    if auth:
        contract["auth"] = auth
    endpoints = []
    for sep in spec["endpoints"]:
        match = _planner_match(sep, planner)
        is_list = sep["method"] == "GET" and not sep["path"].rstrip("/").endswith("}")
        request = list(sep.get("request") or []) or [str(r) for r in match.get("request") or [] if isinstance(r, str)
                                                  and (sep["method"] == "GET" or _named_in(ident(r), spec["scope_text"]))]
        if sep["method"] == "GET":
            request = list(sep.get("query") or []) or [r for r in request if ident(r) in QUERY_ONLY]
        description = str(match.get("description") or "").strip() or f"{sep['method']} {sep['path']}"
        ep = _endpoint(sep["method"], sep["path"], description, request, match.get("response"))
        for key in SPEC_ENDPOINT_KEYS:
            if sep.get(key):
                ep[key] = sep[key]
        ep["_fields"] = [f for f in sep.get("response_fields") or []]
        ep["_list"] = is_list
        ep["_body"] = bool(sep.get("request"))
        ep["_types"] = {ident(k): v for k, v in (sep.get("value_types") or {}).items()}
        endpoints.append(ep)
    contract["endpoints"] = endpoints
    _seed_tables(contract, endpoints, auth)
    model = build_app_model(contract)
    if not model.tables:
        return None
    open_tables = {(model.endpoint(ep["method"], ep["path"]) or {}).get("table") for ep in endpoints if ep.get("public")}
    # the planner's entities for the tables the document's endpoints use, with the fields the document shows
    # 12 Dec: the plan's "appointments" next to the document's /randevular took the rules ("en fazla 2 aktif randevu")
    used = {t for ep in model.endpoints for t in (ep.get("table"), ep.get("link"), ep.get("target")) if t}
    used |= {t for ep in model.endpoints for _, t, _ in ep.get("children") or []}
    for _ in range(2):  # and the tables those point to
        used |= {target for t in used if t in model.tables for target in model.tables[t]["links"].values()}
    if used & set(model.tables):
        contract["entities"] = [e for e in contract["entities"] if safe_table(e.get("table") or e.get("name")) in used]
        model = build_app_model(contract)
    contract["entities"] = [e for e in contract["entities"] if ident(e.get("table") or e.get("name")) in model.tables]
    for table in model.tables:
        entity = _entity(contract, table)
        if entity is None:
            entity = {"name": singular(table).title(), "table": table, "fields": []}
            contract["entities"].append(entity)
        if table in open_tables:  # a list anybody may read holds everybody's records
            entity["visibility"] = "shared"
        elif auth and _is_personal(table, requirement):
            entity["visibility"] = "private"
        # a field the planner added that the document never names (author, isbn in an out-of-scope list) goes
        named = {table, singular(table), table.replace("_", " "), singular(table).replace("_", " "),
                 re.sub(r"(?:lar|ler)$", "", table).replace("_", " ")}
        if spec["lang"] == "tr" and not entity.get("label"):  # "Araçlar" as the document writes it, not "Araclar"
            words = re.findall(r"\w+", requirement)
            own = next((w for w in words if spec_reader.fold(w) == table and w.lower() != table), None)
            stem = re.sub(r"(?:lar|ler)$", "", table)
            if own is None and stem != table:
                own = next((w + table[-3:] for w in words if spec_reader.fold(w) == stem), None)
            if own:
                entity["label"] = own[0].replace("i", "İ").upper() + own[1:]
        declared = spec_reader.declared_fields(requirement, sorted(named))
        for field in declared:  # "Product: id, name (required), quantity (integer), category"
            if field["type"] == "real" and _guess_type(field["name"]) == "integer":  # "year | number"
                field["type"] = "integer"
            if not any(ident(f.get("name")) == field["name"] for f in entity["fields"] if isinstance(f, dict)):
                entity["fields"].append({"name": field["name"], "type": field["type"] or _guess_type(field["name"])})
        entity["fields"] = [f for f in entity["fields"] if isinstance(f, dict)
                            and (ident(f.get("name")) == "id" or _named_in(ident(f.get("name")), spec["scope_text"]))]
        known = {ident(f.get("name")): f.get("type") for f in entity["fields"]}
        types: Dict[str, str] = {}
        for ep in endpoints:
            found = model.endpoint(ep["method"], ep["path"]) or {}
            # 12 Dec: GET /doctors/{id}/appointments answers appointments, so its fields are theirs
            # and POST /books/{id}/return answers {"book_id": ...}: the loan that was closed, not the book
            about_link = found.get("role") in ("nested", "link") or (
                found.get("role") in ("close_via", "unlink") and found.get("fk") in [ident(x) for x in ep["_fields"]])
            if (found.get("link") if about_link else found.get("table")) != table:
                continue
            for name, kind in ep["_types"].items():  # the example's value says the type ("rating": 5)
                types.setdefault(name, kind)
            body = [] if ep["method"] == "GET" or found.get("role") == "tally" else [ident(r) for r in ep.get("request") or []]
            for name in body + [ident(f) for f in ep["_fields"]]:
                if name and name != "id" and name not in known:
                    entity["fields"].append({"name": name, "type": _guess_type(name)})
                    known[name] = _guess_type(name)
            if not ep.get("response"):
                title = singular(table).title()
                ep["response"] = f"list of {title}" if ep["_list"] else title
        if not any(ident(f.get("name")) == "id" for f in entity["fields"] if isinstance(f, dict)):
            entity["fields"].insert(0, {"name": "id", "type": "integer"})
        for field in entity["fields"]:
            shown = types.get(ident(field.get("name")))
            if shown and not (shown == "integer" and _guess_type(ident(field.get("name"))) == "real"
                              and ident(field.get("name")) != "rating"):
                field["type"] = shown
        body = [ident(f.get("name")) for f in declared_or_own(entity, declared) if ident(f.get("name")) != "id"]
        for ep in endpoints:  # an add / edit endpoint whose body the document describes only as the record's fields
            found = model.endpoint(ep["method"], ep["path"]) or {}
            # 12 Dec: the document's list of fields counts more than the planner's guess (a required price was left out)
            listed = len(declared) > 1 and not ep.get("_body") and any(
                f["name"] not in [ident(x) for x in ep.get("request") or []] for f in declared if f["name"] != "id")
            if found.get("table") == table and found.get("role") in ("create", "update") and (not ep.get("request") or listed) and body:
                ep["request"] = [f for f in body if not re.search(r"(?:^|_)(?:created|updated)(?:_|$)|^status$|^user_id$", f)] or body
    for ep in endpoints:
        for key in ("_fields", "_list", "_types", "_body"):
            ep.pop(key, None)
    _declare(contract)
    return contract


def own_spelling(contract: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """contract["auth"] with the field names as the document writes them ("emailAddress")."""
    auth, names = (contract or {}).get("auth") or {}, (contract or {}).get("names") or {}
    return dict(auth, **{k: names.get(auth[k], auth[k]) for k in ("identity", "password") if auth.get(k)},
                **{k: [names.get(x, x) for x in auth[k]] for k in ("fields", "token") if auth.get(k)})


def strip_spec_details(contract: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The contract the agents get in their context: without the document excerpts (they get the whole
    document in the task description instead, and their context JSON is cut at 4000-6000 characters)."""
    if not isinstance(contract, dict) or not contract.get("spec"):
        return contract
    out = copy.deepcopy(contract)
    names = out.get("names") or {}
    if names and isinstance(out.get("auth"), dict):  # 12 Dec: "emailAddress", not our own email_address
        out["auth"] = own_spelling(out)
    for ep in out.get("endpoints") or []:
        if isinstance(ep, dict):
            ep.pop("spec", None)
            if names:  # the agents write the page and the tests: they need the document's spelling ("dueDate")
                ep["request"] = [names.get(x, x) for x in ep.get("request") or []]
                if isinstance(ep.get("example"), dict):
                    ep["example"] = {names.get(k, k): v for k, v in ep["example"].items()}
    return out


# ------------------------------------------------------------------ public
def complete_contract(contract: Optional[Dict[str, Any]], requirement: str = "",
                      title: str = "") -> Optional[Dict[str, Any]]:
    """The planner's (normalised) contract made complete for the requirement; None when it has nothing to
    store and is not a tool. The input is not changed.

    11 Dec: words in the requirement's out-of-scope part never add anything, "no login" removes sign-in,
    and a requirement that states its endpoints gets exactly those (spec mode, see _complete_from_spec)."""
    contract = copy.deepcopy(contract) if isinstance(contract, dict) else {}
    contract["entities"] = [e for e in contract.get("entities") or [] if isinstance(e, dict)]
    for entity in contract["entities"]:
        entity["fields"] = [dict(f, name=safe_field(f.get("name"))) if isinstance(f, dict) else {"name": safe_field(f), "type": "text"}
                            for f in entity.get("fields") or [] if isinstance(f, dict) or ident(f) != "field"]
        entity["fields"] = list({f.get("name"): f for f in reversed(entity["fields"])}.values())[::-1]  # "class" next to class_name
        if entity.get("table") or entity.get("name"):
            entity["table"] = safe_table(entity.get("table") or entity.get("name"))
    contract["endpoints"] = [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)]
    own = {x["name"] for e in contract["entities"] for x in (e["fields"] if isinstance(e, dict) else []) if x.get("name")}
    for ep in contract["endpoints"]:
        if isinstance(ep.get("request"), list):
            if str(ep.get("method") or "").upper() == "GET":  # ?limit=10 is no field
                ep["request"] = [x if x in ("limit", "order") and safe_field(x) not in own else
                                 safe_field(x) if isinstance(x, str) and safe_field(x) != ident(x) else x for x in ep["request"]]
                continue
            ep["request"] = [safe_field(x) if isinstance(x, str) and safe_field(x) != ident(x) else x for x in ep["request"]]
    spec = spec_reader.read_spec(requirement)
    text = fold(f"{title} {spec['scope_text']}")
    if spec["is_spec"]:
        kind = "data"
        done = _complete_from_spec(contract, spec, requirement)
    else:
        kind = decide_kind(contract.get("kind"), text)
        # 11 Dec: sign-in only when the requirement needs it (spec_reader.wants_auth), never by default
        done = (_complete_tool(contract, text) if kind == "tool" else
                _complete_data(contract, text, not spec_reader.wants_auth(f"{title}\n{requirement}")))
    if done is None:
        return None
    if not spec["is_spec"] and kind == "data":  # 12 Dec: "Out of scope: editing books"
        outside = fold(spec_reader.dropped_text(requirement))
        banned = [role for role, words in (("update", EDIT_WORDS), ("delete", DELETE_WORDS)) if words.search(outside)
                  and not words.search(text)]
        if banned:
            model = build_app_model(done)
            done["endpoints"] = [ep for ep in done["endpoints"] if (model.endpoint(ep.get("method"), ep.get("path")) or {}).get("role")
                                 not in banned]
    done["kind"] = kind
    out = {"kind": kind, "entities": done["entities"], "endpoints": done["endpoints"]}
    if contract.get("rules"):
        out["rules"] = list(contract["rules"])
    out["lang"] = spec["lang"]
    if spec["lang"] == "en" and kind != "tool":  # 11 Dec: English names for an English app (tool pages are Turkish)
        _english_labels(out)
    if spec["is_spec"]:
        out["spec"] = True
        if re.search(r"(?i)case[- ]insensitive|ignor\w* (?:upper|lower|the )?(?:/lower )?case|regardless of case|b[üu]y[üu]k.{0,4}k[üu][çc][üu]k harf", requirement):
            out["ignore_case"] = True  # 15 Dec (instructor's document, AC-3): "clean code" is the same book as "Clean Code"
        if spec["error_key"]:
            out["error_key"] = spec["error_key"]
            if spec.get("error_flags"):
                out["error_flags"] = spec["error_flags"]
        if done.get("auth"):
            out["auth"] = done["auth"]
        back = {SAFE_FIELDS.get(w, w + "_value"): w for w in RESERVED}  # the client still reads and sends "class"
        for entity in out["entities"]:
            for x in entity["fields"]:
                if isinstance(x, dict) and x.get("name") in back:
                    contract.setdefault("names", {}).setdefault(x["name"], back[x["name"]])
        if contract.get("names"):
            out["names"] = contract["names"]
    if kind != "tool":  # 12 Dec: "rating between 1 and 5", "at most 3 books": enforced and tried, not only passed on
        codes = {e for ep in out["endpoints"] for e in ep.get("errors") or []}
        status = 422 if (not spec["is_spec"] or (422 in codes and 400 not in codes)) else 400
        checks = spec_rules.read_rules(requirement, out, status)
        stated = {m.get("message") for ep in out["endpoints"] for m in ep.get("messages") or []}
        for rule in checks:  # "Student number must be unique." without its own status, in a document that uses 409
            if rule["kind"] == "unique" and 409 in codes and rule["message"] not in stated:
                rule["status"] = 409
        limits = spec_rules.read_limits(requirement, out)
        if checks:
            out["checks"] = checks
        if limits:
            out["limits"] = limits
        defaults = spec_rules.read_defaults(requirement, out)
        if defaults:
            out["defaults"] = defaults
        from src.master.roles import read_roles
        roles = read_roles(requirement, out)
        if roles:
            out["roles"] = roles
        totals = spec_rules.read_totals(requirement, out)
        if totals:
            out["totals"] = totals
        guards = spec_rules.read_guards(requirement, out)
        if guards:
            out["guards"] = guards
    return out


# The fallback plan's main table, by the first domain word of the requirement (the planner was not available)
DOMAIN_TABLES = (
    (_words(r"kitap\w*", r"kutuphane\w*", r"book\w*", r"library"), "books", "Book", "shared",
     [("title", "text"), ("author", "text"), ("year", "integer")]),
    (_words(r"etkinlik\w*", r"event\w*", r"konser\w*", r"seminer\w*", r"toplanti\w*"), "events", "Event",
     "shared", [("title", "text"), ("date", "text"), ("location", "text")]),
    (_words(r"yapilacak\w*", r"gorev\w*", r"todo\w*", r"to-do", r"task\w*"), "tasks", "Task", "private",
     [("title", "text"), ("due_date", "text")]),
    (_words(r"randevu\w*", r"appointment\w*"), "appointments", "Appointment", "private",
     [("title", "text"), ("date", "text"), ("note", "text")]),
    (_words(r"tarif\w*", r"yemek\w*", r"recipe\w*"), "recipes", "Recipe", "shared",
     [("title", "text"), ("ingredients", "text"), ("instructions", "text")]),
    (_words(r"urun\w*", r"stok\w*", r"magaza\w*", r"siparis\w*", r"product\w*", r"shop\w*", r"envanter\w*"),
     "products", "Product", "shared", [("name", "text"), ("price", "real"), ("stock", "integer")]),
    (_words(r"film\w*", r"dizi\w*", r"movie\w*"), "movies", "Movie", "shared",
     [("title", "text"), ("year", "integer"), ("genre", "text")]),
    (_words(r"arac\w*", r"araba\w*", r"otomobil\w*", r"vehicle\w*", r"car"), "vehicles", "Vehicle", "shared",
     [("brand", "text"), ("model", "text"), ("plate", "text")]),
    (_words(r"ders\w*", r"kurs\w*", r"course\w*", r"class\w*", r"egitim\w*"), "courses", "Course", "shared",
     [("title", "text"), ("instructor", "text"), ("date", "text")]),
    (_words(r"harcama\w*", r"gider\w*", r"butce\w*", r"expense\w*", r"budget\w*"), "expenses", "Expense",
     "private", [("title", "text"), ("amount", "real"), ("date", "text")]),
    (_words(r"notlar\w*", r"not defter\w*", r"note\w*", r"gunluk\w*"), "notes", "Note", "private",
     [("title", "text"), ("content", "text")]),
    (_words(r"musteri\w*", r"customer\w*", r"crm"), "customers", "Customer", "shared",
     [("name", "text"), ("phone", "text"), ("company", "text")]),
    (_words(r"oda\w*", r"otel\w*", r"hotel\w*", r"room\w*"), "rooms", "Room", "shared",
     [("name", "text"), ("capacity", "integer"), ("price", "real")]),
    (_words(r"hasta\w*", r"patient\w*"), "patients", "Patient", "shared",
     [("name", "text"), ("phone", "text"), ("note", "text")]),
    (_words(r"ogrenci\w*", r"student\w*"), "students", "Student", "shared",
     [("name", "text"), ("number", "text"), ("class_name", "text")]),
    (_words(r"sinav\w*", r"exam\w*"), "exams", "Exam", "shared",
     [("title", "text"), ("date", "text"), ("score", "integer")]),
    (_words(r"personel\w*", r"calisan\w*", r"employee\w*", r"staff"), "employees", "Employee", "shared",
     [("name", "text"), ("position", "text"), ("phone", "text")]),
    (_words(r"rehber\w*", r"kisiler\w*", r"contact\w*", r"adres defter\w*"), "contacts", "Contact", "private",
     [("name", "text"), ("phone", "text"), ("email", "text")]),
    (_words(r"antrenman\w*", r"egzersiz\w*", r"workout\w*"), "workouts", "Workout",
     "private", [("title", "text"), ("date", "text"), ("duration", "integer")]),
    (_words(r"aliskanlik\w*", r"habit\w*"), "habits", "Habit", "private", [("title", "text"), ("note", "text")]),
)


def fallback_contract(requirement: str = "", title: str = "") -> Dict[str, Any]:
    """A plan that runs when the planner gave nothing usable: the requirement's main thing (books, events,
    tasks... by its words; generic records otherwise) with the actions the requirement names, or a tool's
    results table."""
    text = fold(f"{title} {requirement}")
    if decide_kind(None, text) == "tool":
        return complete_contract({"kind": "tool", "entities": [], "endpoints": []}, requirement, title)
    table, name, visibility, fields = "items", "Item", "shared", [("title", "text"), ("description", "text")]
    for pattern, d_table, d_name, d_vis, d_fields in DOMAIN_TABLES:
        if pattern.search(text):
            table, name, visibility, fields = d_table, d_name, d_vis, d_fields
            break
    if visibility == "private" and TEAM_WORDS.search(text):
        visibility = "shared"  # "ekip görev takibi": the team sees the same tasks
    names = [n for n, _ in fields]
    base = {
        "kind": "data",
        "entities": [{"name": name, "table": table, "visibility": visibility,
                      "fields": [{"name": n, "type": k} for n, k in fields] + [{"name": "user_id", "type": "integer"}]}],
        "endpoints": [_endpoint("POST", f"/{table}", f"add a {singular(table)}", names, name),
                      _endpoint("GET", f"/{table}", f"list or search {table}", ["q"], f"list of {name}"),
                      _endpoint("PUT", f"/{table}/{{id}}", f"edit a {singular(table)}", names, name),
                      _endpoint("DELETE", f"/{table}/{{id}}", f"delete a {singular(table)}")],
    }
    return complete_contract(base, requirement, title)

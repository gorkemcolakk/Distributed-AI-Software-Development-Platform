"""
12 Dec (S5-06): what the model gets wrong in generated tests although the application works (real qwen2.5:7b runs: 5-7 of 10
passed): a log-in with a user nobody registered, /tasks/1 as "the task", a whole answer compared with ==, values of the wrong
type ("credit": "test credit"). Two helpers for the Testing agent:

- example_tests(contract, ...): correct tests for the contract's first record, written out in the prompt (a small model copies
  a pattern better than it follows a rule);
- find_guesses(code, ...): the same mistakes in the model's answer; the agent asks again once or twice, but a file that
  still has them is delivered (the tests run, they may only fail).
"""
import ast
import re
from typing import Any, Dict, List, Optional, Tuple

LONG_ID = 1000  # /books/999999 is "a book that does not exist"


def _endpoint(contract: Dict[str, Any], method: str, path: str) -> Dict[str, Any]:
    return next((ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict) and str(ep.get("method") or "").upper() == method
                 and str(ep.get("path") or "").strip() == path), {})


def _field_types(contract: Dict[str, Any]) -> Dict[str, str]:
    names = contract.get("names") or {}
    out: Dict[str, str] = {}
    for entity in contract.get("entities") or []:
        for field in (entity.get("fields") or []) if isinstance(entity, dict) else []:
            if isinstance(field, dict) and field.get("name"):
                out.setdefault(names.get(field["name"], field["name"]), str(field.get("type") or "").lower())
    return out


def _rules(contract: Dict[str, Any], method: str, path: str) -> Dict[str, List[Dict[str, Any]]]:
    """The document's value rules per field name as the client writes it ("rating between 1 and 5")."""
    names = contract.get("names") or {}
    tables = {str(e.get("table")) for e in contract.get("entities") or [] if isinstance(e, dict)}
    segments = [s.lower().replace("-", "_") for s in path.split("/") if s and not s.startswith(("{", ":"))]
    table = next((s for s in reversed(segments) if s in tables), None)
    out: Dict[str, List[Dict[str, Any]]] = {}
    for rule in contract.get("checks") or []:
        if isinstance(rule, dict) and rule.get("field") and (table is None or rule.get("table") == table):
            out.setdefault(names.get(rule["field"], rule["field"]), []).append(rule)
    for message in _endpoint(contract, method, path).get("messages") or []:  # "Student number already exists."
        if isinstance(message, dict) and message.get("kind") == "duplicate":
            for field in _endpoint(contract, method, path).get("request") or []:
                if re.search(r"\b" + re.escape(str(field).replace("_", " ").lower()) + r"\b", str(message.get("message") or "").lower()):
                    out.setdefault(str(field), []).append({"kind": "unique", "field": field})
    return out


def _in_range(value: Any, rule: Dict[str, Any]) -> Any:
    low, high = rule.get("min"), rule.get("max")
    if low is not None and (value < low or rule.get("above") and value == low):
        value = low + 1 if rule.get("above") else low
    return high if high is not None and value > high else value


def example_body(contract: Dict[str, Any], method: str, path: str, fields: Dict[str, str], sample) -> Dict[str, Any]:
    """A valid body: the document's own example values, else a value of the contract's type that keeps its rules."""
    shown = _endpoint(contract, method, path).get("example")
    shown = shown if isinstance(shown, dict) else {}
    types, rules, body = _field_types(contract), _rules(contract, method, path), {}
    secret = next((f for f in fields if "password" in f.lower() or f.lower() in ("parola", "sifre")), None)
    for name, kind in fields.items():
        value = shown.get(name)
        if isinstance(value, (str, int, float, list)) and value not in ("", "...") and not name.lower().endswith("id"):
            body[name] = value
            continue
        stated = types.get(name)
        if stated == "list":
            value = ["one", "two"]
        elif kind in ("any", "number") and stated in ("integer", "int", "real", "float", "number"):
            value = 1
        elif kind == "any" and stated in ("boolean", "bool"):
            value = True
        elif secret and name != secret and secret.lower() in name.lower().replace("_", ""):  # password_confirm
            value = body.get(secret, sample(secret, kind))
        else:
            value = sample(name, kind)
        for rule in rules.get(name) or []:
            if rule["kind"] == "range" and isinstance(value, (int, float)) and not isinstance(value, bool):
                value = _in_range(value, rule)
            elif rule["kind"] == "one_of" and rule.get("values"):
                value = rule["values"][0]
            elif rule["kind"] == "digits":
                value = "1234567890123456789"[:rule["count"]]
            elif rule["kind"] == "length" and isinstance(value, str):
                value = (value.replace(" ", "") + "x" * 40)[:rule["count"]]
        body[name] = value
    return body


def _unique(name: str, value: str, rules: List[Dict[str, Any]]) -> Optional[str]:
    """Python source of a different valid value per test, or None when the field has a fixed form."""
    kinds = {r["kind"]: r for r in rules}
    if "one_of" in kinds or any(w in name.lower() for w in ("date", "tarih", "time", "saat", "status", "durum", "url")):
        return None
    if "digits" in kinds or value.isdigit():
        return f"str(uuid.uuid4().int)[:{kinds['digits']['count'] if 'digits' in kinds else max(len(value), 8)}]"
    if "mail" in name.lower() or "posta" in name.lower():
        return "'user_' + uuid.uuid4().hex[:8] + '@example.com'"
    if "length" in kinds:
        return f"uuid.uuid4().hex[:{kinds['length']['count']}]"
    longest = min([r["max"] for r in rules if r["kind"] == "max_length" and isinstance(r.get("max"), int)] or [200])
    return f"{value + ' '!r} + uuid.uuid4().hex[:6]" if len(value) + 7 <= longest else f"uuid.uuid4().hex[:{min(longest, 8)}]"


def _sources(contract: Dict[str, Any], method: str, path: str, body: Dict[str, Any]) -> Dict[str, str]:
    """{field: python source}: the record's name and every field that must be unique get a new value per test."""
    rules = _rules(contract, method, path)
    texts = [f for f, v in body.items() if isinstance(v, str)]
    main = next((f for f in texts if any(w in f.lower() for w in ("title", "name", "baslik")) or f.lower() == "ad"), None)
    out = {}
    for field, value in body.items():
        wanted = field == main or any(r["kind"] == "unique" for r in rules.get(field) or [])
        out[field] = (_unique(field, value, rules.get(field) or []) if wanted and isinstance(value, str) else None) or repr(value)
    return out


def sign_up_fields(contract: Optional[Dict[str, Any]], auth: Dict[str, Any], sample) -> str:
    """The other fields of the sign-up body as python source: "'email': 'user_' + ..., 'password_confirm': 'secret123'"."""
    contract, out = contract if isinstance(contract, dict) else {}, []
    role = contract.get("roles") or {}
    for name in auth["fields"]:
        low = name.lower()
        if name in (auth["identity"], auth["password"]):
            continue
        if role.get("assign") == "sent" and name == role.get("field"):
            out.append(f"{name!r}: {role['name']!r}")
        elif any(w in low for w in ("password", "confirm", "parola", "sifre", "repeat")):
            out.append(f"{name!r}: 'secret123'")
        elif "mail" in low or "posta" in low:
            out.append(f"{name!r}: uuid.uuid4().hex[:8] + '@example.com'")
        elif any(w in low for w in ("phone", "telefon", "number", "numara")):
            out.append(f"{name!r}: str(uuid.uuid4().int)[:10]")
        else:
            value = example_body(contract, "POST", auth["paths"][0], {name: "any"}, sample)[name]
            out.append(f"{name!r}: {value!r}")
    return ", ".join(out)


def _codes(ep: Dict[str, Any]) -> str:
    status = ep.get("status")
    return f"== {status}" if isinstance(status, int) else "in (200, 201, 204)"


def _broken_rule(contract: Dict[str, Any], path: str, body: Dict[str, Any]) -> Optional[Tuple[str, Any, int, str]]:
    """(field, wrong value, status, message) of one rule the requirement states for this record."""
    for field, rules in _rules(contract, "POST", path).items():
        for rule in rules:
            if field not in body or not isinstance(rule.get("status"), int):
                continue
            if rule["kind"] == "required" and isinstance(body[field], str):
                return field, "", rule["status"], str(rule.get("message") or "")
            if rule["kind"] == "range" and rule.get("min") is not None and not rule.get("required"):
                return field, rule["min"] - 1, rule["status"], str(rule.get("message") or "")
    return None


def example_tests(contract: Optional[Dict[str, Any]], fields_of, sample, auth: Optional[Dict[str, Any]] = None,
                  login_name: str = "", sign_up: str = "", token: str = "") -> str:
    """Worked tests for the first record that can be created without another record; "" when there is none."""
    contract = contract if isinstance(contract, dict) else {}
    paths = [p.rstrip("/") for p in (auth or {}).get("paths") or ()]
    admin = {(str(x.get("method")).upper(), str(x.get("path"))) for x in (contract.get("roles") or {}).get("only") or []} \
        if (contract.get("roles") or {}).get("assign") != "sent" else set()
    made = None
    for ep in contract.get("endpoints") or []:
        path = str(ep.get("path") or "").strip() if isinstance(ep, dict) else ""
        if not path or str(ep.get("method") or "").upper() != "POST" or "{" in path or path.rstrip("/") in paths or ep.get("done_body"):
            continue
        fields = fields_of("POST", path)
        if fields and not any(f.lower().endswith("id") and f.lower() != "id" for f in fields):
            made = (ep, path, {f: k for f, k in fields.items() if f != "id"})
            break
    if made is None:
        return ""
    ep, path, fields = made
    body = example_body(contract, "POST", path, fields, sample)
    sources = _sources(contract, "POST", path, body)
    free = next((f for f, source in sources.items() if "uuid" in source), None)
    shown = ", ".join(f"{f!r}: {source}" for f, source in sources.items())
    wrap = (ep.get("wrap") or {}).get("key")
    inner = f"[{wrap!r}]" if wrap else ""

    def call(method: str, where: str, given: str, quoted: bool = True) -> str:
        head = (", headers=ADMIN" if (method, where) in admin else ", headers=headers") if paths else ""
        url = f"f'{given}'" if "{" in given else f"'{given}'"
        return f"client.{method.lower()}({url}{', json=body' if method == 'POST' else ''}{head})"

    start = ["    headers = auth_headers()"] if paths else []
    new = [f"    body = {{{shown}}}", f"    r = {call('POST', path, path)}"]
    listed = _endpoint(contract, "GET", path)
    check = free or next(iter(body))
    lines = ["def test_create_and_list():" if listed else "def test_create():"] + start + new + [
        f"    assert r.status_code {_codes(ep)}", f"    assert r.json(){inner}[{check!r}] == body[{check!r}]  # single fields, never the whole answer"]
    if listed:
        key = (listed.get("envelope") or {}).get("list")
        lines += [f"    record_id = r.json(){inner}['id']  # never write an id such as 1 yourself", f"    r = {call('GET', path, path)}",
                  f"    assert r.status_code {_codes(listed)}", f"    assert any(x['id'] == record_id for x in r.json(){f'[{key!r}]' if key else ''})"]
    one = next((e for e in contract.get("endpoints") or [] if isinstance(e, dict) and str(e.get("method") or "").upper() == "DELETE"
                and str(e.get("path") or "").startswith(path.rstrip("/") + "/{") and str(e.get("path")).count("/") == path.rstrip("/").count("/") + 1), None)
    if one:
        lines += ["", "def test_delete():"] + start + new + [f"    record_id = r.json(){inner}['id']",
                                                                f"    r = {call('DELETE', str(one['path']), path.rstrip('/') + '/{record_id}')}",
                                                                f"    assert r.status_code {_codes(one)}"]
    wrong = _broken_rule(contract, path, body)
    if wrong:
        field, value, status, message = wrong
        lines += ["", "def test_invalid_input():"] + start + [f"    body = {{{shown}}}", f"    body[{field!r}] = {value!r}", f"    r = {call('POST', path, path)}",
                                                                f"    assert r.status_code == {status}"]
        if contract.get("spec") and contract.get("error_key") and message:
            lines += [f"    assert r.json()[{contract['error_key']!r}] == {message!r}"]
    if paths:
        lines += ["", "def test_without_token():", f"    r = client.get('{listed['path']}')" if listed else f"    r = client.post('{path}', json={{}})",
                  "    assert r.status_code == 401"] if not (listed or ep).get("public") else []
        body_json = f"{{{sign_up}}}"
        first = ["def test_login():", f"    {auth['identity']} = {login_name}",
                 f"    client.post('{auth['paths'][0]}', json={body_json})  # the same user signs up first",
                 f"    r = client.post('{auth['paths'][1]}', json={{'{auth['identity']}': {auth['identity']}, '{auth['password']}': 'secret123'}})",
                 "    assert r.status_code in (200, 201)", f"    assert {token.replace('data', 'r.json()')}", ""]
        taken = next((m for m in _endpoint(contract, "POST", auth["paths"][0]).get("messages") or [] if isinstance(m, dict)
                      and m.get("kind") == "duplicate" and isinstance(m.get("status"), int)), None)
        if taken:  # the model signed up one new user and expected "already in use"
            first += ["def test_same_user_twice():", f"    {auth['identity']} = {login_name}",
                      f"    body = {body_json}", f"    client.post('{auth['paths'][0]}', json=body)",
                      f"    r = client.post('{auth['paths'][0]}', json=body)  # the second time with the same body",
                      f"    assert r.status_code == {taken['status']}", ""]
        lines = first + lines
    return ("\nCORRECT TESTS for this API. Copy them all as they are, then add tests in the same way for the endpoints\n"
            "they do not cover (one to three more):\n"
            + "\n".join("    " + x if x else "" for x in lines) + "\n")


LOGIN_RULE = ("- The log-in test signs up its own new user first and logs in with the SAME {identity} and {password}; a user who was\n"
              "  never registered gets an error. A test without a token asserts only the status code, not the message.\n")
RULES = ("- Never write the id of a record yourself (not /items/1): create the record in the test and use its id. Only for\n"
         "  \"not found\" use 999999.\n"
         "- Expect an error status (400, 403, 404, 409...) only where the requirement or the contract states it.\n"
         "- Never compare a whole answer with == {...}: the id and other fields differ; compare single fields.\n")


def _json_names(func: ast.AST) -> set:
    """Variables holding an answer: data = r.json()."""
    return {t.id for n in ast.walk(func) if isinstance(n, ast.Assign) and _is_json(n.value) for t in n.targets if isinstance(t, ast.Name)}


def _is_json(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "json"


def find_guesses(code: str, calls_of, login: Optional[Tuple[str, str]] = None) -> List[str]:
    """The mistakes of the module docstring, per test. calls_of(func) gives (info, expected codes) of its status assertions."""
    problems: List[str] = []
    for func in ast.walk(ast.parse(code)):
        if not (isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and func.name.startswith("test")):
            continue
        answers = _json_names(func)
        for node in ast.walk(func):
            if not (isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq)):
                continue
            for a, b in ((node.left, node.comparators[0]), (node.comparators[0], node.left)):
                if isinstance(b, ast.Dict) and (_is_json(a) or isinstance(a, ast.Name) and a.id in answers) and any(
                        isinstance(k, ast.Constant) and k.value == "id" and isinstance(v, ast.Constant) for k, v in zip(b.keys, b.values)):
                    problems.append(f"{func.name}: cevabın tamamı sabit bir id ile karşılaştırılıyor; alanları tek tek karşılaştır")
        source = ast.unparse(func)
        for info, codes in calls_of(func):
            good = all(200 <= c < 300 for c in codes)
            fixed = next((s for s in info["path"].split("/") if s.isdigit() and int(s) < LONG_ID), None)
            if good and fixed:
                problems.append(f"{func.name}: {info['method']} {info['path']} sabit id {fixed} kullanıyor; kaydı testin içinde oluşturup "
                                "cevaptaki id'yi kullan")
            if login and good and info["method"] == "POST" and info["path"].rstrip("/") == login[1].rstrip("/") and login[0] not in source:
                problems.append(f"{func.name}: kaydedilmemiş bir kullanıcıyla giriş yapıyor; önce POST {login[0]} ile aynı kullanıcıyı kaydet")
        if login:
            calls = [n for n in ast.walk(func) if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant)]
            signs_up = [n for n in calls if str(n.args[0].value).rstrip("/") == login[0].rstrip("/")]
            for node in calls:  # the log-in body makes up its user on the spot: nobody signed up with that name
                if str(node.args[0].value).rstrip("/") == login[1].rstrip("/") and any(
                        k.arg == "json" and "uuid" in ast.unparse(k.value) for k in node.keywords):
                    problems.append(f"{func.name}: giriş gövdesinde yeni bir kullanıcı uyduruyor; adı bir değişkene koy, önce onunla "
                                    f"POST {login[0]}, sonra aynı adla giriş yap")
            if len(signs_up) == 1 and any(codes == {409} and i["path"].rstrip("/") == login[0].rstrip("/") for i, codes in calls_of(func)):
                problems.append(f"{func.name}: aynı kullanıcıyı iki kez kaydetmeden 409 bekliyor; aynı gövdeyi iki kez gönder")
        asks = [i for i, _ in calls_of(func)]
        if asks and "any(" in source and ".post(" not in source and all(i["method"] == "GET" for i in asks):
            problems.append(f"{func.name}: listede bir kayıt bekliyor ama test hiç kayıt eklemiyor; önce POST ile ekle")
    return list(dict.fromkeys(problems))

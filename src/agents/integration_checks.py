"""
Integration Agent için deterministik (modelsiz) denetimler — S5 iyileştirmeleri.

phi4-mini:3.8b dosyalar arası tutarsızlıkları (tablo/sütun adı, rota, import) bulamadığı için
bu kontroller kural tabanlı çalışır. Tasarım ilkeleri:
- Dosyalar arası denetimler (import, rota, SQL) yalnızca WARNING üretir (REVIEW_REQUIRED).
- Sözleşme denetimi (check_contract_conformance) ayrıca çağrılır: backend sözleşme uçlarının HİÇBİRİNİ
  sunmuyorsa, sayfa HİÇBİRİNİ çağırmıyorsa ya da şema HİÇBİR sözleşme tablosunu tanımlamıyorsa CRITICAL
  üretir; sözleşme yok/boşsa WARNING üretir (paket asla otomatik APPROVED olmaz).
- Muhafazakârdır: emin olamadığı durumda bulgu üretmez (yanlış alarm, demoda eksik bulgudan kötüdür).
- Bir kontrol hata verirse integration akışını bozmaz; "denetim çalıştırılamadı" WARNING'i üretilir,
  böylece paket sessizce onaylanmaz.
"""
import ast
import builtins
import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from src.contracts import IntegrationFinding

MAX_FINDINGS = 10

# ---------------------------------------------------------------------------
# 1. HTML '<' '>' sayımı (ok fonksiyonu yanlış uyarısı düzeltmesi)
# ---------------------------------------------------------------------------
_SCRIPT_STYLE = re.compile(r"(?is)(<(script|style)\b[^>]*>)(.*?)(</\2\s*>)")
_HTML_COMMENT = re.compile(r"(?s)<!--.*?-->")


def _is_tag_start(text: str, i: int) -> bool:
    return text[i] == "<" and i + 1 < len(text) and (text[i + 1].isalpha() or text[i + 1] in "/!?")


def count_html_angle_brackets(html: str) -> Tuple[int, int]:
    """
    (açılan etiket sayısı, '>' ile kapanan etiket sayısı). Eşit değilse kapanmamış bir etiket vardır.

    Karakterleri tek tek saymak yerine etiketleri tarar; bu yüzden etiket olmayan kullanımlar sayılmaz:
    - <script>/<style> içeriği (JS operatörleri, CSS 'ul > li' seçicisi) ve HTML yorumları,
    - tırnaklı öznitelik değerleri (onclick="items.filter(x => x.n > 2)"),
    - tırnaksız '=>' (onclick=x=>go(x)), metindeki 'a > b', 'a <= b', '->'.
    """
    text = _HTML_COMMENT.sub("", html)
    text = _SCRIPT_STYLE.sub(lambda m: m.group(1) + m.group(4), text)
    opened = closed = 0
    i, n = 0, len(text)
    while i < n:
        if not _is_tag_start(text, i):
            i += 1
            continue
        opened += 1
        j, quote, prev = i + 1, None, ""
        while j < n:
            ch = text[j]
            if quote:
                if ch == quote:
                    quote = None
            elif ch in "\"'" and prev == "=":
                quote = ch  # yalnızca öznitelik değeri olarak açılan tırnak (metindeki kesme işareti değil)
            elif ch == "=" and j + 1 < n and text[j + 1] == ">":
                j += 1  # tırnaksız ok fonksiyonu: '=>' etiketi kapatmaz
            elif ch == ">":
                closed += 1
                break
            elif _is_tag_start(text, j):
                j -= 1  # '>' gelmeden yeni etiket başladı: önceki kapanmamış
                break
            if not ch.isspace():
                prev = ch
            j += 1
        i = j + 1
    return opened, closed


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------
def _norm(path: str) -> str:
    return path.replace("\\", "/")


def _is_test_file(path: str) -> bool:
    return _norm(path).split("/")[-1].lower().startswith("test")


def _finding(path: str, issue: str, suggestion: str) -> IntegrationFinding:
    return IntegrationFinding(
        file_path=path, severity="WARNING", issue=issue, actionable_suggestion=suggestion
    )


def _parse(code: str) -> Optional[ast.AST]:
    try:
        return ast.parse(code)
    except SyntaxError:
        return None


# ---------------------------------------------------------------------------
# 2. Yerel import tutarlılığı: `from models import Book` ama models.py'de Book yok
# ---------------------------------------------------------------------------
def _top_level_names(tree: ast.AST) -> Optional[Set[str]]:
    """Modülün üst seviyede tanımladığı adlar. `import *` / `__getattr__` varsa None (bilinemez)."""
    names: Set[str] = set()
    unknown = False

    def targets(node):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for e in node.elts:
                targets(e)
        elif isinstance(node, ast.Starred):
            targets(node.value)

    def visit(body):
        nonlocal unknown
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
                if n.name == "__getattr__":
                    unknown = True
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    targets(t)
            elif isinstance(n, (ast.AnnAssign, ast.AugAssign)):
                targets(n.target)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    names.add(a.asname or a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom):
                for a in n.names:
                    if a.name == "*":
                        unknown = True
                    else:
                        names.add(a.asname or a.name)
            elif isinstance(n, (ast.If, ast.While)):
                visit(n.body)
                visit(n.orelse)
            elif isinstance(n, (ast.For, ast.AsyncFor)):
                targets(n.target)
                visit(n.body)
                visit(n.orelse)
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                for item in n.items:
                    if item.optional_vars is not None:
                        targets(item.optional_vars)
                visit(n.body)
            elif isinstance(n, ast.Try):
                visit(n.body)
                for h in n.handlers:
                    visit(h.body)
                visit(n.orelse)
                visit(n.finalbody)

    visit(getattr(tree, "body", []))
    return None if unknown else names


def _dotted(path: str) -> str:
    p = _norm(path)[:-3]
    if p.endswith("/__init__"):
        p = p[: -len("/__init__")]
    return p.replace("/", ".")


def check_local_imports(files: Dict[str, str]) -> List[IntegrationFinding]:
    py = {p: c for p, c in files.items() if p.lower().endswith(".py")}
    trees = {p: _parse(c) for p, c in py.items()}
    dotted = {p: _dotted(p) for p in py}
    findings: List[IntegrationFinding] = []

    for path, tree in trees.items():
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            m = node.module
            matches = [
                p for p, d in dotted.items()
                if p != path and (d == m or d.endswith("." + m))
            ]
            if len(matches) != 1:
                continue  # yerel değil (stdlib / üçüncü parti) ya da belirsiz
            target = matches[0]
            tnames = _top_level_names(trees[target]) if trees.get(target) is not None else None
            if tnames is None:
                continue
            for alias in node.names:
                if alias.name == "*" or alias.name in tnames:
                    continue
                # 'from pkg import submodule' durumu
                if any(d == f"{m}.{alias.name}" or d.endswith(f".{m}.{alias.name}") for d in dotted.values()):
                    continue
                findings.append(_finding(
                    path,
                    f"'{m}' modülünden '{alias.name}' içe aktarılıyor ama {target} içinde bu ad tanımlı değil.",
                    f"{target} dosyasına '{alias.name}' ekleyin veya {path} içindeki import adını düzeltin.",
                ))
    return findings


# ---------------------------------------------------------------------------
# 3. Rota tutarlılığı: arayüzdeki fetch('/api/...') ↔ FastAPI rota dekoratörleri
# ---------------------------------------------------------------------------
# Yalnızca AST'si çıkarılamayan (sözdizimi bozuk) dosyalar için yedek: önek çözümlemesi yapılamaz.
_ROUTE_DECORATOR = re.compile(
    r"@\s*\w+(?:\.\w+)*\.(get|post|put|delete|patch|api_route)\(\s*[rRbBuU]?[\"']([^\"']*)[\"']"
)
_ROUTE_METHODS = {"get", "post", "put", "delete", "patch", "head", "options", "api_route"}
_FETCH_CALL = re.compile(
    r"(?:fetch|axios(?:\.(?:get|post|put|delete|patch))?|\$\.(?:get|post|ajax))\(\s*([`\"'])(.*?)\1"
)
_XHR_OPEN = re.compile(r"\.open\(\s*[\"'][A-Za-z]+[\"']\s*,\s*([`\"'])(.*?)\1")
_IGNORED_ROUTES = {"/docs", "/redoc", "/openapi.json", "/favicon.ico"}
_STATIC_EXT = (".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".json", ".html", ".woff", ".woff2")


def _segments(path: str) -> List[str]:
    path = path.split("?", 1)[0].split("#", 1)[0]
    segs = []
    for s in path.strip("/").split("/"):
        if not s:
            continue
        if (s.startswith("{") and s.endswith("}")) or "${" in s or s.startswith(":") or s.startswith("<"):
            s = "*"
        segs.append(s.lower())
    return segs


def _join_paths(*parts: str) -> str:
    segs = [s for p in parts for s in (p or "").split("/") if s]
    return "/" + "/".join(segs)


def _str_value(node: Optional[ast.AST]) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str) -> Optional[ast.AST]:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _dotted_expr(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_expr(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _call_name(node: ast.AST) -> str:
    return (_dotted_expr(node.func) or "").split(".")[-1] if isinstance(node, ast.Call) else ""


def _route_call(call: ast.Call) -> Optional[Tuple[str, List[str], str]]:
    """`@<obj>.get("/x")` / `<obj>.add_api_route("/x", f, methods=[...])` -> (obj, [METHOD], path)."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None
    owner = _dotted_expr(func.value)
    attr = func.attr
    if owner is None or (attr not in _ROUTE_METHODS and attr != "add_api_route"):
        return None
    path = _str_value(call.args[0]) if call.args else _str_value(_keyword(call, "path"))
    if path is None:
        return None
    if attr in ("api_route", "add_api_route"):
        listed = _keyword(call, "methods")
        methods = [str(_str_value(e)).upper() for e in getattr(listed, "elts", []) if _str_value(e)]
        methods = methods or (["GET"] if attr == "add_api_route" else ["*"])
    else:
        methods = [attr.upper()]
    return owner, methods, path


def backend_routes(files: Dict[str, str]) -> List[Tuple[str, str, str]]:
    """
    Backend'in gerçekten sunduğu rotalar: [(dosya, METOD, tam yol)].

    Ayrıntı için _route_index'e bakın (o, rotayı tanımlayan fonksiyonun satırını da verir).
    """
    return [(f, m, p) for f, m, p, _line in _route_index(files)]


def _route_index(files: Dict[str, str]) -> List[Tuple[str, str, str, Optional[int]]]:
    """
    [(dosya, METOD, tam yol, fonksiyonun satırı)]; satır, dekoratörsüz kayıtta (add_api_route) ve AST'si
    çıkarılamayan dosyada None'dır.

    Tam yol = include_router(prefix=...) zinciri + APIRouter(prefix=...) + dekoratördeki yol. Router başka
    dosyada tanımlanıp `app.include_router(items.router, prefix="/api")` ya da
    `from routers.items import router as items_router` ile bağlanabilir; iç içe router'lar da çözülür.
    Çözülemeyen bağlantıda router'ın kendi öneki kullanılır (önek toleransı eşleşmede zaten var).
    """
    py = {p: c for p, c in files.items() if p.lower().endswith(".py") and not _is_test_file(p)}
    dotted = {p: _dotted(p) for p in py}
    own_prefix: Dict[Tuple[str, str], str] = {}
    raw_routes: List[Tuple[str, str, str, str, Optional[int]]] = []  # (dosya, nesne, METOD, yol, satır)
    includes: List[Tuple[str, str, ast.AST, str]] = []          # (dosya, üst nesne, alt ifade, önek)
    aliases: Dict[str, Dict[str, str]] = {}                     # dosya -> {yerel ad: "modül.ad"}
    out: List[Tuple[str, str, str, Optional[int]]] = []

    for path, code in py.items():
        tree = _parse(code)
        if tree is None:
            out.extend((path, m.upper().replace("API_ROUTE", "*"), p, None)
                       for m, p in _ROUTE_DECORATOR.findall(code))
            continue
        local = aliases.setdefault(path, {})
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for a in node.names:
                    local[a.asname or a.name] = f"{node.module}.{a.name}"
            elif isinstance(node, ast.Import):
                for a in node.names:
                    local[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
            elif isinstance(node, ast.Assign) and _call_name(node.value) in ("APIRouter", "FastAPI"):
                prefix = _str_value(_keyword(node.value, "prefix")) or ""
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        own_prefix[(path, t.id)] = prefix
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for deco in node.decorator_list:
                    found = _route_call(deco) if isinstance(deco, ast.Call) else None
                    if found:
                        raw_routes.extend((path, found[0], m, found[2], node.lineno) for m in found[1])
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "add_api_route":
                    found = _route_call(node)
                    if found:
                        raw_routes.extend((path, found[0], m, found[2], None) for m in found[1])
                elif isinstance(func, ast.Attribute) and func.attr == "include_router" and node.args:
                    parent = _dotted_expr(func.value)
                    if parent:
                        includes.append((path, parent, node.args[0],
                                         _str_value(_keyword(node, "prefix")) or ""))

    def module_file(module: str) -> Optional[str]:
        hits = [p for p, d in dotted.items() if d == module or d.endswith("." + module)]
        return hits[0] if len(hits) == 1 else None

    def resolve(path: str, expr: ast.AST) -> Optional[Tuple[str, str]]:
        """include_router'a verilen ifadenin işaret ettiği (dosya, router adı)."""
        name = _dotted_expr(expr)
        if not name:
            return None
        head, _, rest = name.partition(".")
        if not rest and (path, head) in own_prefix:
            return path, head
        full = aliases.get(path, {}).get(head, head) + ("." + rest if rest else "")
        module, _, var = full.rpartition(".")
        target = module_file(module) if module else None
        return (target, var) if target else None

    parents: Dict[Tuple[str, str], List[Tuple[Tuple[str, str], str]]] = {}
    for path, parent, expr, prefix in includes:
        child = resolve(path, expr)
        if child:
            parents.setdefault(child, []).append(((path, parent), prefix))

    def prefixes(key: Tuple[str, str], depth: int = 0, seen: Tuple = ()) -> List[str]:
        own = own_prefix.get(key, "")
        ups = parents.get(key)
        if not ups or depth > 5 or key in seen:
            return [own]
        return [_join_paths(up, inc, own) for parent, inc in ups
                for up in prefixes(parent, depth + 1, seen + (key,))]

    for path, owner, method, route, line in raw_routes:
        for pre in prefixes((path, owner)):
            out.append((path, method, _join_paths(pre, route), line))
    return out


def _seg_match(a: List[str], b: List[str]) -> bool:
    return len(a) == len(b) and all(x == y or x == "*" or y == "*" for x, y in zip(a, b))


def _route_matches(frontend: List[str], backend: List[str]) -> bool:
    """Önek farkını (APIRouter prefix, /api) tolere eder: biri diğerinin sonekiyse eşleşir."""
    if not backend or not frontend:
        return False
    n = min(len(frontend), len(backend))
    return _seg_match(frontend[-n:], backend[-n:])


def _frontend_api_calls(files: Dict[str, str]) -> List[Tuple[str, str]]:
    calls: List[Tuple[str, str]] = []
    for path, code in files.items():
        if not path.lower().endswith((".html", ".htm", ".js", ".jsx", ".tsx")):
            continue
        for rx in (_FETCH_CALL, _XHR_OPEN):
            for m in rx.finditer(code):
                url = m.group(2).strip()
                url = re.sub(r"^https?://[^/]+", "", url) if re.match(r"^https?://(localhost|127\.0\.0\.1|0\.0\.0\.0)", url) else url
                if not url or re.match(r"^[a-z]+://", url) or url.startswith("//"):
                    continue  # dış adres
                if url.startswith("${") or not (url.startswith("/") or url.startswith("api/")):
                    continue  # değişkenle başlayan / belirsiz adres
                base = url.split("?", 1)[0]
                if base.lower().endswith(_STATIC_EXT) or base in _IGNORED_ROUTES:
                    continue
                calls.append((path, url))
    return calls


def check_route_consistency(files: Dict[str, str]) -> List[IntegrationFinding]:
    calls = _frontend_api_calls(files)
    if not calls:
        return []

    backend_py = {p: c for p, c in files.items() if p.lower().endswith(".py") and not _is_test_file(p)}
    if not backend_py:
        return []  # pakette backend yok: bu bir arayüz-only çalıştırma olabilir

    routes: List[List[str]] = [_segments(p) for _f, _m, p in backend_routes(backend_py)]

    findings: List[IntegrationFinding] = []
    if not routes:
        first = calls[0][0]
        findings.append(_finding(
            first,
            "Arayüz API çağrısı yapıyor ama .py dosyalarında hiçbir rota (@app.get/@router.post vb.) tanımı bulunamadı.",
            "Backend çıktısında FastAPI uygulamasının ve rota dekoratörlerinin bulunduğunu doğrulayın.",
        ))
        return findings

    seen: Set[Tuple[str, str]] = set()
    for path, url in calls:
        key = (path, url.split("?", 1)[0])
        if key in seen:
            continue
        seen.add(key)
        fsegs = _segments(url)
        if not fsegs:
            continue
        if not any(_route_matches(fsegs, r) for r in routes):
            findings.append(_finding(
                path,
                f"Arayüz '{key[1]}' adresini çağırıyor ama backend dosyalarında eşleşen bir rota tanımı yok.",
                f"Backend'e '{key[1]}' rotasını ekleyin veya arayüzdeki adresi mevcut rotalarla hizalayın.",
            ))
    return findings


# ---------------------------------------------------------------------------
# 4. SQL tablo/sütun tutarlılığı: CREATE TABLE ↔ Python içindeki SQL sorguları
# ---------------------------------------------------------------------------
_CREATE_TABLE = re.compile(
    r"CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)[\"`\]]?\s*\(",
    re.I,
)
_TABLENAME_ATTR = re.compile(r"__tablename__\s*=\s*[\"'](\w+)[\"']")
# Düzyazıyı (docstring/yorum: "Update from users table...") SQL sanmamak için yapısal olarak sıkı:
# SELECT yalnızca büyük harfle + FROM, diğerleri INTO / SET / FROM kalıbıyla birlikte aranır.
_SQL_START = re.compile(
    r"^\s*(?:(?-i:SELECT\b.+?\bFROM\b)|INSERT\s+(?:OR\s+\w+\s+)?INTO\b|UPDATE\s+\S+\s+SET\b|DELETE\s+FROM\b)",
    re.I | re.S,
)
_SQL_TABLE_REF = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+[\"`\[]?([A-Za-z_]\w*)", re.I)
_INSERT_COLS = re.compile(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+[\"`\[]?(\w+)[\"`\]]?\s*\(([^)]*)\)", re.I)
_UPDATE_SET = re.compile(r"UPDATE\s+[\"`\[]?(\w+)[\"`\]]?\s+SET\s+(.*?)(?:\bWHERE\b|$)", re.I | re.S)
# Çalışırken eklenen sütunlar: iskelet/init kodu `ALTER TABLE t ADD COLUMN c` ile sonradan ekler,
# bu yüzden CREATE TABLE metninde görünmezler. ALTER ifadeleri taranır (aşağıda); ALTER kodu pakette
# yoksa (iskelet dışarıdan geliyorsa) şu küme yedek olarak her tabloda geçerli sayılır.
_ALTER_ADD_COLUMN = re.compile(
    r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?[\"`\[]?(\w+)[\"`\]]?\s+ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)",
    re.I,
)
RUNTIME_ADDED_COLUMNS: Set[str] = {"token"}
_CONSTRAINT_WORDS = {"primary", "foreign", "unique", "check", "constraint", "key", "index"}
_SQL_RESERVED = {"select", "set", "values", "where", "on", "as", "table", "date", "time", "timestamp", "datetime"}
_SYSTEM_TABLES = {"sqlite_master", "sqlite_sequence", "sqlite_schema", "dual"}


def _split_top_level(body: str) -> List[str]:
    parts, depth, cur = [], 0, []
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _parse_create_tables(sql: str) -> Dict[str, Set[str]]:
    """{tablo: {sütunlar}} — iç içe parantezleri sayarak CREATE TABLE gövdesini ayırır."""
    tables: Dict[str, Set[str]] = {}
    for m in _CREATE_TABLE.finditer(sql):
        depth, i = 1, m.end()
        while i < len(sql) and depth:
            depth += {"(": 1, ")": -1}.get(sql[i], 0)
            i += 1
        body = sql[m.end(): i - 1]
        cols: Set[str] = set()
        for part in _split_top_level(body):
            tok = part.strip().split(None, 1)
            if not tok:
                continue
            first = tok[0].strip("\"`[]").lower()
            if first in _CONSTRAINT_WORDS:
                continue
            cols.add(first)
        tables[m.group(1).lower()] = cols
    return tables


def _sql_strings(code: str) -> List[str]:
    tree = _parse(code)
    if tree is None:
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append(node.value)
    return out


def defined_tables(files: Dict[str, str]) -> Dict[str, Set[str]]:
    """Pakette tanımlanan tablolar ve sütunları (.sql, Python içindeki CREATE/ALTER, __tablename__)."""
    defined: Dict[str, Set[str]] = {}
    for path, code in files.items():
        low = path.lower()
        if low.endswith(".sql"):
            texts = [code]
        elif low.endswith(".py") and not _is_test_file(path):
            texts = _sql_strings(code)
            for m in _TABLENAME_ATTR.finditer(code):
                defined.setdefault(m.group(1).lower(), set())
        else:
            continue
        for text in texts:
            if _CREATE_TABLE.search(text):
                for table, cols in _parse_create_tables(text).items():
                    defined.setdefault(table, set()).update(cols)
            for t, c in _ALTER_ADD_COLUMN.findall(text):
                if t.lower() in defined:
                    defined[t.lower()].add(c.lower())
    return defined


def check_sql_consistency(files: Dict[str, str]) -> List[IntegrationFinding]:
    defined: Dict[str, Set[str]] = {}
    altered: List[Tuple[str, str]] = []  # (tablo, sütun) — ALTER TABLE ... ADD COLUMN
    sources: List[str] = []
    for path, code in files.items():
        low = path.lower()
        if low.endswith(".sql"):
            defined.update(_parse_create_tables(code))
            altered.extend((t.lower(), c.lower()) for t, c in _ALTER_ADD_COLUMN.findall(code))
        elif low.endswith(".py"):
            for s in _sql_strings(code):
                if _CREATE_TABLE.search(s):
                    defined.update(_parse_create_tables(s))
                altered.extend((t.lower(), c.lower()) for t, c in _ALTER_ADD_COLUMN.findall(s))
            for m in _TABLENAME_ATTR.finditer(code):
                defined.setdefault(m.group(1).lower(), set())
            sources.append(path)
    if not defined:
        return []  # şema pakette yok: karşılaştırma yapılamaz

    # Çalışırken eklenen sütunları şemaya kat (CREATE/ALTER sırası dosya sırasına bağlı kalmasın diye sonda).
    # Sütunu boş olan tablolara dokunulmaz: boş küme "sütunlar bilinmiyor" anlamına gelir, kontrol atlanır.
    for table, col in altered:
        if defined.get(table):
            defined[table].add(col)
    for cols in defined.values():
        if cols:
            cols |= RUNTIME_ADDED_COLUMNS

    findings: List[IntegrationFinding] = []
    seen: Set[Tuple[str, str]] = set()

    def add(path, key, issue, suggestion):
        if (path, key) not in seen:
            seen.add((path, key))
            findings.append(_finding(path, issue, suggestion))

    known = ", ".join(sorted(defined))
    for path in sources:
        for s in _sql_strings(files[path]):
            if not _SQL_START.match(s):
                continue
            for m in _SQL_TABLE_REF.finditer(s):
                table = m.group(1).lower()
                if table in _SQL_RESERVED or table in _SYSTEM_TABLES or table in defined:
                    continue
                add(path, f"t:{table}",
                    f"SQL sorgusu '{table}' tablosunu kullanıyor ama şemada bu tablo tanımlı değil (tanımlı: {known}).",
                    f"Şemadaki tablo adıyla hizalayın veya '{table}' tablosunu CREATE TABLE ile tanımlayın.")
            for m in _INSERT_COLS.finditer(s):
                table = m.group(1).lower()
                cols_def = defined.get(table)
                if not cols_def:
                    continue
                for col in (c.strip().strip("\"`[]").lower() for c in m.group(2).split(",")):
                    if col and col not in cols_def:
                        add(path, f"c:{table}.{col}",
                            f"INSERT sorgusu '{table}' tablosunda '{col}' sütununu kullanıyor ama şemada bu sütun yok.",
                            f"'{table}' sütunları: {', '.join(sorted(cols_def))}. Sütun adını düzeltin.")
            for m in _UPDATE_SET.finditer(s):
                table = m.group(1).lower()
                cols_def = defined.get(table)
                if not cols_def:
                    continue
                for col in re.findall(r"([A-Za-z_]\w*)\s*=", m.group(2)):
                    if col.lower() not in cols_def:
                        add(path, f"c:{table}.{col.lower()}",
                            f"UPDATE sorgusu '{table}' tablosunda '{col}' sütununu kullanıyor ama şemada bu sütun yok.",
                            f"'{table}' sütunları: {', '.join(sorted(cols_def))}. Sütun adını düzeltin.")
    return findings


# ---------------------------------------------------------------------------
# 5. Ortak sözleşme (shared_contract) uyumu: backend rotaları, sayfanın çağrıları, tablolar
# ---------------------------------------------------------------------------
# 4 Aralık: sözleşmesi /books ve /loans olan kütüphanede backend /api/v1/items yazdı, sayfa hiçbir uca
# fetch etmedi ve inceleme "APPROVED, 0 bulgu" verdi; çünkü yukarıdaki denetimler dosyaları yalnızca
# BİRBİRLERİYLE karşılaştırıyordu. Bu denetim her dosyayı Master'ın sözleşmesiyle karşılaştırır.
# Hiçbir şey eşleşmiyorsa CRITICAL (uygulama çalışmaz), kısmi uyumsuzluk WARNING üretir.
CONTRACT_FILE = "GENERAL"  # arayüz (review_panel._PSEUDO_PATHS) bunu dosya satırı olarak göstermez
_ALWAYS_SERVED = {("GET", "/"), ("GET", "/health")}
_PLUMBING_PATHS = {"/", "/health", "/register", "/login", "/docs", "/redoc", "/openapi.json", "/favicon.ico"}
_PAGE_EXT = (".html", ".htm", ".js", ".jsx", ".tsx")
_JS_STRING = re.compile(r"([`\"'])((?:\\.|(?!\1)[^\\\n])*)\1(\s*\+)?")
_LIST_LIMIT = 6


def contract_spec(contract: Any) -> Tuple[List[Tuple[str, str]], Dict[str, Set[str]]]:
    """([(METOD, yol)], {tablo: {alanlar}}); sözleşme yoksa/bozuksa ([], {})."""
    if not isinstance(contract, dict):
        return [], {}
    endpoints: List[Tuple[str, str]] = []
    for ep in contract.get("endpoints") or []:
        if isinstance(ep, dict):
            method = str(ep.get("method") or "GET").strip().upper()
            path = str(ep.get("path") or "").strip()
            if path.startswith("/") and (method, path) not in endpoints:
                endpoints.append((method, path))
    tables: Dict[str, Set[str]] = {}
    for ent in contract.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        name = str(ent.get("table") or ent.get("name") or "").strip().lower()
        if not name:
            continue
        fields = set()
        for f in ent.get("fields") or []:
            fname = f.get("name") if isinstance(f, dict) else f
            if isinstance(fname, str) and fname.strip():
                fields.add(fname.strip().lower())
        tables[name] = fields
    return endpoints, tables


def _contract_path_match(expected: List[str], actual: List[str]) -> bool:
    """
    Önek toleranslı eşleşme: '/books' ile '/api/v1/books' eşleşir (APIRouter/include_router öneki, /api).
    Fazla önek segmentleri sabit olmalıdır ve yalnızca parametreden oluşan bir yol ('/{id}') önek yutamaz;
    '/api/v1/items' ile '/books' eşleşmez. Parametreler ('{id}', ':id', '${id}') her segmentle eşleşir.
    """
    short, long_ = (expected, actual) if len(expected) <= len(actual) else (actual, expected)
    extra = len(long_) - len(short)
    if not short:
        return not long_
    if extra and ("*" in long_[:extra] or all(s == "*" for s in short)):
        return False
    return _seg_match(short, long_[extra:])


def _method_match(expected: str, actual: str) -> bool:
    return expected == actual or "*" in (expected, actual)


def _page_paths(code: str) -> List[List[str]]:
    """
    Sayfa kodundaki bütün yol benzeri metinler (fetch argümanı olması gerekmez): `${API}/books`,
    API_BASE + '/books', '/books/' + id, api('/books') gibi yardımcılar da yakalanır. "Sayfa hiçbir
    sözleşme ucuna başvurmuyor" CRITICAL bulgusu yalnızca burada hiçbir eşleşme yoksa üretilir.
    """
    out = []
    for m in _JS_STRING.finditer(code):
        text = m.group(2).strip()
        text = re.sub(r"^https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?", "", text)
        text = re.sub(r"^\$\{[^}]*\}", "", text)  # `${API_BASE}/books` -> /books
        if not text or " " in text or len(text) > 200 or not (text.startswith("/") or text.startswith("api/")):
            continue
        if text.split("?", 1)[0].lower().endswith(_STATIC_EXT):
            continue
        if m.group(3) and text.endswith("/"):
            text += "{x}"  # '/books/' + id
        segs = _segments(text)
        if segs:
            out.append(segs)
    return out


def _short_list(items: List[str]) -> str:
    more = len(items) - _LIST_LIMIT
    return ", ".join(items[:_LIST_LIMIT]) + (f" (+{more})" if more > 0 else "")


def _contract_finding(path: str, severity: str, issue: str, suggestion: str) -> IntegrationFinding:
    return IntegrationFinding(file_path=path, severity=severity, issue=issue, actionable_suggestion=suggestion)


def check_contract_conformance(files: Dict[str, str], contract: Any) -> List[IntegrationFinding]:
    """Paketi Master'ın ortak sözleşmesiyle karşılaştırır. Sözleşme yok/boşsa bunu bir WARNING olarak bildirir."""
    endpoints, tables = contract_spec(contract)
    if not endpoints and not tables:
        state = "yok" if not contract else "boş ya da okunamıyor (uç ve tablo içermiyor)"
        return [_contract_finding(
            CONTRACT_FILE, "WARNING",
            f"Ortak sözleşme (shared_contract) {state}; backend rotaları, sayfa çağrıları ve tablolar "
            "doğrulanamadığı için paket otomatik olarak onaylanmadı.",
            "Master planının sözleşme ürettiğini ve Integration görevine context_artifacts.shared_contract "
            "olarak iletildiğini doğrulayın; ya da paketi elle inceleyin.",
        )]

    findings: List[IntegrationFinding] = []
    code_files = {p: c for p, c in files.items() if not _is_test_file(p)}
    required = [(m, p) for m, p in endpoints if (m, p) not in _ALWAYS_SERVED]

    # --- 5a. Backend rotaları <-> sözleşme uçları
    if required:
        routes = backend_routes(code_files)
        route_segs = [(f, m, p, _segments(p)) for f, m, p in routes]
        backend_file = next((f for f, *_ in routes), None) or next(
            (p for p in code_files if p.lower().endswith(".py")), CONTRACT_FILE)
        missing = [(m, p) for m, p in required
                   if not any(_method_match(m, rm) and _contract_path_match(_segments(p), rs)
                              for _f, rm, _p, rs in route_segs)]
        served = sorted({f"{m} {p}" for _f, m, p, _s in route_segs})
        if len(missing) == len(required):
            findings.append(_contract_finding(
                backend_file, "CRITICAL",
                f"Backend sözleşmedeki uçların hiçbirini sunmuyor. Beklenen: "
                f"{_short_list([f'{m} {p}' for m, p in required])}; backend'deki rotalar: "
                f"{_short_list(served) if served else 'hiç rota yok'}.",
                "Backend rotalarını sözleşmedeki yol ve metotlarla birebir aynı yazın "
                "(APIRouter/include_router önekleri dahil).",
            ))
        else:
            for m, p in missing:
                findings.append(_contract_finding(
                    backend_file, "WARNING",
                    f"Sözleşmedeki '{m} {p}' ucu backend'de tanımlı değil.",
                    f"Backend'e '{m} {p}' rotasını ekleyin.",
                ))
        extra = sorted({f"{m} {p}" for _f, m, p, rs in route_segs
                        if _join_paths(p) not in _PLUMBING_PATHS and m not in ("HEAD", "OPTIONS")
                        and not any(_method_match(em, m) and _contract_path_match(_segments(ep), rs)
                                    for em, ep in endpoints)})
        if extra:
            findings.append(_contract_finding(
                backend_file, "WARNING",
                f"Backend sözleşmede olmayan rotalar tanımlıyor: {_short_list(extra)}.",
                "Bu rotaları sözleşmedeki uçlarla hizalayın; sayfa ve testler yalnızca sözleşmeyi kullanır.",
            ))

    # --- 5b. Sayfanın çağrıları <-> sözleşme uçları
    pages = {p: c for p, c in code_files.items() if p.lower().endswith(_PAGE_EXT)}
    if required and pages:
        contract_segs = [_segments(p) for _m, p in required]
        referenced = any(_contract_path_match(cs, ps) for code in pages.values()
                         for ps in _page_paths(code) for cs in contract_segs)
        page_file = next((p for p in pages if p.lower().endswith((".html", ".htm"))), next(iter(pages)))
        if not referenced:
            findings.append(_contract_finding(
                page_file, "CRITICAL",
                f"Sayfa sözleşmedeki uçların hiçbirini çağırmıyor (beklenen: "
                f"{_short_list([f'{m} {p}' for m, p in required])}); veriler backend'den gelmiyor.",
                "Sayfadaki verileri fetch ile sözleşme uçlarından yükleyin ve formları bu uçlara gönderin; "
                "sabit örnek veri kullanmayın.",
            ))
        allowed = [_segments(p) for _m, p in endpoints] + [_segments(p) for p in _PLUMBING_PATHS]
        off = []
        for path, url in _frontend_api_calls(pages):
            label = url.split("?", 1)[0]
            if label not in off and not any(_contract_path_match(a, _segments(url)) for a in allowed):
                off.append(label)
        if off:
            findings.append(_contract_finding(
                page_file, "WARNING",
                f"Sayfa sözleşmede olmayan adresleri çağırıyor: {_short_list(off)}.",
                "Sayfadaki fetch adreslerini sözleşmedeki uçlarla aynı yapın.",
            ))

    # --- 5c. Şema tabloları <-> sözleşme varlıkları
    if tables:
        defined = defined_tables(code_files)
        schema_file = next((p for p in code_files if p.lower().endswith(".sql")), CONTRACT_FILE)
        missing_tables = [t for t in tables if t not in defined]
        if not defined:
            findings.append(_contract_finding(
                schema_file, "WARNING",
                f"Pakette hiçbir tablo tanımı (CREATE TABLE) bulunamadı; sözleşme tabloları "
                f"({_short_list(list(tables))}) doğrulanamadı.",
                "Database ajanının şema dosyasını ürettiğini doğrulayın.",
            ))
        elif len(missing_tables) == len(tables):
            findings.append(_contract_finding(
                schema_file, "CRITICAL",
                f"Şema sözleşmedeki tabloların hiçbirini tanımlamıyor. Beklenen: {_short_list(list(tables))}; "
                f"tanımlı: {_short_list(sorted(defined))}.",
                "Tabloları sözleşmedeki adlarla oluşturun.",
            ))
        else:
            for t in missing_tables:
                findings.append(_contract_finding(
                    schema_file, "WARNING",
                    f"Sözleşmedeki '{t}' tablosu şemada tanımlı değil.",
                    f"'{t}' tablosunu sözleşmedeki alanlarla CREATE TABLE ile tanımlayın.",
                ))
            for t, fields in tables.items():
                cols = defined.get(t)
                lost = sorted(fields - cols - {"id"}) if cols else []
                if lost:
                    findings.append(_contract_finding(
                        schema_file, "WARNING",
                        f"'{t}' tablosunda sözleşmedeki alanlar eksik: {_short_list(lost)}.",
                        f"'{t}' tablosuna bu sütunları sözleşmedeki adlarla ekleyin.",
                    ))

    findings.sort(key=lambda f: f.severity != "CRITICAL")  # sınır uygulanırsa CRITICAL kaybolmasın
    return findings[:MAX_FINDINGS]


# ---------------------------------------------------------------------------
# 6. Yedek şablon (fallback) çıktıları
# ---------------------------------------------------------------------------
# 4 Aralık'taki /api/v1/items, BackendAgent'ın yedek şablonuydu (_generate_fallback_code): model cevap
# vermeyince ajan sabit bir dosya döndürür, sözleşmeyi ve Master'ın iskeletini yok sayar. Orkestratör bunu
# yalnızca uzak işçilerde başarısız sayar; yerel ajanın yedeği SUCCESS olarak incelemeye gelir.
# Önce ajanın kendi bildirdiği mod (upstream_artifacts[*].synthesis_mode / generation_mode), o bilgi yoksa
# (ör. şablon modunda Integration yalnızca task-qa-1'e bağlıdır) dosyadaki şablon işaretleri kullanılır.
FALLBACK_MODES = ("fallback", "safe_fallback", "template")  # orchestrator.FALLBACK_MODES ile aynı
_FALLBACK_MARKERS = (
    "Generated via BackendAgent Fallback Engine",  # backend_agent._generate_fallback_code
    "Generated via BackendAgent Failover Engine",  # backend_agent._generate_fallback_for_category
    "-- FALLBACK SCHEMA",                          # database_agent / backend_agent yedek şeması
)


def _artifact_kind(path: str) -> str:
    low = _norm(path).lower()
    if low.endswith(".sql"):
        return "şema"
    if low.endswith(_PAGE_EXT):
        return "sayfa"
    if low.endswith(".py") and not _is_test_file(path):
        return "backend"
    return "diğer"


def _match_paths(name: str, files: Dict[str, str]) -> List[str]:
    """Ajanın bildirdiği dosya adı -> paketteki yol (çalışma alanı yeniden adlandırmış olabilir)."""
    want = _norm(str(name or "")).lstrip("./")
    if not want:
        return []
    exact = [p for p in files if _norm(p).lstrip("./") == want]
    if exact:
        return exact
    base = want.split("/")[-1]
    by_base = [p for p in files if _norm(p).split("/")[-1] == base]
    return by_base if len(by_base) == 1 else []


def check_fallback_artifacts(files: Dict[str, str], upstream: Any = None,
                             contract: Any = None) -> List[IntegrationFinding]:
    """Yedek şablondan gelen dosyalar: sözleşme varken backend/sayfa/şema CRITICAL, diğerleri WARNING."""
    flagged: Dict[str, str] = {}
    for task_id, art in (upstream.items() if isinstance(upstream, dict) else []):
        if not isinstance(art, dict):
            continue
        mode = str(art.get("synthesis_mode") or art.get("generation_mode") or "").strip().lower()
        if mode not in FALLBACK_MODES:
            continue
        reason = art.get("fallback_reason")
        label = f"'{task_id}' görevi modelsiz üretildi: {mode}" + (f", {str(reason)[:120]}" if reason else "")
        for name in art.get("files_generated") or []:
            for path in _match_paths(name, files):
                flagged.setdefault(path, label)
    for path, code in files.items():
        if path not in flagged and any(m in str(code)[:4000] for m in _FALLBACK_MARKERS):
            flagged[path] = "dosyada yedek şablon işareti var"

    endpoints, tables = contract_spec(contract)
    has_contract = bool(endpoints or tables)
    findings: List[IntegrationFinding] = []
    for path, why in flagged.items():
        kind = _artifact_kind(path)
        critical = has_contract and kind != "diğer"
        consequence = ("sözleşmeyi uygulamayan sabit bir şablon" if has_contract
                       else "gereksinime özgü olmayan sabit bir şablon")
        findings.append(_contract_finding(
            path, "CRITICAL" if critical else "WARNING",
            f"'{path}' modelin değil yedek şablonun çıktısı ({why}); {consequence}.",
            "Görevi model erişilebilirken yeniden çalıştırın (Ollama bağlantısını / zaman aşımını kontrol edin); "
            "yedek şablon çıktısını teslim etmeyin.",
        ))
    findings.sort(key=lambda f: f.severity != "CRITICAL")
    return findings[:MAX_FINDINGS]


# ---------------------------------------------------------------------------
# 7. Doldurulmamış uç (stub): her çağrıda 501 / NotImplementedError / boş gövde
# ---------------------------------------------------------------------------
# Master'ın iskeleti (scaffold.backend_skeleton) her sözleşme ucunu `raise HTTPException(501, "not
# implemented")` stub'ı olarak verir; model doldurmazsa rota var görünür ama hiçbir zaman çalışmaz.
# Muhafazakâr: yalnızca ROTA fonksiyonlarına bakar (soyut sınıflardaki NotImplementedError serbest) ve
# stub ifadesinden önce başka bir çıkış (return/raise/yield) varsa koşullu sayıp bulgu üretmez. TODO yorumu
# tek başına bulgu değildir; yalnızca stub'ın gerekçesine eklenir.
# "TODO" yalnızca büyük harfle: görev uygulamalarında {"status": "todo"} meşru bir değerdir.
_PLACEHOLDER_TEXT = re.compile(r"^\s*(?:(?i:not\s+(?:yet\s+)?implemented)|TODO\b)")


def _is_501(node: Optional[ast.AST]) -> bool:
    """HTTPException(501, ...), HTTPException(status_code=501), JSONResponse(status_code=501), status.HTTP_501_..."""
    if isinstance(node, ast.Constant):
        return node.value == 501
    if isinstance(node, ast.Attribute):
        return "501" in node.attr
    if isinstance(node, ast.Call):
        code = node.args[0] if node.args and _call_name(node) == "HTTPException" else _keyword(node, "status_code")
        return _is_501(code)
    return False


def _is_placeholder_value(node: Optional[ast.AST]) -> bool:
    """return "not implemented" / {"detail": "TODO"} gibi yer tutucu yanıt."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return bool(_PLACEHOLDER_TEXT.match(node.value))
    if isinstance(node, ast.Dict):
        return bool(node.values) and all(_is_placeholder_value(v) for v in node.values)
    return False


def _stub_reason(func: ast.AST) -> Optional[str]:
    body = list(func.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]  # docstring
    if not body:
        return "gövdesi yalnızca açıklama metni"
    if all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)
                                       and s.value.value is Ellipsis) for s in body):
        return "gövdesi yalnızca pass / ..."
    for i, stmt in enumerate(body):
        reason = None
        if isinstance(stmt, ast.Raise) and stmt.exc is not None:
            exc = stmt.exc
            if (_call_name(exc) or getattr(exc, "id", "")) == "NotImplementedError":
                reason = "NotImplementedError fırlatıyor"
            elif _is_501(exc):
                reason = "her çağrıda 501 (not implemented) dönüyor"
        elif isinstance(stmt, ast.Return) and stmt.value is not None:
            if _is_501(stmt.value):
                reason = "her çağrıda 501 yanıtı dönüyor"
            elif _is_placeholder_value(stmt.value):
                reason = "yer tutucu yanıt dönüyor ('not implemented' / 'TODO')"
        if reason:
            earlier_exit = any(isinstance(n, (ast.Return, ast.Raise, ast.Yield, ast.YieldFrom))
                               for s in body[:i] for n in ast.walk(s))
            return None if earlier_exit else reason
    return None


def check_stub_endpoints(files: Dict[str, str], contract: Any = None) -> List[IntegrationFinding]:
    """Doldurulmamış rota fonksiyonları: sözleşme ucuna karşılık geliyorsa CRITICAL, değilse WARNING."""
    endpoints, _tables = contract_spec(contract)
    full_paths: Dict[Tuple[str, int], List[Tuple[str, str]]] = {}
    for f, m, p, line in _route_index(files):
        if line is not None:
            full_paths.setdefault((f, line), []).append((m, p))

    findings: List[IntegrationFinding] = []
    for path, code in files.items():
        if not path.lower().endswith(".py") or _is_test_file(path):
            continue
        tree = _parse(code)
        if tree is None:
            continue
        lines = code.splitlines()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            routes = full_paths.get((path, node.lineno))
            if not routes:
                continue  # rota değil: soyut metot, yardımcı fonksiyon vb.
            reason = _stub_reason(node)
            if reason is None:
                continue
            source = "\n".join(lines[node.lineno - 1: getattr(node, "end_lineno", node.lineno)])
            if "TODO" in source:
                reason += "; TODO notu duruyor"
            in_contract = [f"{m} {p}" for m, p in routes
                           if any(_method_match(em, m) and _contract_path_match(_segments(ep), _segments(p))
                                  for em, ep in endpoints)]
            label = ", ".join(in_contract or [f"{m} {p}" for m, p in routes])
            findings.append(_contract_finding(
                path, "CRITICAL" if in_contract else "WARNING",
                f"'{label}' ucu doldurulmamış: {node.name}() {reason} (satır {node.lineno}).",
                f"{node.name}() gövdesine gerçek iş mantığını yazın; stub'ı teslim etmeyin.",
            ))
    findings.sort(key=lambda f: f.severity != "CRITICAL")
    return findings[:MAX_FINDINGS]


# ---------------------------------------------------------------------------
# 8. Tanımsız adlar ve eksik importlar
# ---------------------------------------------------------------------------
# Muhafazakâr ve kapsamdan bağımsızdır: dosyanın HERHANGİ bir yerinde bağlanan (atama, parametre, import,
# def/class, for/with/except/match hedefi, global...) bir ad her yerde tanımlı sayılır. Böylece bazı
# hatalar kaçar ama yanlış alarm çıkmaz. Ad dinamik üretilebiliyorsa (import *, globals()/locals()/
# vars()/exec/eval, modül __getattr__) dosya hiç denetlenmez.
# Önem: modül yüklenirken çalışan kodda (ör. `app = FastAPI()`) uygulama hiç başlamaz -> CRITICAL;
# fonksiyon gövdesi, lambda ve `if __name__ == "__main__":` içinde -> WARNING; test dosyalarında her zaman
# WARNING. Tip açıklamaları: `from __future__ import annotations` YOKSA Python bunları `def` satırı (imza) ya
# da modül/sınıf düzeyindeki `x: T` satırı çalışırken değerlendirir, yani modül seviyesindeki bir fonksiyonun
# imzasındaki eksik `Optional` uygulamayı başlatmaz -> CRITICAL. Varsa açıklamalar değerlendirilmez -> WARNING.
# (Python 3.14 açıklamaları zaten geç değerlendirir; üretilen kodun hangi sürümde çalışacağı bilinmediği
# için eski sürümlerin davranışı esas alınır.) Fonksiyon içindeki yerel `x: T` hiç değerlendirilmez.
_IMPLICIT_NAMES = {"__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__", "__path__",
                   "__builtins__", "__annotations__", "__dict__", "__class__", "__debug__", "__cached__",
                   "__qualname__", "__module__"}
_BUILTIN_NAMES = set(dir(builtins))
_DYNAMIC_SCOPE_CALLS = {"globals", "locals", "exec", "eval"}
_IMPORT_HINTS: Dict[str, str] = {
    **{n: f"from fastapi import {n}" for n in (
        "FastAPI", "APIRouter", "HTTPException", "Depends", "Header", "Query", "Body", "Form", "Request",
        "Response", "status", "Cookie", "File", "UploadFile", "BackgroundTasks")},
    **{n: f"from fastapi.responses import {n}" for n in (
        "JSONResponse", "HTMLResponse", "FileResponse", "RedirectResponse", "PlainTextResponse")},
    "CORSMiddleware": "from fastapi.middleware.cors import CORSMiddleware",
    "StaticFiles": "from fastapi.staticfiles import StaticFiles",
    "TestClient": "from fastapi.testclient import TestClient",
    **{n: f"from pydantic import {n}" for n in ("BaseModel", "Field", "EmailStr", "validator", "field_validator")},
    **{n: f"from typing import {n}" for n in (
        "Optional", "List", "Dict", "Any", "Union", "Tuple", "Set", "Callable", "Iterable", "Literal")},
    **{n: f"import {n}" for n in (
        "os", "sys", "json", "re", "time", "uuid", "hashlib", "secrets", "sqlite3", "logging", "random",
        "math", "pytest", "uvicorn", "requests", "httpx", "shutil", "tempfile")},
    "datetime": "from datetime import datetime", "date": "from datetime import date",
    "timedelta": "from datetime import timedelta", "Path": "from pathlib import Path",
}


def _bound_names(tree: ast.AST) -> Set[str]:
    bound: Set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(n.name)
        elif isinstance(n, ast.arg):
            bound.add(n.arg)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound.update(a.asname or a.name.split(".")[0] for a in n.names)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            bound.update(n.names)
        elif isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
            bound.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            bound.add(n.rest)
        elif type(n).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple") and isinstance(n.name, str):
            bound.add(n.name)  # def f[T](x: T): ... (3.12+); `type X = ...` adı Name(Store) olarak gelir
    return bound


def _has_dynamic_scope(tree: ast.AST) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names):
            return True
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "__getattr__":
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            if n.func.id in _DYNAMIC_SCOPE_CALLS or (n.func.id == "vars" and not n.args):
                return True
        if isinstance(n, ast.ExceptHandler) and "NameError" in ast.dump(n.type or ast.Pass()):
            return True  # NameError'ı bilerek yakalayan kod
    return False


def _is_main_guard(test: ast.AST) -> bool:
    return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"
            and any(_str_value(c) == "__main__" for c in test.comparators))


def _has_future_annotations(tree: ast.AST) -> bool:
    return any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
               and any(a.name == "annotations" for a in n.names) for n in getattr(tree, "body", []))


def _name_loads(tree: ast.AST) -> List[Tuple[ast.Name, bool, bool]]:
    """(Name, modül yüklenirken mi çalışıyor, tip açıklaması mı) üçlüleri."""
    out: List[Tuple[ast.Name, bool, bool]] = []
    lazy = _has_future_annotations(tree)

    def annotation(node: ast.AST, deferred: bool) -> None:
        # __future__ annotations yoksa açıklama, içinde bulunduğu satırla aynı anda değerlendirilir
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                out.append((n, not (deferred or lazy), True))

    def walk(node: ast.AST, deferred: bool) -> None:
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                out.append((node, not deferred, False))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for n in node.decorator_list + args.defaults + [d for d in args.kw_defaults if d is not None]:
                walk(n, deferred)
            for a in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
                if a is not None and a.annotation is not None:
                    annotation(a.annotation, deferred)
            if node.returns is not None:
                annotation(node.returns, deferred)
            for s in node.body:
                walk(s, True)
            return
        if isinstance(node, ast.Lambda):
            for n in node.args.defaults + [d for d in node.args.kw_defaults if d is not None]:
                walk(n, deferred)
            walk(node.body, True)
            return
        if isinstance(node, ast.AnnAssign):
            annotation(node.annotation, deferred)  # fonksiyon içindeyse deferred=True: hiç değerlendirilmez
            if node.value is not None:
                walk(node.value, deferred)
            walk(node.target, deferred)
            return
        if isinstance(node, ast.If) and _is_main_guard(node.test):
            for s in node.body:
                walk(s, True)
            for s in node.orelse:
                walk(s, deferred)
            return
        for child in ast.iter_child_nodes(node):
            walk(child, deferred)

    walk(tree, False)
    return out


def check_undefined_names(files: Dict[str, str]) -> List[IntegrationFinding]:
    findings: List[IntegrationFinding] = []
    for path, code in files.items():
        if not path.lower().endswith(".py"):
            continue
        tree = _parse(code)
        if tree is None or _has_dynamic_scope(tree):
            continue
        known = _bound_names(tree) | _BUILTIN_NAMES | _IMPLICIT_NAMES
        # ad -> (ilk satır, modül yüklenirken mi, yükleme anındaki kullanımların hepsi tip açıklaması mı)
        missing: Dict[str, Tuple[int, bool, bool]] = {}
        for node, at_import, is_annotation in _name_loads(tree):
            if node.id in known:
                continue
            line, crit, only_ann = missing.get(node.id, (node.lineno, False, True))
            if at_import:
                only_ann = only_ann and is_annotation
            missing[node.id] = (min(line, node.lineno), crit or at_import, only_ann)
        for name, (line, at_import, only_ann) in sorted(missing.items(), key=lambda kv: kv[1][0]):
            critical = at_import and not _is_test_file(path)
            if at_import and only_ann:
                when = ("tip açıklaması tanım anında değerlendirilir (from __future__ import annotations yok); "
                        "uygulama hiç başlamaz")
            elif at_import:
                when = "modül yüklenirken çalışan kodda; uygulama hiç başlamaz"
            else:
                when = "çağrıldığında NameError verir"
            hint = _IMPORT_HINTS.get(name)
            issue = (f"Eksik import: '{name}' kullanılıyor ama içe aktarılmamış (satır {line}; {when})." if hint
                     else f"'{name}' adı kullanılıyor ama dosyada hiçbir yerde tanımlanmamış ya da içe "
                          f"aktarılmamış (satır {line}; {when}).")
            findings.append(_contract_finding(
                path, "CRITICAL" if critical else "WARNING", issue,
                f"Dosyanın başına `{hint}` ekleyin." if hint
                else f"'{name}' adını tanımlayın, doğru modülden içe aktarın ya da yazımını düzeltin.",
            ))
    findings.sort(key=lambda f: f.severity != "CRITICAL")
    return findings[:MAX_FINDINGS]


# ---------------------------------------------------------------------------
# Giriş noktası
# ---------------------------------------------------------------------------
_CROSS_FILE_LABELS = {
    "check_local_imports": "Yerel import tutarlılığı",
    "check_route_consistency": "Arayüz-backend rota tutarlılığı",
    "check_sql_consistency": "SQL tablo/sütun tutarlılığı",
}


def check_cross_file_consistency(files: Dict[str, str]) -> List[IntegrationFinding]:
    """
    Üç denetimi çalıştırır; biri hata verirse diğerleri etkilenmez, integration akışı bozulmaz.
    5 Ara: çöken denetim eskiden sessizce atlanıyordu (`except: continue`) ve paket o denetimden geçmiş
    gibi APPROVED olabiliyordu. Artık "denetim çalıştırılamadı" WARNING'i üretilir; bu uyarılar bulgu
    sınırından (MAX_FINDINGS) etkilenmesin diye listenin başına konur.
    """
    findings: List[IntegrationFinding] = []
    failures: List[IntegrationFinding] = []
    for name, label in _CROSS_FILE_LABELS.items():
        try:
            # çağrı anında modülden aranır: testler denetimleri tek tek yamalayabilir
            findings.extend(getattr(sys.modules[__name__], name)(files))
        except Exception as exc:
            failures.append(_finding(
                CONTRACT_FILE,
                f"{label} denetimi çalıştırılamadı ({type(exc).__name__}); paket bu açıdan doğrulanamadı.",
                "Paketi bu açıdan elle inceleyin.",
            ))
    return failures + findings[:MAX_FINDINGS]
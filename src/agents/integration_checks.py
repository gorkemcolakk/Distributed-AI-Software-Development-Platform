"""
Integration Agent için deterministik (modelsiz) denetimler — S5 iyileştirmeleri.

phi4-mini:3.8b dosyalar arası tutarsızlıkları (tablo/sütun adı, rota, import) bulamadığı için
bu kontroller kural tabanlı çalışır. Tasarım ilkeleri:
- Yalnızca WARNING üretir (REVIEW_REQUIRED); asla görevi tek başına REJECTED yapmaz.
- Muhafazakârdır: emin olamadığı durumda bulgu üretmez (yanlış alarm, demoda eksik bulgudan kötüdür).
- Bir kontrol hata verirse integration akışını bozmaz (check_cross_file_consistency içinde izole).
"""
import ast
import re
from typing import Dict, List, Optional, Set, Tuple

from src.contracts import IntegrationFinding

MAX_FINDINGS = 10

# ---------------------------------------------------------------------------
# 1. HTML '<' '>' sayımı (ok fonksiyonu yanlış uyarısı düzeltmesi)
# ---------------------------------------------------------------------------
_SCRIPT_STYLE = re.compile(r"(?is)(<(script|style)\b[^>]*>)(.*?)(</\2\s*>)")
_HTML_COMMENT = re.compile(r"(?s)<!--.*?-->")
_OPERATORS = re.compile(r"=>|->|<=|>=")


def count_html_angle_brackets(html: str) -> Tuple[int, int]:
    """
    HTML etiketleri için '<' ve '>' sayısını döndürür. Etiket olmayan kullanımlar sayılmaz:
    - <script>/<style> içeriği (JS operatörleri, CSS 'ul > li' seçicisi),
    - HTML yorumları,
    - '=>', '->', '<=', '>=' operatörleri (ör. inline onclick="x => y").
    """
    text = _HTML_COMMENT.sub("", html)
    text = _SCRIPT_STYLE.sub(lambda m: m.group(1) + m.group(4), text)
    text = _OPERATORS.sub("", text)
    return text.count("<"), text.count(">")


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
_ROUTE_DECORATOR = re.compile(
    r"@\s*\w+(?:\.\w+)*\.(?:get|post|put|delete|patch|api_route)\(\s*[rRbBuU]?[\"']([^\"']*)[\"']"
)
_ROUTER_PREFIX = re.compile(r"(?:APIRouter|include_router)\([^)]*?prefix\s*=\s*[\"']([^\"']*)[\"']", re.S)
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
        if (s.startswith("{") and s.endswith("}")) or "${" in s or s.startswith(":"):
            s = "*"
        segs.append(s.lower())
    return segs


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

    routes: List[List[str]] = []
    for code in backend_py.values():
        for m in _ROUTE_DECORATOR.finditer(code):
            routes.append(_segments(m.group(1)))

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
# Giriş noktası
# ---------------------------------------------------------------------------
def check_cross_file_consistency(files: Dict[str, str]) -> List[IntegrationFinding]:
    """Üç denetimi çalıştırır; biri hata verirse diğerleri etkilenmez, integration akışı bozulmaz."""
    findings: List[IntegrationFinding] = []
    for check in (check_local_imports, check_route_consistency, check_sql_consistency):
        try:
            findings.extend(check(files))
        except Exception:
            continue
    return findings[:MAX_FINDINGS]
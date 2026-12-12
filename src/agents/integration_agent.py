import os
import ast
import json
import time
import hashlib
import requests
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Union

try:
    from src.agents.base_agent import BaseAgent, TaskResult, AgentStatus, AgentCapabilityProfile
except ImportError:
    BaseAgent = object
    TaskResult = None
    AgentStatus = None
    AgentCapabilityProfile = None



def _env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


from src.contracts import (
    IntegrationFinding,
    IntegrationReportContract_v1,
    validate_master_tasks,
    ArtifactManifest,
    ManifestReportContract,
)
from src.agents.integration_checks import (
    CONTRACT_FILE,
    check_contract_conformance,
    check_created_status_expectations,
    check_duplicate_test_names,
    check_fallback_artifacts,
    check_import_time_network,
    check_test_routes_exist,
    check_tests_without_test_functions,
    check_cross_file_consistency,
    check_stub_endpoints,
    check_tests_target_backend,
    check_undefined_names,
    contract_spec,
    count_html_angle_brackets,
)

_STATUS_RANK = {"APPROVED": 0, "REVIEW_REQUIRED": 1, "REJECTED": 2}
# verify_final_package'ın klasörden okuduğu metin dosyaları ve atladığı klasörler
_PACKAGE_SUFFIXES = (".py", ".sql", ".html", ".htm", ".css", ".js", ".jsx", ".tsx")
_PACKAGE_SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git", "node_modules", "venv", ".venv"}
_PACKAGE_MAX_BYTES = 1_000_000


def _status_of(findings: List[IntegrationFinding]) -> str:
    if any(f.severity == "CRITICAL" for f in findings):
        return "REJECTED"
    if any(f.severity == "WARNING" for f in findings):
        return "REVIEW_REQUIRED"
    return "APPROVED"


class IntegrationAgent(BaseAgent if isinstance(BaseAgent, type) else object):
    """
    S3-05, S4-04 & S4-05: Gerçek çıktı dosyalarını (Python, SQL, UI/HTML/CSS/JS) okuyan,
    sözdizimi/statik analiz, dosya çakışması kontrolü, SHA-256 manifest üretimi
    ve yerel Ollama modeli (phi4-mini:3.8b) ile otomatik kod incelemesi (Code Review)
    ve paket birleştirme yapan Bütünleştirme Ajanı.
    """

    def __init__(
        self,
        agent_id: str = "integration_agent",
        name: str = "Integration Agent",
        model_name: str = "phi4-mini:3.8b",
        workspace_root: Optional[str] = None,
        ollama_url: Optional[str] = None,
        use_llm: Optional[bool] = None,
        **kwargs,
    ):
        profile = kwargs.pop("capability_profile", None)
        if profile is None and AgentCapabilityProfile is not None:
            profile = AgentCapabilityProfile(
                coding_score=78.0,
                reasoning_score=95.0,
                context_capacity=90.0,
                specialties=["integration", "code_review", "conflict_resolution", "deployment"],
            )

        if isinstance(BaseAgent, type) and BaseAgent is not object:
            try:
                super().__init__(
                    agent_id=agent_id,
                    name=name,
                    model_name=model_name,
                    capability_profile=profile,
                )
            except Exception:
                pass

        self.agent_id = agent_id or getattr(self, "agent_id", "integration_agent")
        self.name = name
        self.model_name = os.getenv("INTEGRATION_MODEL", model_name)
        self.workspace_root = os.path.abspath(workspace_root or os.getcwd())

        base_host = (
            ollama_url
            or os.getenv("OLLAMA_BASE_URL")
            or os.getenv("OLLAMA_HOST")
            or "http://localhost:11434"
        ).rstrip("/")
        if base_host.endswith("/api/generate"):
            self.ollama_generate_url = base_host
        else:
            self.ollama_generate_url = f"{base_host}/api/generate"

        # Master'ın WORKER_HTTP_TIMEOUT'u 180 sn: LLM zaman aşımı bunun ALTINDA kalmalı ki
        # statik analiz sonucu master pes etmeden dönebilsin.
        self.ollama_timeout = float(os.getenv("OLLAMA_TIMEOUT", "150"))
        self.ollama_keep_alive = os.getenv("INTEGRATION_KEEP_ALIVE", "30m")
        self.llm_num_predict = int(os.getenv("INTEGRATION_NUM_PREDICT", "400"))
        self.llm_num_ctx = int(os.getenv("INTEGRATION_NUM_CTX", "4096"))
        self.llm_max_chars_per_file = int(os.getenv("INTEGRATION_MAX_CHARS_PER_FILE", "600"))
        self.llm_max_total_chars = int(os.getenv("INTEGRATION_MAX_TOTAL_CHARS", "4000"))
        # Same switch style as the other agents (BACKEND_AGENT_USE_OLLAMA, ...); tests pass use_llm=False
        self.use_llm = _env_flag("INTEGRATION_AGENT_USE_OLLAMA", True) if use_llm is None else bool(use_llm)
        # (review_mode, fallback_reason) of the last LLM review: "llm" / "fallback" / "static"
        self._llm_outcome: Tuple[str, Optional[str]] = ("static", None)

        # Master motoru ve arayüz uyumluluğu: status her zaman AgentStatus kalmalı
        if not hasattr(self, "status") or self.status is None or isinstance(self.status, str):
            self.status = AgentStatus.IDLE if AgentStatus is not None else "IDLE"

        if not hasattr(self, "current_tasks") or self.current_tasks is None:
            self.current_tasks = []

        if not hasattr(self, "capabilities") or self.capabilities is None:
            if profile is not None:
                self.capabilities = profile
            else:
                class IntegrationCaps:
                    def __init__(self):
                        self.coding_score = 78.0
                        self.reasoning_score = 95.0
                        self.context_capacity = 90.0
                        self.specialties = ["integration", "code_review", "conflict_resolution", "deployment"]
                        self.provenance = {
                            "coding": "estimated",
                            "reasoning": "estimated",
                            "context_capacity": "estimated",
                        }

                    def calculate_fit_score(self, category):
                        return 89.5

                    def model_dump(self):
                        return {
                            "coding_score": self.coding_score,
                            "reasoning_score": self.reasoning_score,
                            "context_capacity": self.context_capacity,
                            "specialties": self.specialties,
                            "provenance": self.provenance,
                        }

                    def dict(self):
                        return self.model_dump()

                self.capabilities = IntegrationCaps()

    def generate_artifact_manifest(self, run_id: str, artifacts: Dict[str, str]) -> ManifestReportContract:
        """
        Gelen dosya içeriklerinin boyutunu ve SHA-256 özetini hesaplar;
        boş veya geçersiz olanları raporlar ve kataloglar (S3-05).
        """
        manifests = []
        missing_or_empty = []

        for file_path, content in artifacts.items():
            if not content or not str(content).strip():
                missing_or_empty.append(file_path)
                continue

            content_bytes = str(content).encode("utf-8")
            size_bytes = len(content_bytes)
            sha256_hash = hashlib.sha256(content_bytes).hexdigest()
            file_name = os.path.basename(file_path)

            manifests.append(
                ArtifactManifest(
                    file_name=file_name,
                    relative_path=file_path,
                    size_bytes=size_bytes,
                    sha256_hash=sha256_hash,
                )
            )

        status = "COMPLETED" if not missing_or_empty else "REVIEW_REQUIRED"

        return ManifestReportContract(
            run_id=run_id or "unknown_run",
            manifests=manifests,
            missing_or_empty_files=missing_or_empty,
            catalog_status=status,
        )

    def warm_up(self, timeout: Optional[float] = None) -> bool:
        """
        S5: Demo/prova öncesi modeli belleğe yükler (boş prompt + keep_alive). Soğuk başlangıç
        ~6 sn, sıcak ~1,5 sn olduğundan ilk gerçek istek timeout riskini azaltır.
        Hata verse bile asla istisna fırlatmaz; yüklenebildiyse True döner.
        """
        try:
            response = requests.post(
                self.ollama_generate_url,
                json={
                    "model": self.model_name,
                    "prompt": "",
                    "stream": False,
                    "keep_alive": self.ollama_keep_alive,
                },
                timeout=timeout if timeout is not None else min(self.ollama_timeout, 120.0),
            )
            return response.status_code == 200
        except Exception:
            return False

    def _is_safe_path(self, file_path: str) -> bool:
        """Dosya yolunun çalışma alanı (workspace) dışına çıkıp çıkmadığını kontrol eder."""
        if ".." in file_path.replace("\\", "/").split("/"):
            return False
        abs_target = os.path.abspath(os.path.join(self.workspace_root, file_path))
        return abs_target.startswith(self.workspace_root)

    @staticmethod
    def _html_brackets_unbalanced(text_content: str) -> bool:
        """S5: '=>' '->' '<=' '>=' ile <script>/<style> içeriği sayıma katılmaz (ok fonksiyonu yanlış uyarısı düzeltmesi)."""
        lt, gt = count_html_angle_brackets(text_content)
        return lt != gt

    def _check_ui_syntax(self, file_path: str, text_content: str) -> List[IntegrationFinding]:
        """
        S4-05 Checklist 1 & 2: Üretilen gerçek UI dosyalarını (.html, .htm, .css, .js)
        sözdizimi ve yapısal bütünlük açısından denetler.
        """
        ui_findings: List[IntegrationFinding] = []
        lower_path = file_path.lower()

        if lower_path.endswith((".html", ".htm")):
            if "<" not in text_content or ">" not in text_content:
                ui_findings.append(
                    IntegrationFinding(
                        file_path=file_path,
                        severity="CRITICAL",
                        issue="HTML dosyasında geçerli hiçbir HTML etiketi bulunamadı.",
                        actionable_suggestion=f"'{file_path}' dosyasına geçerli HTML yapısı (<html>, <body> vb.) ekleyin.",
                    )
                )
            elif self._html_brackets_unbalanced(text_content):
                ui_findings.append(
                    IntegrationFinding(
                        file_path=file_path,
                        severity="WARNING",
                        issue="HTML dosyasında açılan ve kapanan açısal parantez ('<', '>') sayıları eşleşmiyor.",
                        actionable_suggestion=f"'{file_path}' içindeki kapanmamış HTML etiketlerini kontrol edin.",
                    )
                )

        elif lower_path.endswith((".css", ".js", ".jsx", ".tsx")):
            if text_content.count("{") != text_content.count("}"):
                ui_findings.append(
                    IntegrationFinding(
                        file_path=file_path,
                        severity="CRITICAL",
                        issue="UI dosyasında süslü parantez ('{' ve '}') dengesizliği (syntax hatası) tespit edildi.",
                        actionable_suggestion=f"'{file_path}' dosyasındaki açık kalan blok parantezlerini kapatın.",
                    )
                )

        return ui_findings

    def _review_with_llm(
        self,
        valid_files: Dict[str, str],
        task_description: str = "",
        shared_contract: Any = None,
    ) -> Tuple[str, List[IntegrationFinding]]:
        """
        S4-05: Yerel Ollama modelini (phi4-mini:3.8b) çağırarak üretilen kod dosyalarını
        mimari uyum, eksik import/tablo referansı ve kod kalitesi açısından inceler.
        """
        self._llm_outcome = ("static", None)
        if not valid_files:
            return "", []

        # CPU-only makinelerde (ör. i7-1255U) prompt boyutu doğrudan süreyi belirler:
        # dosya başına ve toplamda karakter sınırı koyuyoruz.
        snippets = []
        total_chars = 0
        skipped_files: List[str] = []
        for path, code in valid_files.items():
            snippet = str(code)[:self.llm_max_chars_per_file]
            if total_chars + len(snippet) > self.llm_max_total_chars:
                skipped_files.append(path)
                continue
            total_chars += len(snippet)
            snippets.append(f"--- FILE: {path} ---\n{snippet}")
        joined_files = "\n\n".join(snippets)
        skipped_note = ""
        if skipped_files:
            skipped_note = (
                f" ({len(skipped_files)} dosya boyut sınırı nedeniyle LLM incelemesine alınmadı: "
                f"{', '.join(skipped_files)})"
            )

        endpoints, tables = contract_spec(shared_contract)
        contract_note = ""
        if endpoints or tables:
            contract_note = (
                "Shared contract every file must follow (endpoints: "
                + ", ".join(f"{m} {p}" for m, p in endpoints)
                + "; tables: " + ", ".join(f"{t}({', '.join(sorted(c))})" for t, c in tables.items())
            )[:800] + ").\n"
        prompt = (
            "You are an expert Software Integration and Code Review Agent.\n"
            f"Task Context: {task_description or 'Integrate and review multi-agent generated artifacts.'}\n"
            f"{contract_note}\n"
            "Inspect the following generated code files for cross-file consistency, missing references, "
            "security risks, or logical bugs. Respond ONLY with a valid JSON object in this exact schema:\n"
            "{\n"
            '  "summary": "Brief Turkish summary of code quality and integration compatibility",\n'
            '  "findings": [\n'
            "    {\n"
            '      "file_path": "filename",\n'
            '      "severity": "WARNING or INFO",\n'
            '      "issue": "Turkish description of the issue",\n'
            '      "actionable_suggestion": "Turkish actionable fix suggestion"\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "Report at most 5 findings. Keep every text field under 200 characters.\n"
            "If there are no issues, return an empty list [] for findings.\n\n"
            f"{joined_files}"
        )

        try:
            response = requests.post(
                self.ollama_generate_url,
                json={
                    "model": self.model_name,
                    "prompt": prompt,
                    "stream": False,
                    "format": "json",
                    "keep_alive": self.ollama_keep_alive,
                    "options": {
                        "temperature": 0.1,
                        "seed": 42,
                        "num_predict": self.llm_num_predict,
                        "num_ctx": self.llm_num_ctx,
                    },
                },
                timeout=self.ollama_timeout,
            )
            if response.status_code != 200:
                self._llm_outcome = ("fallback", f"HTTP_{response.status_code}")
                return f"LLM incelemesi atlandı (HTTP {response.status_code}).", []

            raw_text = (response.json().get("response") or "").strip()
            if not raw_text:
                self._llm_outcome = ("fallback", "EMPTY_RESPONSE")
                return "LLM boş yanıt döndürdü; statik analiz sonuçları geçerlidir.", []

            self._llm_outcome = ("llm", None)

            cleaned = raw_text
            if "```json" in cleaned:
                cleaned = cleaned.split("```json", 1)[1].split("```", 1)[0].strip()
            elif "```" in cleaned:
                cleaned = cleaned.split("```", 1)[1].split("```", 1)[0].strip()

            llm_findings: List[IntegrationFinding] = []
            try:
                start_idx = cleaned.find("{")
                end_idx = cleaned.rfind("}")
                if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                    parsed = json.loads(cleaned[start_idx : end_idx + 1])
                    summary_text = str(parsed.get("summary") or "").strip()
                    for item in parsed.get("findings") or []:
                        if isinstance(item, dict) and item.get("issue"):
                            sev = str(item.get("severity", "INFO")).upper()
                            if sev not in ("CRITICAL", "WARNING", "INFO"):
                                sev = "INFO"
                            if sev == "CRITICAL":
                                sev = "WARNING"
                            llm_findings.append(
                                IntegrationFinding(
                                    file_path=str(item.get("file_path") or "GENERAL"),
                                    severity=sev,
                                    issue=str(item.get("issue")),
                                    actionable_suggestion=str(
                                        item.get("actionable_suggestion")
                                        or "İlgili dosyadaki modül uyumluluğunu kontrol edin."
                                    ),
                                )
                            )
                    return (summary_text or raw_text[:400]) + skipped_note, llm_findings
            except Exception:
                pass

            return raw_text[:500] + skipped_note, []
        except Exception as exc:
            reason = "TIMEOUT" if "timeout" in type(exc).__name__.lower() else "CONNECTION_ERROR"
            self._llm_outcome = ("fallback", reason)
            return f"Yerel model ({self.model_name}) bağlantısı kurulamadı, statik analiz uygulandı: {exc}", []

    def inspect_artifacts(
        self,
        artifacts: Dict[str, str],
        run_id: Optional[str] = None,
        artifact_sources: Optional[Dict[str, List[str]]] = None,
        create_package_dir: Optional[str] = None,
        conflicts_log: Optional[List[Dict[str, Any]]] = None,
        use_llm: Optional[bool] = None,
        task_description: str = "",
        shared_contract: Any = None,
        upstream_artifacts: Any = None,
    ) -> IntegrationReportContract_v1:
        """
        S4-04 & S4-05: Gerçek çıktı dosyalarını (Python, SQL, UI) okur, çakışmaları ve sentaks
        hatalarını denetler, yerel model (phi4-mini:3.8b) ile kod inceleme raporu üretir
        ve tüm zorunlu denetimler geçtiğinde birleştirilmiş paketi onaylar.

        shared_contract: Master'ın ortak sözleşmesi. Dosyalar bununla karşılaştırılır; yoksa ya da boşsa
        paket doğrulanamadığı için APPROVED dönmez (REVIEW_REQUIRED).
        upstream_artifacts: üst görevlerin özet çıktıları (orkestratörün context_artifacts.upstream_artifacts'ı);
        synthesis_mode / generation_mode yedek şablonu gösteriyorsa o görevin dosyaları bulgu olur.
        """
        findings: List[IntegrationFinding] = []
        inspected: List[str] = []
        conflicts: List[str] = []
        resolved_count = 0
        valid_files_for_llm: Dict[str, str] = {}

        # 1a. Workspace / Şema Çakışma Kayıtları (S4-04)
        for conf in conflicts_log or []:
            c_path = conf.get("file_path") or "UNKNOWN"
            if c_path not in conflicts:
                conflicts.append(c_path)
            resolution = conf.get("resolution")
            detail = conf.get("detail") or f"{conf.get('conflict_type', 'PATH')} çakışması ({resolution})."
            if resolution in ("RENAMED", "DEDUPLICATED"):
                resolved_count += 1
                findings.append(
                    IntegrationFinding(
                        file_path=conf.get("resolved_path") or c_path,
                        severity="INFO",
                        issue=f"Çakışma çözüldü ({resolution}): {detail}",
                        actionable_suggestion="Çalışma alanında her iki sürüm de korundu; birleştirme gerekip gerekmediğini kontrol edin.",
                    )
                )
            else:
                findings.append(
                    IntegrationFinding(
                        file_path=c_path,
                        severity="WARNING",
                        issue=f"Şema/Dosya çakışması tespit edildi: {detail}",
                        actionable_suggestion="Çakışan tablo veya dosya tanımlarını tek şemada hizalayın.",
                    )
                )

        # 1b. Çakışma Kontrolü (çözülmemiş çoklu üretici durumu)
        if artifact_sources:
            for path, producers in artifact_sources.items():
                if len(producers) > 1:
                    if path not in conflicts:
                        conflicts.append(path)
                    findings.append(
                        IntegrationFinding(
                            file_path=path,
                            severity="CRITICAL",
                            issue=f"Dosya yolu çakışması: '{path}' birden fazla ajan tarafından üretildi ({', '.join(producers)}).",
                            actionable_suggestion="Her ajanın farklı bir modül veya dosya yoluna çıktı ürettiğinden emin olun.",
                        )
                    )

        # 2. Hiç dosya yoksa
        if not artifacts:
            findings.append(
                IntegrationFinding(
                    file_path="WORKSPACE",
                    severity="CRITICAL",
                    issue="İncelenecek hiçbir gerçek çıktı dosyası (output_artifacts) bulunamadı.",
                    actionable_suggestion="İşçi ajanların çıktı ürettiğini ve bildirdiğini doğrulayın.",
                )
            )
            return IntegrationReportContract_v1(
                run_id=run_id,
                status="REJECTED",
                inspected_files=[],
                conflicts_detected=conflicts,
                conflicts_resolved=resolved_count,
                findings=findings,
                package_path=None,
                summary="Çıktı dosyası bulunamadığı için bütünleştirme reddedildi.",
            )

        # 3. Güvenlik, Varlık ve Sözdizimi (Python / SQL / UI) Denetimleri
        for file_path, content in artifacts.items():
            if not self._is_safe_path(file_path):
                findings.append(
                    IntegrationFinding(
                        file_path=file_path,
                        severity="CRITICAL",
                        issue="İzin verilen çalışma alanı dışına çıkan güvensiz dosya yolu tespit edildi.",
                        actionable_suggestion="Göreli ve çalışma alanı içinde kalan bir dosya yolu kullanın.",
                    )
                )
                continue

            inspected.append(file_path)

            actual_content = content
            full_disk_path = os.path.join(self.workspace_root, file_path)
            if (actual_content is None or actual_content == "") and os.path.isfile(full_disk_path):
                with open(full_disk_path, "r", encoding="utf-8", errors="ignore") as f:
                    actual_content = f.read()

            if not actual_content or not str(actual_content).strip():
                findings.append(
                    IntegrationFinding(
                        file_path=file_path,
                        severity="CRITICAL",
                        issue="Çıktı dosyası boş veya diskte bulunamadı.",
                        actionable_suggestion=f"'{file_path}' dosyasının içerik ürettiğinden emin olun.",
                    )
                )
                continue

            text_content = str(actual_content)
            valid_files_for_llm[file_path] = text_content
            lower_path = file_path.lower()

            # Python AST Sözdizimi Denetimi
            if lower_path.endswith(".py"):
                try:
                    ast.parse(text_content)
                except SyntaxError as e:
                    findings.append(
                        IntegrationFinding(
                            file_path=file_path,
                            severity="CRITICAL",
                            issue=f"Python sözdizimi (syntax) hatası: {e.msg} (Satır {e.lineno})",
                            actionable_suggestion=f"{file_path} dosyasının {e.lineno}. satırındaki yazım hatasını düzeltin.",
                        )
                    )

            # SQL Şema ve Sözdizimi Denetimi
            elif lower_path.endswith(".sql"):
                upper_sql = text_content.upper()
                sql_keywords = ("CREATE ", "SELECT ", "INSERT ", "UPDATE ", "ALTER ", "DROP ")
                if not any(kw in upper_sql for kw in sql_keywords):
                    findings.append(
                        IntegrationFinding(
                            file_path=file_path,
                            severity="WARNING",
                            issue="SQL dosyasında geçerli bir DDL/DML (CREATE/SELECT/INSERT) ifadesi görülmedi.",
                            actionable_suggestion=f"'{file_path}' dosyasının tablo veya sorgu tanımlarını içerdiğini kontrol edin.",
                        )
                    )

            # UI (HTML / CSS / JS) Sözdizimi Denetimi
            elif lower_path.endswith((".html", ".htm", ".css", ".js", ".jsx", ".tsx")):
                findings.extend(self._check_ui_syntax(file_path, text_content))

        # 3b. S5: Dosyalar arası tutarlılık (yerel import, arayüz↔backend rotası, SQL tablo/sütun).
        # Kural tabanlıdır; model bu tutarsızlıkları yakalayamadığı için modelden bağımsız çalışır.
        findings.extend(check_cross_file_consistency(valid_files_for_llm))

        # 3c. 5 Ara: Master'ın ortak sözleşmesine ve üretim biçimine karşı kural tabanlı denetimler.
        # 4 Aralık: /books-/loans sözleşmesine /api/v1/items yazan backend (BackendAgent'ın yedek şablonu) ve hiç
        # fetch etmeyen sayfa "APPROVED, 0 bulgu" almıştı. Bir denetim çökerse paket doğrulanmamış sayılır.
        fallback_files: set = set()  # yedek şablon bulgusu olan dosyalar: test denetimi onları tekrar raporlamaz

        def run_fallback_check() -> List[IntegrationFinding]:
            found = check_fallback_artifacts(valid_files_for_llm, upstream_artifacts, shared_contract)
            fallback_files.update(f.file_path for f in found)
            return found

        rule_checks = (
            ("Sözleşme uyum", lambda: check_contract_conformance(valid_files_for_llm, shared_contract)),
            ("Yedek şablon", run_fallback_check),
            ("Doldurulmamış uç (stub)", lambda: check_stub_endpoints(valid_files_for_llm, shared_contract)),
            ("Tanımsız ad / eksik import", lambda: check_undefined_names(valid_files_for_llm)),
            # 7 Ara: 6 Aralık kurs run'ında backend'i import etmeyen / TestClient'a URL veren test dosyası APPROVED aldı
            ("Test dosyası ↔ backend", lambda: check_tests_target_backend(valid_files_for_llm, skip=fallback_files)),
            # 7 Ara kör nokta ölçümü: bulgu yok -> APPROVED geçen test dosyası hataları
            ("Test fonksiyonu yok", lambda: check_tests_without_test_functions(valid_files_for_llm, skip=fallback_files)),
            ("Çift test adı", lambda: check_duplicate_test_names(valid_files_for_llm, skip=fallback_files)),
            ("Import anında ağ isteği", lambda: check_import_time_network(valid_files_for_llm, skip=fallback_files)),
            ("Testteki rota ↔ backend", lambda: check_test_routes_exist(valid_files_for_llm, skip=fallback_files)),
            ("201 rotasında 200 beklentisi",
             lambda: check_created_status_expectations(valid_files_for_llm, skip=fallback_files)),
        )
        for label, run_check in rule_checks:
            try:
                findings.extend(run_check())
            except Exception as exc:
                findings.append(
                    IntegrationFinding(
                        file_path=CONTRACT_FILE,
                        severity="WARNING",
                        issue=f"{label} denetimi çalıştırılamadı ({type(exc).__name__}); paket doğrulanamadı.",
                        actionable_suggestion="Paketi elle inceleyin.",
                    )
                )
        rule_status = _status_of(findings)

        # 4. S4-05: Yerel Ollama Modeli (phi4-mini:3.8b) ile Kod İncelemesi
        should_call_llm = use_llm if use_llm is not None else bool(self.use_llm)
        llm_summary = ""
        self._llm_outcome = ("static", None)
        if should_call_llm and valid_files_for_llm:
            llm_summary, llm_findings = self._review_with_llm(
                valid_files=valid_files_for_llm,
                task_description=task_description,
                shared_contract=shared_contract,
            )
            findings.extend(llm_findings)

        # 5. S4-05 Checklist 3: Zorunlu denetimler geçtiğinde APPROVED, aksi durumda REVIEW_REQUIRED veya REJECTED.
        # Kural tabanlı sonuç bir tabandır: model yalnızca durumu ağırlaştırabilir. Modelin özeti/yanıtı
        # ("uyumlu", "APPROVED", boş bulgu listesi) kural tabanlı bir CRITICAL/WARNING'i asla kaldıramaz.
        final_status = max(rule_status, _status_of(findings), key=_STATUS_RANK.__getitem__)

        # 6. S4-05 Checklist 4: Paket yolu YALNIZCA birleştirilmiş paket gerçekten oluşturulduysa raporlanır
        package_path = None
        if final_status == "APPROVED" and create_package_dir:
            written_files = 0
            os.makedirs(create_package_dir, exist_ok=True)
            for rel_path, file_text in valid_files_for_llm.items():
                if self._is_safe_path(rel_path) and file_text.strip():
                    target = os.path.join(create_package_dir, os.path.basename(rel_path))
                    with open(target, "w", encoding="utf-8") as f:
                        f.write(file_text)
                    if os.path.isfile(target):
                        written_files += 1
            if written_files > 0 and os.path.isdir(create_package_dir):
                package_path = os.path.abspath(create_package_dir)

        review_mode, fallback_reason = self._llm_outcome
        base_summary = f"{len(inspected)} dosya incelendi, {len(findings)} bulgu saptandı. Durum: {final_status}"
        if llm_summary:
            full_summary = f"{base_summary} | Model ({self.model_name}): {llm_summary}"
        else:
            full_summary = base_summary

        return IntegrationReportContract_v1(
            run_id=run_id,
            status=final_status,
            inspected_files=inspected,
            conflicts_detected=conflicts,
            conflicts_resolved=resolved_count,
            findings=findings,
            package_path=package_path,
            summary=full_summary,
            llm_review_summary=llm_summary,
            # Shows whether phi4-mini really reviewed the files (UI and logs read these)
            model_used=self.model_name if review_mode == "llm" else None,
            review_mode=review_mode,
            fallback_reason=fallback_reason,
        )

    @staticmethod
    def _read_package_dir(root: Union[str, Path]) -> Dict[str, str]:
        """Paket klasöründeki metin kaynakları: {göreli posix yol: içerik} (önbellek/ikili dosyalar atlanır)."""
        base = Path(root)
        files: Dict[str, str] = {}
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(base)
            if (not path.is_file() or path.suffix.lower() not in _PACKAGE_SUFFIXES
                    or any(part in _PACKAGE_SKIP_DIRS for part in rel.parts)
                    or path.stat().st_size > _PACKAGE_MAX_BYTES):
                continue
            files[rel.as_posix()] = path.read_text(encoding="utf-8", errors="replace")
        return files

    def verify_final_package(
        self,
        package: Union[str, Path, Dict[str, str]],
        shared_contract: Any = None,
        previous_report: Any = None,
        run_id: Optional[str] = None,
    ) -> IntegrationReportContract_v1:
        """
        5 Ara: onarım (smoke-test repair) SONRASI teslim edilecek paketi sözleşmeye karşı yeniden doğrular.

        Integration görevi DAG içinde çalışır; orkestratörün duman testi onarımı backend dosyasını DAHA SONRA
        yeniden yazar, bu yüzden ilk inceleme son paketi görmemiş olur. Bu fonksiyon son paketi (klasör ya da
        {yol: içerik}) modelsiz, tüm kural tabanlı denetimlerle yeniden inceler ve önceki rapora göre neyin
        değiştiğini özetler. Paket yazmaz, modeli çağırmaz. Üst görev kayıtları (upstream_artifacts) bilinçli
        olarak verilmez: onarım dosyayı değiştirmiş olabilir, eski "yedek şablon" kaydı artık geçerli değildir
        (dosyadaki şablon işaretleri yine denetlenir).
        """
        files = dict(package) if isinstance(package, dict) else self._read_package_dir(package)
        report = self.inspect_artifacts(files, run_id=run_id, use_llm=False, shared_contract=shared_contract)

        def keys(rep: Any) -> set:
            items = rep.get("findings") if isinstance(rep, dict) else getattr(rep, "findings", None)
            out = set()
            for f in items or []:
                get = f.get if isinstance(f, dict) else (lambda k, f=f: getattr(f, k, None))
                out.add((get("file_path"), get("severity"), get("issue")))
            return out

        note = f"Son paket doğrulaması (onarım sonrası, modelsiz): {report.status}."
        if previous_report is not None:
            before, after = keys(previous_report), keys(report)
            prev_status = (previous_report.get("status") if isinstance(previous_report, dict)
                           else getattr(previous_report, "status", None))
            note += (f" Önceki inceleme: {prev_status}; yeni bulgu: {len(after - before)}, "
                     f"giderilen bulgu: {len(before - after)}.")
        return report.model_copy(update={"summary": f"{note} {report.summary}"})

    def _extract_artifacts_from_task(self, task: Dict[str, Any]) -> Dict[str, str]:
        """
        Orchestrator veya HTTP Worker zarfından gelen görev içindeki
        output_artifacts, artifacts veya context_artifacts dosyalarını toplar.
        """
        raw = (
            task.get("output_artifacts")
            or task.get("artifacts")
            or task.get("context_artifacts")
            or (task.get("payload") or {}).get("output_artifacts")
            or (task.get("payload") or {}).get("context_artifacts")
            or {}
        )
        extracted: Dict[str, str] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, str) and ("." in k or "/" in k):
                    extracted[k] = v
                elif isinstance(v, dict):
                    for sub_k, sub_v in v.items():
                        if isinstance(sub_v, str) and ("." in sub_k or "/" in sub_k):
                            extracted[sub_k] = sub_v
        return extracted

    @staticmethod
    def _extract_contract_from_task(task: Dict[str, Any]) -> Any:
        """Orchestrator zarfındaki context_artifacts.shared_contract (HTTP worker'da payload içinde de olabilir)."""
        payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
        for holder in (task.get("context_artifacts"), payload.get("context_artifacts"), task, payload):
            if isinstance(holder, dict) and holder.get("shared_contract"):
                return holder["shared_contract"]
        return None

    @staticmethod
    def _extract_upstream_from_task(task: Dict[str, Any]) -> Any:
        """Orchestrator zarfındaki context_artifacts.upstream_artifacts ({task_id: özet çıktı})."""
        payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
        for holder in (task.get("context_artifacts"), payload.get("context_artifacts")):
            if isinstance(holder, dict) and isinstance(holder.get("upstream_artifacts"), dict):
                return holder["upstream_artifacts"]
        return None

    def execute_task(self, task: Dict[str, Any]) -> Any:
        t0 = time.time()
        task_id = task.get("task_id", "integration_task")
        run_id = task.get("run_id")
        artifacts = self._extract_artifacts_from_task(task)
        sources = task.get("artifact_sources")
        pkg_dir = task.get("package_dir")
        conflicts_log = task.get("conflicts_log")
        task_desc = str(task.get("description") or task.get("title") or "")
        shared_contract = self._extract_contract_from_task(task)
        upstream_artifacts = self._extract_upstream_from_task(task)

        if AgentStatus is not None:
            self.status = AgentStatus.BUSY
        if hasattr(self, "current_tasks") and isinstance(self.current_tasks, list):
            if task_id not in self.current_tasks:
                self.current_tasks.append(task_id)

        use_llm_flag = task.get("use_llm")
        if use_llm_flag is None:
            use_llm_flag = self.use_llm

        logs: List[str] = [
            f"[{self.name}] Starting integration & code review for task '{task_id}' with model '{self.model_name}'"
        ]

        try:
            if artifacts:
                report = self.inspect_artifacts(
                    artifacts=artifacts,
                    run_id=run_id,
                    artifact_sources=sources,
                    create_package_dir=pkg_dir,
                    conflicts_log=conflicts_log,
                    use_llm=bool(use_llm_flag),
                    task_description=task_desc,
                    shared_contract=shared_contract,
                    upstream_artifacts=upstream_artifacts,
                )
                result_dict = report.model_dump()
                # S3-05: incelenen dosyaların boyut ve SHA-256 kataloğu sonuca eklenir
                manifest = self.generate_artifact_manifest(run_id or "unknown", artifacts)
                result_dict["artifact_manifest"] = manifest.model_dump()
                worker_status = "SUCCESS" if report.status in ("APPROVED", "REVIEW_REQUIRED") else "FAILED"
                logs.append(report.summary)
            else:
                # Nothing to review: no model call (reviewing the task text alone would be meaningless)
                llm_note = ""
                summary_msg = "İncelenecek dosya bildirilmediği için inceleme gerekli olarak işaretlendi."

                report = IntegrationReportContract_v1(
                    run_id=run_id,
                    status="REVIEW_REQUIRED",
                    inspected_files=[],
                    conflicts_detected=[],
                    conflicts_resolved=0,
                    findings=[
                        IntegrationFinding(
                            file_path="NONE",
                            severity="WARNING",
                            issue="Görev yükünde incelenecek output_artifacts bildirilmedi.",
                            actionable_suggestion="İnceleme için output_artifacts veya context_artifacts sözlüğünü iletin.",
                        )
                    ],
                    package_path=None,
                    summary=summary_msg,
                    llm_review_summary=llm_note,
                )
                result_dict = report.model_dump()
                worker_status = "SUCCESS"
                logs.append(report.summary)
        finally:
            if hasattr(self, "current_tasks") and isinstance(self.current_tasks, list):
                if task_id in self.current_tasks:
                    self.current_tasks.remove(task_id)

        if AgentStatus is not None:
            self.status = AgentStatus.IDLE if worker_status == "SUCCESS" else AgentStatus.ERROR

        elapsed = round(time.time() - t0, 4)

        if TaskResult is not None:
            try:
                return TaskResult(
                    task_id=task_id,
                    agent_id=self.agent_id,
                    status=worker_status,
                    output_artifacts=result_dict,
                    logs=logs,
                    error_message=None if worker_status == "SUCCESS" else report.summary,
                    execution_time_seconds=elapsed,
                )
            except Exception:
                pass

        return result_dict
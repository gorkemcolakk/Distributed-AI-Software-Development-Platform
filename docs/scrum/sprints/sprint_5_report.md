# Sprint 5 Review Report, Retrospective & Progress Report

- **Sprint Period:** November 26, 2026 – December 10, 2026 (Weeks 9 – 10 — Final Sprint)
- **Product Owner:** Prof. Dr. Ensar Gül (Course Instructor)
- **Scrum Master:** İrem Yılmaz (Backend Agent — `qwen2.5-coder:7b`)
- **Developers:** Eren Görkem Çolak, Kübra Hepcan, Mahmut Karaalioğlu, Berat İnan, İrem Yılmaz, Elif Yılmaz
- **Sprint Goal (Why):**
  > *"Orchestrate an end-to-end distributed software generation pipeline with live SQLite telemetry and CSV/JSON export, render empirical local Ollama model benchmarks and run metrics in the Streamlit dashboard, harmonize all system documentation with the verified codebase, and validate the complete platform through end-to-end tests, a final project report, and a live demonstration."*
- **Sprint Status:** **FINAL VERIFICATION & RELEASE CLOSURE (8 Cards: `S5-01` – `S5-08`)** — Core technical increments (`S5-01` – `S5-06`) implemented, merged via peer-reviewed PRs (`#55` – `#104`), and verified across 7 multi-host distributed test sessions; final submission deliverables (`S5-07`, `S5-08`) compiled for the December 10, 2026 release (`v1.0`).
- **Capacity & Velocity Metrics:**
  - **Committed Capacity:** **27 Story Points** (8 Cards: `S5-01` to `S5-08`, ~56 Planned Estimated Hours; 0 SP carry-over from Sprint 4)
  - **Core Technical & Integration PBIs (`S5-01` – `S5-06`):** **20 Story Points**
  - **Course Submission Deliverables (`S5-07` – `S5-08`):** **7 Story Points**
  - **Cumulative 5-Sprint Scope:** **126 Story Points** across 34 Product Backlog Items (Sprints 1–4: 99 SP completed + Sprint 5: 27 SP)

---

## 1. Sprint Review (At the Review)

### 1.1. Delivered Product Increment & Observable Evidence (What Was Demonstrated)

Across Sprint 5 (November 26 – December 10, 2026), the Scrum Team completed the end-to-end distributed platform, instrumented per-attempt telemetry and SQLite analytics exports, upgraded and benchmarked local Ollama worker configurations, and iteratively hardened the system through live 6-machine distributed test rounds over Tailscale VPN. Every item below links strictly to verified files in the repository:

| Card ID | Task Title & Scope | Primary Assignee | Repository Evidence | Verification Outcome & Status |
| :--- | :--- | :--- | :--- | :--- |
| **S5-01** | End-to-End Distributed Workflow, A2A 1.0 Messaging, Document/OCR Input, Application Hardening & Telemetry Logging | Eren Görkem Çolak (Master Agent — `qwen2.5:7b`) | `src/master/orchestrator.py`, `src/master/analyzer.py`, `src/master/scaffold.py`, `src/master/page_scaffold.py`, `src/master/contract_completion.py`, `src/master/app_model.py`, `src/master/tool_pages.py`, `src/master/smoke_test.py`, `src/master/browser_check.py`, `src/master/document_reader.py`, `master_agent_projesi/theme.py`, `src/a2a_protocol.py`, `src/agents/remote_agent.py`, `tests/test_a2a_protocol.py`, `tests/test_run_telemetry.py`, `tests/test_smoke_flow_and_repair.py`, `tests/test_document_attachments.py`, `tests/test_reliable_apps.py`, `tests/test_delivered_manifest.py`, `tests/test_final_review.py`, `tests/test_remote_wait_and_test_check.py`, `tests/test_ui_theme.py`, `tests/test_ui_run_lock.py` | **VERIFIED (3 SP):** Connected the full distributed pipeline with A2A 1.0 Agent Cards and `SendMessage` (`#60`), per-phase/per-attempt millisecond telemetry (`#71`), PDF/DOCX/TXT/image + Turkish Tesseract OCR requirement attachments (`#85`), Master FastAPI/SQLite skeleton and best-of smoke-test repair (`#64`, `#70`, `#72`, `#80`, `#103`), headless Edge/Chrome UI verification (`#86`), role-aware 300 s worker HTTP timeouts with `409 DUPLICATE_TASK` polling (`#95`), post-delivery SHA-256 manifest/review regeneration (`#87`, `#91`), the UI light/dark theme (`#99`), concatenated `fetch` path parsing and in-progress UI input locking (`#100`), and documentation of the Frontend model upgrade (`#90`). |
| **S5-02** | Documentation Harmonization, Worker Resilience & Cross-Category Backend Failover Hardening | İrem Yılmaz (Backend Agent — `qwen2.5-coder:7b`) | `README.md`, `docs/ARCHITECTURE.md`, `docs/DATA_MODEL.md`, `docs/SRS.md`, `docs/scrum/definition_of_done.md`, `docs/scrum/product_backlog.md`, `docs/scrum/scrum_calendar.md`, `src/api/worker_server.py`, `src/agents/backend_agent.py`, `src/security/error_classification.py`, `tests/test_worker_server_unit.py`, `tests/test_backend_agent_failover.py`, `tests/test_worker_token_source.py`, `tests/test_worker_status.py`, `tests/test_worker_config_warnings.py` | **VERIFIED (3 SP):** Harmonized architecture, data model, SRS, and Scrum records with the codebase (`#61`, `#62`); unified error classification and misconfigured worker warnings (`#56`); logged `num_ctx`/`num_predict`/`fallback_reason`, reset worker status to `IDLE` after errors, and enforced CLI-over-`.env` token precedence (`#68`); raised `BackendAgent` `num_ctx` to `8192`, aligned with Master skeleton, forbade hardcoded dates, added category-aware failover (`.sql`, `.html`, `TestingAgent` delegation), raised page-task `num_predict` to `4096`, and switched worker fallback handling from `tracker.complete` to `tracker.release` (`#74`, `#78`, `#93`, `#101`). |
| **S5-03** | Streamlit Run Telemetry Dashboard & FrontendAgent Contract/Model Upgrades | Kübra Hepcan (Frontend Agent — `qwen2.5-coder:7b`; `3b` until Dec 5) | `master_agent_projesi/app.py`, `master_agent_projesi/run_dashboard.py`, `src/agents/frontend_agent.py`, `config/agents_config.json`, `tests/test_frontend_agent.py`, `tests/test_run_dashboard.py`, `tests/test_ui_output_label.py` | **VERIFIED (3 SP):** Built the live SQLite run telemetry and model comparison dashboard (`run_dashboard.py`) separating live vs. fallback runs, and added project-named `.zip` export; raised `FrontendAgent` `num_predict` to `4096`, embedded deterministic `BASE_CSS`, enforced HTML tag balance, Turkish app titles, off-contract `fetch` validation, list/action endpoint coverage, upgraded the default Frontend model to `qwen2.5-coder:7b`, and made the page pass the Master's own page check (sign-up/log-in, Bearer token, row actions) before delivery (`#59`, `#69`, `#76`, `#83`, `#89`, `#104`). |
| **S5-04** | SQLite Telemetry Aggregations, CSV/JSON Export & DatabaseAgent Contract Validation | Mahmut Karaalioğlu (Database Agent — `llama3.2:3b`) | `src/master/db_manager.py`, `master_agent_projesi/run_export.py`, `src/agents/database_agent.py`, `docs/DATA_MODEL.md`, `tests/test_db_manager.py`, `tests/test_run_export.py`, `tests/test_database_agent.py` | **VERIFIED (3 SP):** Added SQLite agent/model latency, success-rate, and attempt aggregation queries plus repeatable CSV/JSON exports (`#65`), marked interrupted `RUNNING` runs as `ABORTED`, retried all SQL validation failures (not only `CHECK`) with targeted error feedback, guarded remote `DATABASE` results without `.sql` files (`#73`), and enforced `shared_contract` tables and foreign-key columns such as `user_id` (`#79`). |
| **S5-05** | Final Demo Scenario Rehearsal, Cross-File Contract Review Checks & Acceptance Verification | Elif Yılmaz (Integration Agent — `phi4-mini:3.8b`) | `src/agents/integration_agent.py`, `src/agents/integration_checks.py`, `docs/model_tests/sample_requirement.md`, `docs/model_tests/elif_phi4-mini_3.8b_20261127.json`, `tests/test_integration_contract.py`, `tests/test_integration_consistency.py`, `tests/test_integration_fallback.py`, `tests/test_integration_review_checks.py`, `tests/test_integration_test_target.py`, `tests/test_template_mode_review.py` | **VERIFIED (3 SP):** Reduced `phi4-mini:3.8b` review payload (`600` chars/file, `num_predict=400`, JSON mode, `keep_alive=30m`) eliminating 150 s CPU timeouts (`#57`, `#67`); added remote `BACKEND` FastAPI output checks, cross-file route/table `shared_contract` consistency checks, runtime `token`/`ALTER TABLE` column handling, fallback/stub detection, and checks ensuring generated tests import the delivered backend and pass `app` (not a URL) to `TestClient` (`#77`, `#82`, `#88`, `#97`). |
| **S5-06** | Empirical Local Ollama Benchmarking, Generated-Test Pass-Rate Metric & Test Validation | Berat İnan (Testing Agent — `deepseek-coder:6.7b`) | `scripts/testing_model_benchmark.py`, `scripts/master_model_benchmark.py`, `scripts/model_smoke_test.py`, `src/agents/testing_agent.py`, `src/master/generated_tests.py`, `docs/MODEL_RESEARCH.md`, `docs/model_tests/testing_benchmark_20261127.json`, `docs/model_tests/testing_benchmark_20261127.md`, `tests/test_s5_06_benchmark_script.py`, `tests/test_s5_06_category_output.py`, `tests/test_s5_06_auth_token.py`, `tests/test_s5_06_import_and_duplicates.py`, `tests/test_s5_06_generated_tests.py`, `tests/test_s5_06_status_expectations.py` | **VERIFIED (5 SP):** Authored `testing_model_benchmark.py` and documented empirical `deepseek-coder:6.7b` benchmark and E2E results in `docs/MODEL_RESEARCH.md` (`#66`); constrained generated tests to `shared_contract` endpoints and status expectations (`#55`, `#66`), added specialist category delegation (`#75`), `register → login → Bearer` auth helpers (`#81`), nonexistent backend import and duplicate `test_` name rejection (`#98`), missing stdlib import auto-injection and undefined-name AST rejection (`#102`), expanding the automated test suite to **990 tests** across **61 test modules**. |
| **S5-07** | Comprehensive Final Project Report (EN & TR CM6453 Deliverables) | Elif Yılmaz (Lead) & Mahmut Karaalioğlu | `docs/CM6453_Team3_Report.docx`, `docs/CM6453_Team3_Report_TR.docx` | **COMPILED & AUDITED (4 SP):** Authored English and Turkish final project reports (`#94`), audited every architecture claim, port mapping, SQLite 8-table schema, Epic SP total, test count, and submission date (`10.12.2026`) against the repository (`#94`, `#96`); only final demo video link, Trello board screenshots, and `v1.0` tag note remain for final PDF export. |
| **S5-08** | Final Project Presentation Deck & Live Demo Walkthrough | Kübra Hepcan (Lead) & Eren Görkem Çolak | `master_agent_projesi/app.py`, `docs/model_tests/sample_requirement.md`, `docs/ornek_belgeler/` | **IN PROGRESS (3 SP):** The demo scenarios were exercised in the live distributed test sessions (short text prompts and an attached `.docx` requirement on Dec 8, live worker `Ctrl+C` failover on Dec 2); the final rehearsal, the slide deck and the recorded demo walkthrough are still to be done before submission. |

---

### 1.2. Iterative Distributed Testing & Trello Adaptation Cycle (Inspect → Trello Checklist → PR Fix → Re-Test)

A defining engineering practice of Sprint 5 was the team's **test-driven inspect-and-adapt loop** across all 6 developer machines over Tailscale VPN (`Master` + 5 remote `worker_server.py` nodes on ports `8001`–`8005`). After every live distributed session, concrete defects were logged immediately as dated **`Test bulguları (<date>)`** checklist items on the responsible developer's Trello card (`S5-01` – `S5-06`), fixed via peer-reviewed Pull Requests gated by GitHub Actions CI, and re-tested in the next multi-host session after `git pull` and worker restarts:

| Distributed Test Session | Scenarios Executed | Key Live Outcomes | Findings Added to Trello & Merged PR Fixes |
| :--- | :--- | :--- | :--- |
| **Round 1: Nov 26–27, 2026** | `etkinlik-bilet-sistemi`, `kafe-siparis-sistemi` | A2A 1.0 Agent Card discovery (`/.well-known/agent-card.json`) and `SendMessage` worked across 5 remote workers; parallel `ThreadPoolExecutor` dispatch ran independent tasks concurrently. Generated apps were not yet runnable end-to-end. | `IntegrationAgent` (`phi4-mini:3.8b` on CPU) timed out at 150 s → prompt shrunk to 600 chars/file & `num_predict=400` (`#67`); remote fallback templates counted as `COMPLETED` & `FRONTEND` failover wrote `.py` → remote fallback/HTML/Bearer guards (`#63`); CLI token overridden by stale `.env` (`HTTP 401`) & worker stuck in `ERROR` → fixed (`#68`); truncated HTML at 2048 tokens & weak UI → `FrontendAgent` `num_predict=4096`, `BASE_CSS`, tag balance & telemetry dashboard (`#69`); Backend wired to `schema.sql` (`#64`), CSV/JSON export (`#65`), user-flow smoke test & repair (`#70`, `#71`). |
| **Round 2: Nov 30, 2026** | `spor-salonu-uyelik`, `veteriner-randevu`, `kitap-kulubu` (3 runs) | `phi4-mini:3.8b` completed real LLM review on the first attempt (**81.6 s**); millisecond telemetry recorded live (`98 s` planning, `333 s` execution, `1.41x` parallelism); `#63` fallback guard rejected an offline-Ollama template and triggered failover. | Cross-category failovers wrote wrong file types (`DATABASE` → `.py`, `BACKEND` → test file, so `spor-salonu-uyelik` failed) → remote `.sql` & `FastAPI(` guards (`#73`, `#77`), `BackendAgent` `num_ctx=8192` + category-aware `.sql`/`.html` failover (`#74`), `TestingAgent` specialist delegation (`#75`); repair import regression & duplicate login routes → Master `scaffold.py` skeleton & best-of repair rollback (`#72`); off-contract `fetch` calls → rejected with retry (`#76`). |
| **Round 3: Dec 2, 2026** | `kutuphane-odunc-sistemi`, `yemek-tarifi-paylasim`, `etkinlik-planlama` + live `Ctrl+C` fault injection | Stopping `TestingAgent` mid-task via `Ctrl+C` verified live failover to `BackendAgent`; `kutuphane-odunc-sistemi` passed initial `7/7` smoke checks, but its page was later found broken (wrong sign-up body, list loaded without the token, `/loans` never called; fixed in `#84`); `yemek-tarifi-paylasim` still required manual fixes. | Missing FK columns (`user_id`) in `recipes`/`events` & overwritten skeleton helpers → contract column enforcement (`#79`), `ALTER TABLE` auto-migration & skeleton plumbing restore (`#80`); hardcoded dates (`'2023-12-31'`) → SQLite dynamic dates (`#78`); generated tests failing `401` (`1/6`, `1/7`) → Bearer token helper (`#81`); false `token` column warning (`#82`); missing UI action endpoints (`/loans`) → enforced (`#83`, `#84`). |
| **Round 4: Dec 3–4, 2026** | `kutuphane_proje_tanimi_taranmis.pdf` (OCR), `kutuphane_proje_tanimi_uzun.docx` | Verified multi-format document attachment and Turkish Tesseract OCR (`#85`) across all connected workers. | Small models struggled on long specs and tool/game apps; manifest/review ran before Master repairs; `opentelemetry-api 1.46.0` broke FastAPI in CI → added `contract_completion.py`, `tool_pages.py`, `browser_check.py`, `<1.46` pin (`#86`), post-delivery manifest & final review (`#87`, `#91`), `shared_contract` review checks (`#88`), and upgraded `FrontendAgent` to `qwen2.5-coder:7b` (`#89`, `#90`). |
| **Round 5: Dec 5–6, 2026** | `etkinlik-planlama-2`, `kurs-kayit-sistemi` | **First hands-off end-to-end verified working web applications**, tested directly in the browser (`FrontendAgent` `qwen2.5-coder:7b` at `100% GPU`, 22–37 s per call). | Envelope 180 s timeout cut `Frontend`/`Testing` and retry hit `409 DUPLICATE_TASK` → 300 s role timeouts, `409` polling, and backend-import check on `TESTING` outputs (`#95`); `BackendAgent` `TESTING` delegation (`#93`); Integration test-target check (`#97`); `TestingAgent` bad-import & duplicate-test-name rejection (`#98`). |
| **Round 6: Dec 7, 2026** | `spor-salonu-yonetim` (5-entity prompt; Database host offline) | Run ended `PARTIALLY_COMPLETED` (3/5 tasks): the page task failed on every worker, so the Master delivered its own page and replaced the broken cancel endpoint in the backend (hybrid delivery). The delivered app worked end-to-end in the browser (auth, classes, reservations, cancel) with `3/3` generated tests passing; two bugs remained (a second review on the same class returns `500` on a UNIQUE constraint, and re-booking a cancelled class returns `400`). | Concatenated `fetch('/x/' + id + '/cancel')` misread as off-contract & UI inputs clickable mid-run → fixed (`#100`); worker cached fallback outputs via `tracker.complete` & `BackendAgent` cut `FRONTEND` pages at `num_predict=2048` → switched fallback to `tracker.release` and raised page `num_predict` to `4096` (`#101`). |
| **Round 7: Dec 8, 2026** | `kutuphane-odunc-5-ajan` (short prompt) & `toplanti-odasi-belgeli` (3,600-char `.docx`) | All 5/5 specialist workers completed their own tasks on their own local Ollama models on the first attempt with zero failover (as on Nov 30 and Dec 2), in `8.6 min` and `7.5 min` (with the `.docx` attachment). Both delivered apps worked end-to-end on a copy with two users. In both runs the Master's page check replaced the agent page (library: no 'Ödünç al' on the book cards; meeting room: no sign-up/log-in). Generated tests passed `3/3` (library) and `0/3` (meeting room: missing `import uuid`, also flagged by the Integration review). | Missing `import uuid` in generated tests (`0/3` `NameError` in meeting-room run) → stdlib auto-import & undefined-name AST check (`#102`); cancel hint overwriting booking date, double-borrow smoke test gap & business rules past 1,500 doc chars → fixed (`#103`); agent pages without sign-up/log-in or row actions → `FrontendAgent` now runs the Master's page check before delivery and asks the model again (`#104`). |

---

### 1.3. Verification & Terminal Evidence

#### Full Automated Offline Test Suite (`main` Branch — 61 Test Modules)

```bash
python -m unittest discover -s tests
```
- **Sprint 5 Verification Result (Dec 9, 2026):**
  ```text
  Ran 990 tests in 223.303s
  OK (skipped=11)
  ```
- **Test Suite Growth Across Sprints:** Sprint 3 closure: **196 tests** → Sprint 4 closure: **418 tests** (495 at Sprint 5 kickoff) → Sprint 5 verification: **990 tests** (**979 passing offline**, **11 skipped** live-daemon black-box checks in `tests/test_worker_http.py` when no local worker server is listening on port `8000`).
- **Verified:** All 979 executed unit and integration tests run deterministically offline without live Ollama servers, external network access, or cloud API keys, and block PR merges in `.github/workflows/tests.yml`.

#### End-to-End Orchestration, A2A 1.0, Telemetry & Post-Delivery Guards (`S5-01`)

```bash
python -m unittest tests/test_a2a_protocol.py tests/test_run_telemetry.py tests/test_smoke_flow_and_repair.py tests/test_document_attachments.py tests/test_reliable_apps.py tests/test_delivered_manifest.py tests/test_final_review.py tests/test_remote_wait_and_test_check.py
```
- **Verified:** A2A 1.0 Agent Card validation and `SendMessage`/`GetTask` round-trips; planning vs. execution vs. verification millisecond telemetry and parallelism factor; user-flow smoke test (`register → login → token → create → list → duplicate-borrow guard → GET /`) with best-of repair rollback; PDF/DOCX/OCR extraction and business-rule forwarding; 300 s slow-role HTTP timeouts and `409 DUPLICATE_TASK` polling; and final SHA-256 manifest rebuild on delivered files.

#### Worker Tracker Release, Cross-Category Failover & Page Token Budget (`S5-02`)

```bash
python -m unittest tests/test_worker_server_unit.py tests/test_backend_agent_failover.py tests/test_worker_token_source.py tests/test_worker_status.py tests/test_worker_config_warnings.py
```
- **Verified:** `worker_server.py` calls `tracker.release` (never `tracker.complete`) when an agent returns a fallback/template artifact (`safe_fallback`, `fallback`, `template`), allowing Master retries on the same `(run_id, task_id)` to re-invoke Ollama while still caching real model completions; `BackendAgent` uses `num_predict=4096` on `FRONTEND` page tasks and `2048` on `BACKEND` tasks; CLI `$env:WORKER_AUTH_TOKEN` takes precedence over `.env`; and workers return cleanly to `IDLE` after task errors.

#### Dashboard Telemetry, SQLite CSV/JSON Export & Contract Review (`S5-03`, `S5-04`, `S5-05`, `S5-06`)

```bash
python -m unittest tests/test_frontend_agent.py tests/test_run_dashboard.py tests/test_ui_theme.py tests/test_db_manager.py tests/test_run_export.py tests/test_integration_contract.py tests/test_integration_review_checks.py tests/test_integration_test_target.py tests/test_s5_06_benchmark_script.py tests/test_s5_06_auth_token.py tests/test_s5_06_import_and_duplicates.py
```
- **Verified:** SQLite telemetry aggregations and repeatable CSV/JSON exports (`db_manager.py`, `run_export.py`); Streamlit telemetry charts, theme toggle, and run-time input locking; `FrontendAgent` `4096` output budget, concatenated `fetch` path parsing, and off-contract rejection; `IntegrationAgent` contract/fallback/test-target checks; and `TestingAgent` benchmark execution, Bearer auth helpers, and undefined-name/bad-import AST validation.

---

### 1.4. Sprint Review Status & Product Backlog Closure

- **Sprint 5 Board & Deliverable Status (as of December 9, 2026):**
  - Core technical cards **`S5-01` – `S5-06`** (20 SP) are implemented on `main` with 990 automated tests passing and sit in **Code Review & Testing** on Trello pending the final pre-submission verification run and demo recording.
  - Final course deliverables **`S5-07`** (EN/TR Final Project Reports in `docs/CM6453_Team3_Report.docx` and `docs/CM6453_Team3_Report_TR.docx`, 4 SP) and **`S5-08`** (Final Presentation Deck & Live Demo Walkthrough, 3 SP) are prepared for final video link insertion, Trello board screenshots, `v1.0` Git tagging, and December 10, 2026 submission.
- **Known Limitations Documented Transparently (`S5-05` Checklist 3):**
  1. **Local Consumer Hardware Variance:** Across the 6 student laptops (ranging from CPU-only hosts to 4–8 GB VRAM GPUs), single-call Ollama inference spans ~15 s to ~130 s; `WORKER_HTTP_TIMEOUT_<ROLE>=300` accommodates slower roles without false timeouts.
  2. **Small Local Model (`3b`–`7b`) Edge Cases & Master Safety Nets:** On long multi-entity specifications, small local models can still omit a secondary UI action button or business-rule check. When `smoke_test.py` or `browser_check.py` detects a broken endpoint or page, the Master's deterministic safety nets (`scaffold.py`, `page_scaffold.py`) repair the delivered app while preserving the raw agent output under `ajan_ciktilari/` / `agent_index.html` and recording provenance in telemetry.
  3. **Live Generated-Test Pass Rate vs. Reference Benchmark:** While `deepseek-coder:6.7b` achieved `100% (16/16)` generated-test pass rate against fixed reference backends (`docs/MODEL_RESEARCH.md` Section 8), live multi-agent runs exhibit lower and more variable generated-test pass rates due to cross-agent payload assumptions (mitigated progressively via `#81`, `#95`, `#97`, `#98`, `#102`). In addition, `llama3.2:3b` was evaluated through live distributed runs rather than standalone benchmark runs.

---

## 2. Sprint Retrospective (At the Retrospective)

### 2.1. Team Observations: What Went Well?
1. **Tight Multi-Host Test → Trello Checklist → PR → Re-Test Feedback Loop:** Running 7 live distributed sessions across 6 machines over Tailscale VPN and turning every failure mode immediately into dated Trello checklist items (`Test bulguları`) transformed the system from non-working generated zips on Nov 26–27 to working web applications (first verified end-to-end on Dec 5–6) and two Dec 8 runs where every task ran on its own worker and model on the first attempt (one with a 3,600-character `.docx` specification); in both Dec 8 runs the Master's page check still replaced the agent page.
2. **Honest Failure Detection ("Never Silently COMPLETED"):** Guarding against empty file lists (`#52`), fallback templates cached or accepted as real model outputs (`#63`, `#101`), wrong-file-type failovers (`#63`, `#73`, `#77`, `#86`), and unverified deliverables (`smoke_test.py`, `browser_check.py`) ensured every reported success corresponded to a genuinely runnable application.
3. **Targeted Model & Prompt Right-Sizing Over Wholesale Model Swaps:** Shrinking `phi4-mini:3.8b` prompts (`#67`) eliminated 150 s CPU timeouts without abandoning the model (`81.6 s` first-try review on Nov 30), while upgrading `FrontendAgent` from `qwen2.5-coder:3b` to `qwen2.5-coder:7b` (`#89`) on an 8 GB RTX 5050 delivered complete contract-compliant pages in 22–37 s at 100% GPU.
4. **Rigorous Cross-Checking of Documentation & Reports Against the Repo:** Peer auditing of `sprint_4_report.md` (`#61`) and both EN/TR Final Project Reports (`#94`, `#96`) caught port, table-count, env-var, and test-count discrepancies before submission, keeping all written claims verifiable in Git.

### 2.2. Team Observations: Challenges & Identified Technical Debt
1. **Timeout, Idempotency Cache & Retry Interactions in Distributed Execution:** In multi-minute distributed runs, three subtle distributed-systems bugs surfaced together: the 180 s envelope timeout overrode 300 s role waits (`#95`), retries hit `HTTP 409 DUPLICATE_TASK` while the first request was still running (`#95`), and `worker_server.py` cached fallback templates via `tracker.complete` so retries returned the cached fallback instead of re-running Ollama (`#101`).
2. **Operational Environment Drift Across 6 Laptops:** Real distributed sessions encountered OS sleep modes, laptops running on battery (dropping Ollama from GPU to CPU), Tailscale disconnects, stale `.env` tokens overriding CLI tokens (`#68`), and Ollama startup ordering issues—requiring pre-flight worker health/role/token warnings in the UI (`#56`, `#86`) and explicit pre-test restart discipline.
3. **Upstream Dependency Breaking CI Mid-Sprint:** The upstream release of `opentelemetry-api 1.46.0` broke FastAPI request handling and caused 59 CI test failures on Dec 4 until pinned to `<1.46` in `requirements.txt` (`#86`).

### 2.3. Final Pre-Submission Action Items (Closing Sprint 5 & Release `v1.0`)

| Action Item | Target Area | Assignee / Owner | Completion Criteria |
| :--- | :--- | :--- | :--- |
| Verify the `FrontendAgent` page check (`#104`) and business-rule forwarding (`#103`) in the final 6-host rehearsal | Distributed Verification (`S5-01`, `S5-03`, `S5-05`) | Eren Görkem Çolak, Kübra Hepcan & All Developers | Clean multi-host run recorded on video for final demo & report link |
| Insert demo video link, Trello board screenshots, and TOC refresh into EN/TR reports (`.docx` & `.pdf`) | Final Project Report (`S5-07`) | Elif Yılmaz & Mahmut Karaalioğlu | `CM6453_Team3_Report` (EN & TR) exported and verified for Dec 10 submission |
| Finalize presentation deck speaking slots and tag final verified commit on `main` as `v1.0` | Release & Presentation (`S5-02`, `S5-08`) | Kübra Hepcan, Eren Görkem Çolak & İrem Yılmaz | All `S5-01`–`S5-08` cards moved to `Done` on Trello and `v1.0` tag pushed |

---

## 3. Course Progress Report (Mandated by CM6453 Syllabus)

### 3.1. Project Milestone & Schedule Status
- **Iteration Timeline:** Sprint 5 of 5 (Weeks 9–10 of 10-Week Semester Schedule: Nov 26 – Dec 10, 2026).
- **Milestone Objective:** Complete System, Empirical Model Benchmarking, Live Telemetry Dashboard & Final Course Deliverables (`S5-01` – `S5-08`).
- **Schedule Status:** **ON SCHEDULE FOR DECEMBER 10, 2026 SUBMISSION (`v1.0`)**

### 3.2. Cumulative 5-Sprint Velocity & Test Suite Progression

| Sprint | Period (2026) | Cards Completed | Story Points | Cumulative SP | Automated Test Suite Baseline |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Sprint 1** | Oct 01 – Oct 15 | `S1-01` – `S1-07` (7/7) | 24 SP | 24 SP | Initial prototype unit tests (`tests/test_master_engine.py`) |
| **Sprint 2** | Oct 15 – Oct 29 | `S2-01` – `S2-06` (6/6) | 22 SP | 46 SP | Expanded weighted selection, scheduler & JSON validation tests |
| **Sprint 3** | Oct 29 – Nov 12 | `S3-01` – `S3-06` (6/6) | 24 SP | 70 SP | **196 tests** (contracts, worker HTTP auth, DAG & workspace confinement) |
| **Sprint 4** | Nov 12 – Nov 26 | `S4-01` – `S4-07` (7/7) | 29 SP | 99 SP | **418 tests** at Sprint 4 closure (**495 tests** at Sprint 5 kickoff) |
| **Sprint 5** | Nov 26 – Dec 10 | `S5-01` – `S5-08` (8 cards) | 27 SP | **126 SP** | **990 tests** across **61 test modules** (`979 passed, 11 skipped` offline) |

### 3.3. Team Member Contribution Matrix (Sprint 5)

*Note: Hours below reflect the Sprint 5 Planning estimates (`56h` planned across `S5-01` – `S5-08`); individual stopwatch hours were not separately tracked during the 7 evening distributed test-and-fix sessions.*

| Team Member | Student ID | Agent & Local Ollama Model | Sprint Role & Primary Sprint 5 Deliverables | Planned Est. Hours | Status (Dec 9) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Eren Görkem Çolak** | 2204012296 | Master Agent (`qwen2.5:7b`) | Tech Lead: E2E orchestration, A2A 1.0, ms telemetry, PDF/DOCX/OCR attachments, backend/page scaffolds, smoke & headless browser checks, 300 s waits & `409` polling, UI theme & input lock (`S5-01`, `S5-08` Co-Owner) | 9.5h *(est.)* | Code Merged & Verified (`S5-08` Final Prep) |
| **İrem Yılmaz** | 2204012301 | Backend Agent (`qwen2.5-coder:7b`) | Scrum Master: System & Scrum doc harmonization, worker `.env`/IDLE/fallback `tracker.release` fixes, `BackendAgent` `num_ctx=8192`, page `num_predict=4096` & cross-category failover (`S5-02`) | 6.0h *(est.)* | Code & Docs Merged |
| **Kübra Hepcan** | 2204012302 | Frontend Agent (`qwen2.5-coder:7b`) | Developer: Streamlit live telemetry & benchmark dashboard, `FrontendAgent` `4096` tokens, `BASE_CSS`, contract/action checks, pre-delivery page check & `7b` upgrade (`S5-03`, `S5-08` Lead) | 9.5h *(est.)* | Code Merged (`S5-03`/`S5-08` Final Prep) |
| **Mahmut Karaalioğlu** | 2204012300 | Database Agent (`llama3.2:3b`) | Developer: SQLite telemetry queries, repeatable CSV/JSON exports, `ABORTED` run cleanup, full SQL error retry loop, `.sql` guard & contract FK column enforcement (`S5-04`, `S5-07` Co-Owner) | 10.5h *(est.)* | Code & Report Merged |
| **Berat İnan** | 2204012303 | Testing Agent (`deepseek-coder:6.7b`) | Developer: `testing_model_benchmark.py` & `MODEL_RESEARCH.md` empirical study, generated-test pass-rate metric, Bearer auth helpers, specialist failover & AST import/name validation (`S5-06`) | 10.0h *(est.)* | Code & Benchmark Merged |
| **Elif Yılmaz** | 2204012297 | Integration Agent (`phi4-mini:3.8b`) | Developer: `phi4-mini:3.8b` CPU prompt optimization, cross-file `shared_contract` / fallback / test-target static checks, demo scenario & EN/TR Final Project Report audit (`S5-05`, `S5-07` Lead) | 10.5h *(est.)* | Code & Report Merged |

### 3.4. Risk Assessment & Final Release Mitigations
- **Risk 1 (Long or Complex Live Prompt Exceeding Small-Model Output/Context Budgets during Final Demo):** A spontaneous long requirement or attached document during live evaluation could push a 3B–7B worker model past token limits or omit secondary business rules.
  - *Mitigation:* `BackendAgent` (`num_ctx=8192`, page `num_predict=4096`) and `FrontendAgent` (`qwen2.5-coder:7b`, `num_ctx=8192`, `num_predict=4096`) run with expanded budgets; `analyzer.py` extracts explicit business rules from full documents (`#103`); and Master's `smoke_test.py` + `browser_check.py` + `scaffold.py`/`page_scaffold.py` guarantee a working delivered application while transparently logging fallback/repair provenance.
- **Risk 2 (Live Demo Host Connectivity, Battery Throttling, or Cold-Start Delay):** During the classroom demonstration, a laptop running on battery (CPU fallback) or sleeping over Tailscale VPN could hit timeouts.
  - *Mitigation:* All workers are pre-flight checked via the Streamlit sidebar health/role/token monitor (`#56`, `#86`), AC power and `ollama ps` (`100% GPU`) are verified prior to execution, slow roles wait up to 300 s with `409 DUPLICATE_TASK` polling (`#95`), and verified backup artifacts/video recordings are archived for offline inspection (`S5-08`).

---

**Report Prepared By:** İrem Yılmaz (Scrum Master)

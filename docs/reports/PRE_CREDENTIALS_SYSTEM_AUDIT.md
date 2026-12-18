# Pre-Credentials Complete System Audit & Validation Report

**Project:** Codebase Caretaker (`Night-shift-hacka`)  
**Audit Date:** 2026-12-18  
**Branch:** `main` (uncommitted working tree: 31 modified tracked files, 114 untracked entries preserved untouched)  
**Scope:** End-to-end pre-credentials verification using local implementations, isolated temporary PostgreSQL 16 databases, live Docker sandboxes, Node 22 Omega runtime, Vite/TypeScript frontend build, deterministic fixtures, and mocks.  
**Repository Protection:** Zero existing files modified, reset, stashed, or overwritten; `.env` and `secrets/` untouched and never printed; zero destructive migrations run on existing development DB.

---

## A. Executive Summary

### Overall Project Health
Codebase Caretaker has a **solid, working M1–M5 Python backend & offline Java analysis core**, plus substantial **M6–M10 code** (`packages/remediation`, `packages/verification`, `packages/github_integration/pr_publisher.py`, `packages/analysis_engine/analyzers/sonarqube.py`, `apps/omega_runtime`, `apps/web`, `apps/worker/night_shift_runner.py`). However, **the system is NOT ready for live deployment or live hackathon judging without fixing critical integration, security, and environment defects** uncovered during this audit.

### What Works (Verified Locally)
- **FastAPI Control Plane & PostgreSQL 16 (`M1`–`M3`, `M5`, `M8` APIs):** App startup/shutdown lifespan, `/api/v1/health`, `/api/v1/openapi.json`, CORS, correlation `X-Request-Id`, secret redaction (for core keys), canonical `ErrorEnvelope`, Alembic migrations `0001_initial_schema` → `0002_m6_omega_and_idempotency` (upgrade + downgrade + model parity across all 20 tables), scrypt password hashing, HS256 JWT + HTTP-only cookies, workspace RBAC (`ADMIN`/`MEMBER`/`VIEWER`), `AT-01` isolation, and optimistic locking.
- **Repository Recon & Offline Java Analysis (`M3`–`M5`):** Safe read-only tree/file inspection, Maven/Gradle/Spring Boot `RepoProfile` detection, live `--network=none` Docker analysis (`caretaker-sandbox-java:latest`) executing SpotBugs 4.8.6.4, PMD 3.25.0, Checkstyle 3.5.0, JaCoCo 0.8.12, and `JavaStructuralChecks` against `saas-subscription-billing-backend`, SHA-256 deduplication, deterministic 0–100 `priority_score`, and `FindingOccurrence` idempotency.
- **Docker Sandbox & Egress Proxy (`M4`):** Non-root `10001:10001`, `cap_drop=ALL`, read-only rootfs, no `/var/run/docker.sock`, `--network=none` blocking `169.254.169.254` & internet, and `proxy.py` blocking plain HTTP (`405`) and non-allowlisted / loopback / metadata `CONNECT` (`403`).
- **Mock-Mode Remediation, Verification, PR Publisher & Frontend Build (`M7`–`M9`):** `PolicyEvaluator`, `RemediationPlanContract`, `VerificationRunner`, `PRPublisher` + `sync_pull_request_webhook`, and `apps/web` TypeScript/Vite build (`tsc --noEmit && vite build`) all work in mocked/local mode.
- **Static Checks:** `ruff check apps packages tests` (exit `0`) and `mypy apps packages` on 82 files (exit `0`).

### What Partially Works
- **Full Pytest Suite:** `85 passed, 1 failed` (`exit 1`). `test_settings_reject_placeholder_secrets_in_production` fails whenever `.env` exists on disk because it instantiates `Settings(app_env="prod")` without `_env_file=None`.
- **Omega Runtime (`apps/omega_runtime`):** `npm test` (4/4) passes, and `omega serve --run-store-url` initializes 44 `omega_studio.*` tables in PostgreSQL when run under nvm Node `v22.22.3` with a manually supplied 43-character base64url token—**but fails out of the box** (see broken items below).
- **Web Dashboard (`apps/web`):** Compiles cleanly and renders 7 routes, but lacks automated lint/tests, lacks automated GitHub App installation/repo-picker flow in Onboarding Steps 1–2, lacks 5s auto-polling on `RunsPage`, and omits coverage/trend/open-PR widgets specified in `UX_AND_FRONTEND_SPEC.md`.
- **ARQ Worker & Night Shift (`apps/worker`):** Task handlers work when invoked directly or via mocked pools, but `caretaker-redis` is stopped (port `6379` is held by an unrelated container `inventory_redis_dev`), and `night_shift_runner.py` creates `QUEUED` `ScanRun`s without executing/enqueuing them when `OMEGA_ENABLED=false`.

### What Is Broken (Critical / High Defects Found)
1. **Omega Workflows Fail at Step 2 Under Real `omega serve` (Critical):** `apps/omega_runtime/workflows/scan_workflow.mjs` and `remediation_workflow.mjs` use `inputFrom: "nodes.<prev>"` assuming flat tool output, whereas Omega's `toolStep` wraps outputs; live `omega serve` execution failed at `sonar_ingest_and_triage` with `scan_id is required for sonar_ingest_and_triage`.
2. **Omega Token Format Rejects Default Startup (`serve.mjs` / `docker-compose.yml` / `.env.example`) (Critical):** `@future-agi/omega` `serve` requires a 43-char base64url token (`32 random bytes`), rejecting `serve.mjs`'s `randomBytes(24).toString("hex")` (`48` chars), `caretaker-omega-dev-token`, and `replace-with-omega-serve-token`.
3. **Tirion CLI Binary Missing from Host & `caretaker-sandbox-tirion:latest` (Critical):** `sandbox-tirion.Dockerfile` has no `tirion` binary copy (`which tirion` is empty), and `TirionDockerAdapter` has 3 additional defects (`read_token` unused in `git fetch`, settings path `.tirion/settings.toml` vs `$TIRION_HOME/config/user-settings.toml`, and `tirion_sandbox_network` defaulting to `"bridge"`).
4. **Unauthenticated Tirion LLM Proxy Token (`apps/api/routes/internal.py`) (Critical Security):** `Bearer proxy_<ws_id>_<rem_id>` has no cryptographic signature/HMAC/random secret—any caller knowing/guessing two UUIDs can invoke the proxy without authentication, and the proxy omits `UsageRecord` persistence and rolling workspace budget checks (`ADR-016`).
5. **Omega HITL Interrupts & Step-Level Recovery Missing in `remediation_workflow.mjs` (High):** `remediation_workflow.mjs` skips subsequent steps instead of calling Omega `workflowInterrupt()`, and runs the `<= 2` retry loop inside a single `toolStep`.
6. **Default WSL `node` Is `v20.20.2` (High):** Below Omega's `>= 22.18.0` engine requirement unless nvm `v22.22.3` is explicitly prepended to `PATH`.

### What Is Blocked by External Credentials / Services
- Live GitHub App JWT/installation tokens, repo cloning (`private` repos), and PR creation (`GITHUB_APP_ID`, `.pem` missing in `secrets/`).
- Live Gemini API calls (`GEMINI_API_KEY` empty/placeholder in `.env`).
- Live SonarQube Cloud `main`/PR Quality Gate & issue search (`SONAR_TOKEN`, `SONAR_ORGANIZATION`, public GitHub remote).
- Live Tirion runtime execution (requires `tirion` binary + model proxy/provider credentials).
- Live 6-hour unattended soak (`AT-18`) and live Redis/ARQ daemon testing against dedicated `caretaker-redis`.

---

## B. Environment Status

| Component | Documented Requirement | Observed in Environment | Status |
| --- | --- | --- | --- |
| **OS / Disk / RAM** | Linux/WSL, Docker | Ubuntu WSL2, `858 GiB` free on `/`, `7.4 GiB` RAM (`6.7 GiB` avail) | OK |
| **Python & `.venv`** | Python `>= 3.12` (`pyproject.toml`) | Python `3.12.3` in `.venv`; `pip check` reports `No broken requirements found` | OK |
| **Python Packages** | `fastapi`, `sqlalchemy`, `psycopg`, `alembic`, `arq`, `omega-client>=1.5.0,<2.0.0`, `google-genai`, `docker`, `pyjwt` | All installed (`fastapi 0.168.1`, `SQLAlchemy 2.1.10`, `omega-client 1.6.0`, `pytest 9.2.0`, `ruff 0.17.7`, `mypy 2.5.0`) | OK (note `omega-client 1.6.0` vs `1.5.0` in docs) |
| **Node.js & npm** | Node `>= 22.18.0` (`.nvmrc`: `22.22.3`) | Default `/usr/bin/node` is **`v20.20.2`** (`npm 10.8.2`); nvm has `v22.22.3` and `v24.21.0` | **WARN** (default PATH too old for Omega) |
| **Docker & Compose** | Docker + Docker Compose | Docker `28.3.2`, Docker Compose `v2.38.2` | OK |
| **Docker Images** | `caretaker-sandbox-java:latest`, `caretaker-sandbox-tirion:latest` | `caretaker-sandbox-java:latest` (`594MB`) present & tested; `caretaker-sandbox-tirion:latest` (`184MB`) **lacks `tirion` binary** | **PARTIAL** |
| **PostgreSQL 16** | `postgres:16-alpine` on `:5432` | `caretaker-postgres` Up (healthy) on `5432`; `alembic_version` at `0002_m6_omega_and_idempotency`; `omega_studio` schema not yet created in dev DB | OK |
| **Redis 7** | `redis:7-alpine` (`caretaker-redis`) on `:6379` | `caretaker-redis` is **`Created` (stopped)**; port `6379` is occupied by unrelated `inventory_redis_dev` | **BLOCKED / CONFLICT** |
| **Omega Runtime** | `@future-agi/omega@1.5.0` | Installed in `apps/omega_runtime/node_modules`; `omega-runtime` container not running | **PARTIAL** |
| **Tirion CLI** | `tirion` binary (`>= 0.5.0`) | **Not installed** on WSL host and **not installed** inside `caretaker-sandbox-tirion:latest` | **MISSING** |
| **SonarQube Scanner** | `sonar-scanner` (CI or container) | Not installed locally; `.github/workflows/ci.yml` defines CI job gated on `secrets.SONAR_TOKEN` | **MISSING (local)** |
| **Web Frontend Deps** | `apps/web/node_modules` | Installed (`react 18.3.1`, `vite 5.4.21`, `typescript 5.6.3`) | OK |

---

## C. Milestone-by-Milestone Results

### Implemented Core Milestones (M1–M5)
| Milestone | Scope | Result | Summary Evidence & Gaps |
| --- | --- | --- | --- |
| **M1 — Foundation** | FastAPI app factory, `Settings`, structured logging + redaction, correlation IDs, `ErrorEnvelope`, SQLAlchemy + Alembic `0001`, ARQ skeleton | **PARTIAL** | Lifespan, health, OpenAPI, logging, and Alembic `0001` pass on real PostgreSQL 16. Gaps: `agent_runs.worker_lease_expires_at` has no Python lease-reclamation loop; `config.py` doesn't validate `caretaker_internal_token`/`omega_bearer_token` in prod; `main.py` omits internal/omega/sonar tokens from `extra_secrets`; `test_settings_reject_placeholder_secrets_in_production` fails with `.env` present. |
| **M2 — Auth & RBAC** | Scrypt hashing, HS256 JWT, HTTP-only cookie, RBAC (`ADMIN`/`MEMBER`/`VIEWER`), `AT-01`, kill switch, audit trail | **PASS** | Verified in `test_at01_workspace_isolation.py`, `test_schemas_and_auth.py`, and live PostgreSQL E2E (cookies, Bearer, `citext` email lookup, `403` role denials, `403` cross-workspace denial, kill switch). Note: no `POST /auth/users` registration route (intentional/assumed pre-seeded). |
| **M3 — GitHub & Security** | App RS256 JWT, single-repo scoped token, signed single-use state + replay, HMAC webhook + dedupe + suspend/revoke, SSRF host check | **PASS (Mock)** / **BLOCKED (Live)** | All mock unit/security/integration tests pass (`test_github_integration.py`, `test_at02_at03_webhooks.py`, `test_phase1_security_fixes.py`). Live GitHub API blocked without `.pem` and `GITHUB_APP_ID`. |
| **M4 — Recon & Sandbox** | Read-only tree/file reader, Java/Spring/Maven/Gradle `RepoProfile`, `DockerSandboxAdapter`, `egress-proxy`, offline Maven cache | **PASS** | Verified against synthetic repos (`test_java_recon.py`), `saas-subscription-billing-backend` (`test_repository_recon_api.py`), live `--network=none` Docker isolation check, and live `egress-proxy/proxy.py` security test. |
| **M5 — Analysis & Prioritization** | SpotBugs/PMD/Checkstyle/JaCoCo + `JavaStructuralChecks`, XXE XML safety, SHA-256 dedupe, `LLMGateway` (Gemini/Mock), priority scorer, scan APIs | **PASS (Mock LLM)** / **BLOCKED (Live Gemini)** | Live offline Docker scan against `saas-subscription-billing-backend` passes all 5 tools; M5 API + worker pipeline verified on SQLite and real PostgreSQL 16. Note: `MockLLMGateway` returns `DIAGNOSIS` shape even for `task_type="PLAN"`. Live Gemini blocked without `GEMINI_API_KEY`. |

### Post-M5 Milestones (M6–M10) — Implemented Code vs. Reality
*(Note: `README.md` claims "Milestones M1–M10 Implemented & Locally Verified", while `COMPLETION_REPORT.md`, `IMPLEMENTATION_BACKLOG.md`, and `API_SPECIFICATION.md` still mark parts as `Planned`/`PROPOSED`. Actual code exists for M6–M10, audited below.)*

| Milestone | Scope | Result | Summary Evidence & Gaps |
| --- | --- | --- | --- |
| **M6 — Governance, Omega Runtime & Crash Recovery** | `LICENSE`, `ADR-009`–`016`, `0002` migration, `FindingOccurrence`/`UsageRecord` idempotency, `apps/omega_runtime`, `omega_client`, Sonar issue ingestion | **FAIL (Live Omega)** / **PARTIAL** | `LICENSE`, `ADR-009`–`016`, `0002` migration, and M6 Python idempotency tests pass. **However, live `omega serve` fails on default token format AND fails at superstep 2 due to `inputFrom` data shape mismatch in `scan_workflow.mjs`.** Live `SIGKILL` recovery (`AT-14`) was only tested against `InMemoryOmegaWorkflowClient`, not real `omega serve`. |
| **M7 — Supervised Tirion Remediation & Verification** | `caretaker-sandbox-tirion`, `TirionDockerAdapter`, `packages/remediation`, `packages/verification` | **PARTIAL (Mock)** / **FAIL (Live Tirion)** | `PolicyEvaluator`, `RemediationPlanContract`, `VerificationRunner`, and `MockTirionWorker` work cleanly in tests and PG E2E. **Live Tirion fails:** `tirion` binary is missing from `caretaker-sandbox-tirion:latest`, `TirionDockerAdapter` ignores `read_token`, uses wrong settings path, defaults to `"bridge"` network, and `internal_tirion_llm_proxy` uses unauthenticated `proxy_<ws_id>_<rem_id>` bearer tokens. |
| **M8 — GitHub PR Delivery & Missing APIs** | `PRPublisher`, `pull_request` webhook sync, `GET/PATCH /findings/{id}`, `POST /findings/{id}/remediations`, `GET /remediations/{id}`, `GET /agent-runs`, `POST /agent-runs/{id}/cancel` & `/approve`, `Idempotency-Key` | **PASS (Mock)** / **BLOCKED (Live GitHub)** | All M8 REST endpoints and `PRPublisher` + merge webhook sync pass on SQLite (`test_m6_m8_m10_workflows.py`) and real PostgreSQL 16 E2E. Minor gap: HTTP `Idempotency-Key` falls back to per-process memory when `arq_pool` is absent or Redis is down; `remediation_workflow.mjs` never creates real Omega interrupts for `/approve`. |
| **M9 — Web Dashboard (`apps/web`)** | React + Vite + TS dashboard (`Login`, `Onboarding`, `Dashboard`, `Findings`, `Runs`, `RemediationDetail`, `SettingsAndAudit`) | **PARTIAL** | TypeScript + Vite production build succeeds (`dist/` generated). Gaps vs `UX_AND_FRONTEND_SPEC.md`: no `lint` script or frontend tests; Onboarding Steps 1–2 lack API-driven installation/repo picker; `RunsPage` has no auto-polling; `DashboardPage` lacks coverage %, open PRs card, and trend view; `FindingsPage` lacks pagination controls. |
| **M10 — Night Shift Soak, Evals & Hackathon Demo** | Epoch cron scheduler (`OD-18`), `night_shift_runner.py`, Morning Report, `evals/`, `AT-17`/`AT-18` | **PARTIAL** / **BLOCKED (6h Soak)** | `dispatch_scheduled_epoch_scans` (`AT-17`), `generate_morning_report`, `evals/` calibration (`test_m10_evals_and_sonarqube.py`) pass. **Defect:** `night_shift_runner.py` does not execute or enqueue `ScanRun`s when `omega_enabled=False` and does not save `omega_run_id` when `omega_enabled=True`. Live `>= 6h` soak (`AT-18`) and demo video not executed. |

---

## D. Feature Verification Matrix

| Requirement | Source | Implementation | Test / Verification | Result | Evidence | Gap | Severity |
| --- | --- | --- | --- | --- | --- | --- | --- |
| FastAPI lifecycle, health, OpenAPI, correlation IDs | `API_SPECIFICATION.md`, `LLD.md` | `apps/api/main.py`, `routes/health.py`, `deps.py` | `test_health_and_db.py`, PG E2E check | **PASS** | `/health`, `/openapi.json`, `/docs`, CORS, `X-Request-Id` verified on PG 16 | None in API routing | Low |
| Config & secret validation in `staging`/`prod` | `SECURITY.md`, `config.py` | `packages/domain/config.py` | `test_phase1_security_fixes.py:365`, `test_config_and_logging.py` | **FAIL** | `test_settings_reject_placeholder_secrets_in_production` failed (`DID NOT RAISE ValueError`) | Test reads `.env` without `_env_file=None`; `config.py` ignores `caretaker_internal_token` & `omega_bearer_token` in prod check | High |
| Structured logging & secret redaction | `SECURITY.md §4`, `HLD §1` | `packages/domain/logging.py`, `apps/api/main.py:73-86` | `test_config_and_logging.py` | **PARTIAL** | Core secrets & patterns redacted; `test_config_and_logging.py` passes | `main.py` `extra_secrets` omits `omega_bearer_token`, `caretaker_internal_token`, `sonar_token`; `worker/main.py` passes no `extra_secrets` | Medium |
| PostgreSQL schema & Alembic chain (`0001`–`0002`) | `DATABASE_SCHEMA.md` | `packages/domain/db/models.py`, `migrations/versions/*` | Isolated `caretaker_audit_tmp` upgrade/downgrade/parity | **PASS** | `empty -> 0001 -> 0002 -> base -> head` exit `0`; 20 tables + columns 100% match ORM | `omega_studio` schema absent in dev DB until Omega runs | Low |
| Auth, cookies, JWT, RBAC, `AT-01` isolation | `API_SPECIFICATION.md §1`, `SECURITY.md §2` | `packages/domain/identity.py`, `apps/api/routes/auth.py`, `deps.py` | `test_at01_workspace_isolation.py`, `test_schemas_and_auth.py`, PG E2E | **PASS** | Scrypt, HS256 JWT, `HttpOnly` cookie, `403` role/workspace denials verified on PG 16 | No `POST /auth/users` registration route | Low |
| `FR-01`–`FR-02` GitHub App install, state, repo selection | `REQUIREMENTS_AND_ACCEPTANCE.md` | `packages/github_integration/{auth,client}.py`, `routes/github.py` | `test_github_integration.py`, `test_github_and_repo_api.py`, `test_phase1_security_fixes.py` | **PASS (Mock)** / **BLOCKED (Live)** | Signed single-use state, replay rejection (`403`), scoped token construction pass in mocks | Live GitHub blocked (no `GITHUB_APP_ID` / `.pem`) | Medium |
| `FR-18` Webhook HMAC, dedupe (`AT-02`, `AT-03`), PR sync | `API_SPECIFICATION.md §3.9` | `routes/github.py`, `webhooks.py`, `pr_publisher.py` | `test_at02_at03_webhooks.py`, `test_m6_m8_m10_workflows.py` | **PASS (Mock)** | `401` on bad HMAC, `duplicate` suppression, `pull_request.merged -> FIXED` verified | Live webhook delivery requires GitHub App | Low |
| `FR-03`–`FR-04` Repo onboarding & Java recon | `REQUIREMENTS_AND_ACCEPTANCE.md`, `repository-onboarding` | `packages/analysis_engine/{java_recon,reader,paths,xml_safety}.py`, `recon_service.py` | `test_java_recon.py`, `test_repository_recon_api.py` | **PASS** | Maven/Gradle/Spring detection, XXE block, symlink/traversal block, `REPOSITORY_UNSUPPORTED` (`422`) | None | Low |
| `FR-11`, `AT-04`–`AT-06`, `AT-13` Docker sandbox & proxy | `SECURITY.md §5`, `ADR-005`, `ADR-015` | `packages/sandbox_adapter/{docker_adapter,allowlist,manager}.py`, `proxy.py` | `test_sandbox_adapter.py`, `test_at04_at05_at06_at13_sandbox.py`, live Docker & proxy checks | **PASS** | Non-root `10001`, `CapEff=0`, read-only rootfs, `--network=none`, `proxy.py` `403`/`405`, 0 orphaned containers | `DockerSandboxAdapter._containers` is in-memory (mitigated by Docker label reaping) | Low |
| `FR-05`–`FR-08` Java analyzers, dedupe, priority scoring | `LLD.md §4`, `REQUIREMENTS_AND_ACCEPTANCE.md` | `packages/analysis_engine/analyzers/*`, `normalization.py`, `prioritization.py`, `scan_service.py` | `test_java_analyzers_and_normalization.py`, `test_eval_saas_billing_sandbox.py`, `test_m5_scan_pipeline.py` | **PASS** | Live offline Docker SpotBugs/PMD/Checkstyle/JaCoCo + structural checks pass; idempotent `FindingOccurrence` verified | None | Low |
| `ADR-007`, `ADR-016` LLM Gateway (Gemini/Mock, scrubbing, budget) | `AI_AGENT_ARCHITECTURE.md §4-5` | `packages/agent_orchestrator/{gemini_gateway,mock_llm,scrubber,validation,enrichment}.py` | `test_llm_and_prioritization.py`, `test_at07_at08_at15_policy_and_tirion.py` | **PARTIAL (Mock)** / **BLOCKED (Live)** | Consent, budget, scrubbing, schema validation verified. `MockLLMGateway` emits `DIAGNOSIS` JSON for `PLAN` calls | Live Gemini blocked (`GEMINI_API_KEY` absent); workspace rolling budget cap (`ADR-016 §4`) not enforced across runs | Medium |
| `ADR-009`, `ADR-013`, `ADR-014`, `AT-14` Omega Runtime & Crash Recovery | `ADR-009`, `ADR-013`, `ADR-014` | `apps/omega_runtime/*`, `packages/agent_orchestrator/omega_client.py` | `npm test` (4/4), `test_m6_m8_m10_workflows.py`, live `omega serve` probe | **FAIL** | `omega serve` creates 44 `omega_studio.*` PG tables with valid 43-char token | Default token generation invalid (`serve.mjs`/`.env.example`/`docker-compose.yml`); `inputFrom` fails at step 2; no HITL `interrupt()`; `tirion_supervisor.mjs` unused; `AT-14` untested on live `omega serve` | **Critical** |
| `FR-10`, `FR-12`, `ADR-011`, `AT-07`, `AT-15` Remediation & Tirion | `LLD.md §5`, `ADR-011`, `ADR-015` | `packages/remediation/{planner,policy,service}.py`, `tirion_adapter.py`, `routes/internal.py` | `test_m6_idempotency_and_policy.py`, `test_at07_at08_at15_policy_and_tirion.py` | **FAIL (Live Tirion)** / **PASS (Mock)** | `PolicyEvaluator` & `MockTirionWorker` pass | `tirion` binary missing from `caretaker-sandbox-tirion`; `TirionDockerAdapter` drops `read_token`, uses wrong settings path, defaults to `"bridge"` net; `internal_tirion_llm_proxy` auth token unauthenticated | **Critical** |
| `FR-13`–`FR-14`, `AT-09`, `AT-10`, `AT-12` Verification Runner | `LLD.md §6`, `REQUIREMENTS_AND_ACCEPTANCE.md` | `packages/verification/runner.py` | `test_at09_at10_at12_at16_verification.py`, PG E2E | **PASS (Mock)** | `DIFF_POLICY`, `SECRET_SCAN`, `STATIC_ANALYSIS`, `TARGETED_TESTS`, `BUILD`, `PLAN_DRIFT`, bounded retries (`<=2`) verified | `COVERAGE` in `VerificationRunner` always emits `UNAVAILABLE` (not parsed from JaCoCo XML during verify) | Medium |
| `FR-15`, `AT-08`, `AT-11` GitHub PR Publisher | `LLD.md §1`, `API_SPECIFICATION.md` | `packages/github_integration/pr_publisher.py` | `test_m6_m8_m10_workflows.py`, `test_at07_at08_at15_policy_and_tirion.py` | **PASS (Mock)** / **BLOCKED (Live)** | Default branch blocked, `caretaker/*` branch, evidence PR body, idempotency verified in mock | Live GitHub branch push/PR blocked without credentials | Medium |
| `FR-23`, `ADR-012`, `AT-16` SonarQube Quality Gate & Issues | `ADR-012`, `sonarqube-quality-gate` | `packages/analysis_engine/analyzers/sonarqube.py`, `.github/workflows/ci.yml`, `sonar-project.properties` | `test_m10_evals_and_sonarqube.py`, `test_at09_at10_at12_at16_verification.py` | **PASS (Mock)** / **BLOCKED (Live)** | Issue normalization, `UNAVAILABLE` handling, failed gate block (`AT-16`) verified with mocks | `internal_sonar_triage` endpoint never queries `SonarQubeClient`; live SonarQube blocked without `SONAR_TOKEN` & GitHub repo | Medium |
| `FR-17`, `FR-09`, M8 REST APIs & `Idempotency-Key` | `API_SPECIFICATION.md §2-3` | `apps/api/routes/{findings,remediations,agent_runs,repositories}.py`, `idempotency.py` | `test_m6_m8_m10_workflows.py`, PG E2E | **PASS** | `GET/PATCH /findings/{id}`, `POST /findings/{id}/remediations`, `GET /remediations/{id}`, `GET /agent-runs`, `cancel`, `approve`, `Idempotency-Key` verified | `idempotency.py` falls back to process RAM when Redis is unavailable | Low |
| `FR-16` Web Dashboard (`apps/web`) | `UX_AND_FRONTEND_SPEC.md` | `apps/web/src/*` | `npm run typecheck`, `npm run build` | **PARTIAL** | `tsc --noEmit` and `vite build` pass (`203.64 kB` JS bundle) | Missing `lint` script & UI tests; Onboarding Steps 1–2 manual ID entry; no 5s polling on `RunsPage`; missing trend/coverage/PR cards on Dashboard | Medium |
| `FR-19`, `FR-22`, `AT-17`, `AT-18` ARQ Worker, Night Shift & Morning Report | `OD-18`, `REQUIREMENTS_AND_ACCEPTANCE.md` | `apps/worker/{main,night_shift_runner}.py`, `packages/domain/night_shift.py` | `test_m6_m8_m10_workflows.py`, `test_worker_noop.py` | **PARTIAL** / **BLOCKED (Live Redis / 6h Soak)** | Epoch dedupe (`AT-17`), Morning Report, and soak loop tested in SQLite | `caretaker-redis` stopped (`6379` taken by `inventory_redis_dev`); `night_shift_runner.py` doesn't execute scans when `omega_enabled=False`; 6h soak not run | High |

---

## E. Test Results (Observed Directly)

| Suite / Command | Total | Passed | Failed | Skipped | Exit Code | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| `pytest tests/unit -q` | 53 | 53 | 0 | 0 | `0` | Pure domain, auth, GitHub mocks, Java recon/analyzers, LLM/scoring, Sonar/evals, M6 idempotency, sandbox unit, worker noop |
| `pytest tests/security -q` | 20 | 19 | 1 | 0 | `1` | `test_settings_reject_placeholder_secrets_in_production` failed because `Settings(app_env="prod")` loaded `.env` on disk (`_env_file=None` omitted) |
| `pytest tests/integration -q` | 13 | 13 | 0 | 0 | `0` | Includes live PostgreSQL `SELECT 1` and live `--network=none` Docker Maven scan on `saas-subscription-billing-backend` |
| **Pytest Total (`pytest -v -rs`)** | **86** | **85** | **1** | **0** | **`1`** | Duration `76.80s`. *(Note: `README.md` erroneously states `83 passed, 3 skipped`.)* |
| `ruff check apps packages tests` | — | — | — | — | `0` | Clean |
| `mypy apps packages` | 82 files | 82 | 0 | 0 | `0` | Clean |
| `apps/omega_runtime`: `npm test` (Node `v20.20.2` & `v22.22.3`) | 4 | 4 | 0 | 0 | `0` | Only tests static exports and direct `publishPrTool.execute()`—does **not** run workflows through Omega runner |
| `apps/web`: `npm run typecheck && npm run build` (Node `v22.22.3`) | — | — | — | — | `0` | `tsc --noEmit` + `vite build` succeeded (`44 modules transformed`) |
| Isolated PG 16 Alembic + Schema Parity (`caretaker_audit_tmp`) | — | — | — | — | `0` | `empty -> 0001 -> 0002 -> base -> head`, 20 app tables + 39 indexes verified |
| Isolated PG 16 Full E2E (`caretaker_audit_e2e`) | — | — | — | — | `0` | FastAPI lifespan + auth cookies + RBAC + `AT-01` + recon + scan + mock LLM + remediation + verification + mock PR + audit trail |
| Live Docker Sandbox (`caretaker-sandbox-java:latest`) & `proxy.py` | — | — | — | — | `0` | UID `10001`, `CapEff=0`, read-only rootfs, network/metadata blocked, proxy `403`/`405` verified |
| Live `omega serve` (`v1.5.0` on Node `v22.22.3` + temp PG) | 1 | 0 | 1 | 0 | `1` (run failed) | Failed out-of-box on token format; with valid 43-char token, created 44 `omega_studio.*` tables, ran step 1, **failed at step 2** (`scan_id is required for sonar_ingest_and_triage`) |

*Note on Blocked Tests:* Live external calls to GitHub API, Gemini API, SonarQube Cloud, Tirion CLI (`tirion` missing), dedicated `caretaker-redis` (`6379` port collision), and `>= 6h` Night Shift soak (`AT-18`) could not be executed in this pre-credentials audit.

---

## F. Security Findings

| ID | Severity | Finding & Location | Reproducible Evidence | Impact |
| --- | --- | --- | --- | --- |
| **SEC-01** | **Critical** | **Unauthenticated predictable bearer token on Tirion Control-Plane LLM Proxy** (`apps/api/routes/internal.py:239-257`, `packages/remediation/service.py:401`) | `internal_tirion_llm_proxy` accepts `Bearer proxy_<workspace_uuid>_<remediation_uuid>` and validates only that both UUIDs exist and match in DB—no HMAC signature, no random secret, and no expiry. | Any caller who knows/guesses a `workspace_id` and `remediation_id` can invoke `POST /api/v1/internal/llm/v1/chat/completions`, consuming LLM quota without authentication. |
| **SEC-02** | **High** | **`TirionDockerAdapter` defaults container network to `"bridge"`** (`packages/sandbox_adapter/tirion_adapter.py:221`, `packages/domain/config.py:88`) | `tirion_sandbox_network` defaults to `None`, causing `TirionDockerAdapter` to pass `"network": "bridge"`—granting unrestricted outbound internet/host-LAN access to the Tirion container, violating `ADR-015` (`--internal` network to LLM Proxy only). | Malicious repo files inspected by Tirion could enable arbitrary network egress if `tirion_sandbox_network` is not explicitly configured and validated as `Internal=True`. |
| **SEC-03** | **High** | **Production config validation skips `caretaker_internal_token` & `omega_bearer_token`, and `test_settings_reject_placeholder_secrets_in_production` fails** (`packages/domain/config.py:112-125`, `apps/omega_runtime/lib/bridge.mjs:8-10`) | `_reject_default_secrets_in_production` only validates `session_signing_key` and `github_webhook_secret`, leaving `CARETAKER_INTERNAL_TOKEN` (`replace-with-internal-bridge-token-min-32-chars`, shared as fallback in `bridge.mjs`) and empty `OMEGA_BEARER_TOKEN` allowed in `staging`/`prod`. | Default hardcoded internal bridge token could be accepted in staging/production, allowing forged calls to `/api/v1/internal/*` (which executes scans, patches, and PR publication). |
| **SEC-04** | **Medium** | **Log redaction omits internal, Omega, and SonarQube tokens** (`apps/api/main.py:73-86`, `apps/worker/main.py:543`) | `create_app()` registers only `session_signing_key`, `github_webhook_secret`, and `gemini_api_key` in `extra_secrets`; `worker/main.py` passes no `extra_secrets` at all. | If `omega_bearer_token`, `caretaker_internal_token`, or `sonar_token` appears in an exception message outside key=value syntax, `redact_secrets` will not strip it. |
| **SEC-05** | **Medium** | **Single-use OAuth state & `Idempotency-Key` degrade to in-memory sets when Redis is down** (`apps/api/routes/github.py:65-89`, `apps/api/idempotency.py:37-49`) | When `arq_pool` is `None` or `RedisError` occurs, `_claim_state_jti` and `idempotency.py` fall back to `app.state` dicts/sets (`used_state_jtis` clears completely at `10_000` entries). | Multi-worker deployments or restarts lose replay/idempotency protection if Redis is unavailable. |
| **SEC-06** | **Low** | **CORS `allow_origins` allows single origin cleanly, cookies set `Secure` only in `staging`/`prod`** (`apps/api/main.py:127-133`, `apps/api/routes/auth.py:84`) | `secure=settings.app_env in {"staging", "prod"}` — safe for `http://localhost:5173` locally, must remain `staging`/`prod` in deployment. | Informational; ensure `APP_ENV` is never `local`/`dev` in deployed environments. |

---

## G. Architecture and Documentation Mismatches

1. **Premature Status Claim in `README.md` vs. Other Docs:** `README.md` line 7 claims `"Milestones M1–M10 Implemented & Locally Verified"` and `"83 passed, 3 skipped"`, whereas `COMPLETION_REPORT.md` §7, `IMPLEMENTATION_BACKLOG.md`, `HLD.md`, `LLD.md`, and `API_SPECIFICATION.md` still label M6–M10 endpoints/components as `[Planned]` or `PROPOSED`, and actual `pytest` runs `86` tests (`85 passed, 1 failed`).
2. **ADR Internal Status Contradiction:** `ADR-009` through `ADR-016` state `Status: Accepted (Approved by Product Owner 2026-12-18)` in their metadata header while still containing `## Proposed Decision` / `(Proposed for Approval)` headings in their bodies.
3. **Environment Variable Naming Mismatch:** `ENGINEERING_GUIDE.md` §3 documents `OMEGA_SERVER_URL` and `SONAR_PROJECT_KEY`, whereas `.env.example` and `packages/domain/config.py` use `OMEGA_SERVE_URL` and `SONAR_ORGANIZATION` (with `sonar_project_key` stored per-repository in PostgreSQL).
4. **Omega `SubagentSupervisor` Architecture Drift (`ADR-011` vs. Code):** `apps/omega_runtime/lib/tirion_supervisor.mjs` implements `createSupervisedTirionRunner`, which is tested in `workflows.test.mjs` but **never imported or invoked** by `remediation_workflow.mjs` (which instead calls `/api/v1/internal/remediations/{id}/tirion-edit` directly via `bridge.mjs`).
5. **Omega HITL & Retry Graph Drift (`LLD.md §2` & `ADR-011` vs. `remediation_workflow.mjs`):** Docs describe conditional `VERIFYING -> RECOVERING -> EDITING` Omega graph edges and Omega `requireApproval` HITL interrupts (`interrupts.list` / `interrupts.resolve`), whereas `remediation_workflow.mjs` puts the retry loop inside one `toolStep` and never emits an Omega interrupt on `NEEDS_REVIEW`.
6. **Tirion Config Path & Diff Drift (`ADR-011` vs. `tirion_adapter.py`):** `ADR-011` specifies `$TIRION_HOME/config/user-settings.toml`, while `tirion_adapter.py` writes `/home/sandbox/.tirion/settings.toml`; `TirionDockerAdapter` also runs `git diff` without staging new files (`git add -N`), missing newly created test files.
7. **`internal_sonar_triage` Endpoint vs. Docstring:** `apps/api/routes/internal.py:111` claims Superstep 2 performs scan triage & SonarQube summary, yet `internal_sonar_triage` only reads `scan.health_summary` without calling `SonarQubeClient` (Sonar issue ingestion actually happens inside `scan_service.execute_scan_run` during Superstep 1).
8. **`Coverage` Check During Verification (`LLD.md §6.1` vs. `runner.py`):** `VerificationRunner` always records `COVERAGE` as `UNAVAILABLE` (`runner.py:400-409`) without parsing JaCoCo XML even when present.
9. **`omega-client` Version Pin:** `pyproject.toml` specifies `omega-client>=1.5.0,<2.0.0`, `POST_M5_ALIGNMENT_AUDIT.md` & `OPEN_DECISIONS.md` pin `1.5.0`, while `.venv` has `omega-client 1.6.0` installed.

---

## H. Credential-Dependent Checklist

| Credential / External Service | Environment Variable / Path | Functionality Blocked Today | What It Unlocks Once Provided |
| --- | --- | --- | --- |
| **GitHub App ID & Private Key** | `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH` (`./secrets/github-app.private-key.pem`) | Live GitHub App JWT (`RS256`), installation discovery, single-repo read/write tokens, HTTPS clone of private repos, `caretaker/*` branch push, PR creation (`AT-08`, `AT-11`) | End-to-end live GitHub onboarding, real PR delivery, webhook sync on a sandbox GitHub repo |
| **GitHub Webhook Secret (Live)** | `GITHUB_WEBHOOK_SECRET` (real secret + public ingress/tunnel) | Live `pull_request` / `installation` webhook delivery from GitHub | Real-time PR-triggered scans and automatic `FIXED` sync upon PR merge |
| **Gemini API Key** | `GEMINI_API_KEY` | Live `GeminiLLMGateway` calls (`DIAGNOSIS` enrichment, `PLAN` generation, Tirion Control-Plane LLM proxy upstream) | Real LLM-assisted diagnosis, planning, and Tirion code generation |
| **SonarQube Cloud Token & Org** | `SONAR_TOKEN`, `SONAR_ORGANIZATION` (+ public GitHub remote) | Live `SonarQubeClient.search_project_issues`, `SONAR_QUALITY_GATE`, and CI `SonarSource/sonarqube-scan-action` | Authoritative `main` & PR Quality Gate verification (`FR-23`, `AT-16`) |
| **Tirion CLI Binary** | `/usr/local/bin/tirion` inside `caretaker-sandbox-tirion:latest` | Real headless `tirion --prompt ... --format result-json` code edits (`AT-15`) | Live autonomous bounded code/test edits in isolated Docker |
| **Valid Omega Serve Token** | `OMEGA_BEARER_TOKEN` (43-char base64url) + Node `>= 22.18.0` | Stock `omega serve` startup & authenticated `omega-client` connection | Live durable Omega workflows, `omega_studio.*` checkpoints, `SIGKILL` recovery |
| **Dedicated Redis Instance** | `REDIS_URL` (`caretaker-redis` on free port) | Live ARQ worker queue (`enqueue_job`, `cron_jobs`), Redis-backed `Idempotency-Key` & OAuth state replay protection | End-to-end asynchronous API → ARQ → Worker → Omega execution |

---

## I. Prioritized Defect List

### Critical
1. **Omega Multi-Step Workflows Fail at Step 2 (`scan_workflow.mjs`, `remediation_workflow.mjs`):** `inputFrom: "nodes.<prev>"` does not pass flat fields (`scan_id`, `remediation_id`) because Omega `toolStep` wraps outputs. *Why it matters:* Every Omega-backed scan and remediation workflow fails immediately in live `omega serve`.
2. **Omega Serve Token Generation & Defaults Invalid (`serve.mjs`, `.env.example`, `docker-compose.yml`):** Generates 48-char hex or invalid placeholder strings instead of the 43-char base64url token required by `@future-agi/omega`. *Why it matters:* `omega-runtime` container / `npm run serve` crashes on startup.
3. **`tirion` Binary Missing & `TirionDockerAdapter` Broken (`sandbox-tirion.Dockerfile`, `tirion_adapter.py`):** Binary not installed in `caretaker-sandbox-tirion:latest`; adapter also omits `read_token` (`GIT_ASKPASS`) on `git fetch`, uses wrong settings path, and misses untracked new test files in `git diff`. *Why it matters:* Live Tirion remediation (`M7`) cannot run at all.
4. **Unauthenticated Control-Plane Tirion LLM Proxy (`apps/api/routes/internal.py`):** `proxy_<ws_id>_<rem_id>` bearer token lacks cryptographic signing/entropy and skips workspace budget/usage metering (`ADR-016`). *Why it matters:* Direct LLM quota abuse / unauthorized proxy access if internal routes are reachable.

### High
5. **`TirionDockerAdapter` Network Defaults to `"bridge"` (`tirion_adapter.py:221`):** Allows full outbound internet access unless `TIRION_SANDBOX_NETWORK` is set and enforced `Internal=True`. *Why it matters:* Violates `ADR-015` sandbox egress isolation.
6. **Production Config Validation Gaps & Failing Security Test (`config.py`, `test_phase1_security_fixes.py`):** `test_settings_reject_placeholder_secrets_in_production` fails when `.env` exists; `config.py` does not reject default `caretaker_internal_token` or empty `omega_bearer_token` in `staging`/`prod`. *Why it matters:* CI/local test suite exits `1` and staging/prod could boot with default internal bridge secret.
7. **Omega HITL Interrupts & Per-Retry Supersteps Missing (`remediation_workflow.mjs`):** `NEEDS_REVIEW` exits as `succeeded` without creating an Omega interrupt, and retries run inside a single `toolStep`. *Why it matters:* `POST /agent-runs/{id}/approve` cannot resolve real Omega interrupts and mid-retry `SIGKILL` replays earlier attempts.
8. **Redis Port Collision & Night Shift Local Fallback Gap (`docker-compose.yml`, `night_shift_runner.py`):** `caretaker-redis` is stopped (`6379` held by `inventory_redis_dev`); `night_shift_runner.py` leaves scheduled scans `QUEUED` unexecuted when `omega_enabled=False`. *Why it matters:* Local ARQ and non-Omega Night Shift soak cannot process queued scans.
9. **Default WSL Node `v20.20.2` Too Old for Omega:** Requires nvm `v22.22.3` on `PATH` (`apps/omega_runtime` requires `>= 22.18.0`). *Why it matters:* Local developer commands fail without explicit nvm activation.

### Medium
10. **Log Redaction Misses Internal/Omega/Sonar Secrets (`apps/api/main.py`, `apps/worker/main.py`):** `extra_secrets` omits `omega_bearer_token`, `caretaker_internal_token`, and `sonar_token`.
11. **Missing Workspace Rolling Budget Enforcement (`ADR-016`):** Only per-scan caps are checked; workspace daily/monthly token & USD budgets are not implemented.
12. **`MockLLMGateway` Emits Wrong Schema for `task_type="PLAN"` (`mock_llm.py`):** Triggers `ValidationError` fallback warning on every mock remediation plan.
13. **Verification `COVERAGE` Check Always `UNAVAILABLE` (`runner.py`):** Does not run/parse JaCoCo delta during verification.
14. **Web UI Missing Onboarding Discovery API, Live Polling & Tests (`apps/web`):** Manual UUID entry in Onboarding Step 2, no auto-poll on `RunsPage`, no ESLint/Vitest checks.
15. **Documentation & README Drift (`README.md`, `ENGINEERING_GUIDE.md`, `ADRs`):** Premature M1–M10 verified claim and `83 passed, 3 skipped` test count in `README.md`; wrong env var names in `ENGINEERING_GUIDE.md`.

### Low
16. **In-Memory Fallback for OAuth State JTI & `Idempotency-Key` (`github.py`, `idempotency.py`):** Single-process only if Redis is unavailable.
17. **Internal Sonar Triage Route Is a DB Read Pass-Through (`internal.py`):** Misleading name (`sonar-triage`) when Sonar issue ingestion runs in Step 1 (`scan_service.py`).

---

## J. Recommended Next Actions

### 1. Bugs That Must Be Fixed First
1. Fix `scan_workflow.mjs` and `remediation_workflow.mjs` step input wiring (pass `{{input}}` or extract `.output` from `nodes.<prev>`) and add a real `omega-core` workflow-runner execution test (not just object-import assertions) in `apps/omega_runtime/test/`.
2. Fix `apps/omega_runtime/scripts/serve.mjs` to generate a valid 43-char base64url token (`randomBytes(32).toString("base64url")`) and honor updated `OMEGA_BEARER_TOKEN` on restart; update `.env.example` and `docker-compose.yml` defaults/docs.
3. Secure `internal_tirion_llm_proxy` with an HMAC-signed or DB-persisted ephemeral per-run secret + workspace rolling budget check + `UsageRecord` persistence.
4. Fix `TirionDockerAdapter` (`GIT_ASKPASS` for `read_token`, `$TIRION_HOME/config/user-settings.toml`, `git add -N` before `git diff`, fail-closed `Internal=True` validation on `tirion_sandbox_network`).
5. Fix `test_settings_reject_placeholder_secrets_in_production` (`_env_file=None`), reject default `caretaker_internal_token`/`omega_bearer_token` in `staging`/`prod` in `config.py`, and pass all secret fields to `extra_secrets` in `main.py` & `worker/main.py`.

### 2. Missing Implementations to Complete
1. Install `tirion` CLI binary into `caretaker-sandbox-tirion:latest` (via `sandbox-tirion.Dockerfile`).
2. Wire Omega HITL `workflowInterrupt` and per-superstep retry edges in `remediation_workflow.mjs` (and connect `tirion_supervisor.mjs` if Omega `SubagentSupervisor` supervision is intended).
3. Wire `night_shift_runner.py` to execute/enqueue dispatched scans when `OMEGA_ENABLED=false` and persist `omega_thread_id`/`omega_run_id` when `OMEGA_ENABLED=true`.
4. Complete `apps/web` Onboarding Step 1–2 GitHub installation/repo-picker flow, `RunsPage` 5s polling, Dashboard coverage/PR cards, and add frontend lint/tests.

### 3. Documentation Corrections
1. Update `README.md` status banner to accurately reflect current verification results (`85 passed, 1 failed` pytest, live Omega/Tirion blockers) until all Critical/High fixes pass.
2. Reconcile `COMPLETION_REPORT.md`, `IMPLEMENTATION_BACKLOG.md`, `API_SPECIFICATION.md`, and `ADR-009`–`016` (`Proposed Decision` headers vs `Accepted` status).
3. Fix `OMEGA_SERVER_URL` → `OMEGA_SERVE_URL` and `SONAR_PROJECT_KEY` clarification in `ENGINEERING_GUIDE.md` §3.

### 4. Credential-Backed Tests (Once Credentials Arrive)
1. **GitHub App:** Live installation callback, private-repo shallow clone via `egress-proxy`, `caretaker/*` branch push, and PR creation + merge webhook (`AT-08`, `AT-11`).
2. **Gemini API:** Live `GeminiLLMGateway` `DIAGNOSIS` & `PLAN` structured outputs and Control-Plane Tirion LLM proxy forwarding.
3. **SonarQube Cloud:** Connect `Night-shift-hacka` public repo (`SONAR_TOKEN`), verify green Quality Gate on `main`, and verify `AT-16` failed-gate blocking against a real SonarQube project.
4. **Redis & Omega Live `SIGKILL` (`AT-14`):** Start dedicated `caretaker-redis` (free port `6379` or remap), run `omega-runtime` + `api` + `worker`, `SIGKILL` `omega serve` mid-workflow, and prove PostgreSQL checkpoint resumption with 0 duplicate findings.

### 5. Hackathon-Specific Integration Work
1. Set default WSL Node to `v22.22.3` (`nvm alias default 22.22.3`).
2. Execute the `>= 6-hour` unattended Night Shift soak (`AT-18`) producing `runs/night-shift.log` and Morning Report.
3. Record `<= 3-minute` demo video showing Tirion, Omega agents, SonarQube Quality Gate, pull-the-plug recovery, and Morning Report.

---

## K. Final Assessment

**Assessment:** **NOT READY — CRITICAL ISSUES**

**Reasoning:** While the M1–M5 Python Control Plane, PostgreSQL schema/migrations, RBAC/tenancy controls, `--network=none` Java Docker sandbox, and deterministic static analysis/scoring pipeline are genuinely implemented and locally verified (passing `ruff`, `mypy`, and 85/86 `pytest` cases including live Docker Java analysis), **four Critical defects block live end-to-end operation**: (1) `apps/omega_runtime` workflows fail at superstep 2 in live `omega serve` due to `inputFrom` data wrapping, (2) `omega serve` rejects the repository's default/generated bearer token format, (3) `tirion` is absent from `caretaker-sandbox-tirion:latest` alongside three `TirionDockerAdapter` bugs, and (4) `internal_tirion_llm_proxy` relies on an unauthenticated predictable token format. Resolving these Critical/High defects before introducing production/hackathon credentials is essential.

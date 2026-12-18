# Complete Full Project Check & Docs Verification Report

**Project:** Codebase Caretaker (`Night-shift-hacka`)  
**Verification Date:** 2026-12-18  
**Branch / HEAD:** `main` at `6daf507` (`31` modified tracked files, `164` untracked entries preserved untouched)  
**Scope:** End-to-end verification of documentation, environment, services, automated checks, live runtime flows (PostgreSQL 16, Omega Runtime + `SIGKILL` recovery, Docker sandboxes, GitHub App, Gemini API, SonarQube Cloud, FastAPI RBAC), and frontend (`apps/web`).  
**Safety Compliance:** Zero destructive git commands; zero secrets printed or copied; `caretaker` DB and volumes untouched; temporary isolated DBs created and dropped cleanly; zero orphaned `caretaker.managed=true` containers; zero real PRs opened or pushed.  
**Report Location:** `docs/reports/FULL_DOCS_VERIFICATION_REPORT.md` (existing `docs/reports/PRE_CREDENTIALS_SYSTEM_AUDIT.md` preserved untouched).

---

## 1. Overall Verdict

**Verdict:** **`NOT READY`**

**Reason:** Core backend, security controls, migrations, RBAC, Docker Java sandbox hardening, and **live Omega `omega serve` workflows + true `SIGKILL` crash recovery** all pass—**but 3 live blockers break end-to-end operation right now:** (1) `gemini-2.5-flash` returns HTTP `404` and `GeminiLLMGateway` crashes on `additionalProperties`/list-`type` JSON Schemas; (2) `caretaker-sandbox-tirion:latest` image lacks `/usr/local/bin/tirion` (needs rebuild from updated Dockerfile); and (3) `pytest` fails `3/90` tests due to sibling repo `saas-subscription-billing-backend` advancing from `7237fa2` to `4eaaf52`, while `caretaker-redis`, `egress-proxy`, `omega-runtime` Compose containers, GitHub App installation, and SonarQube analyses are not yet active/run.

---

## 2. Environment, Services & Config Check

| Component | Documented Requirement | Directly Observed State | Status |
| --- | --- | --- | --- |
| **Python & `.venv`** | Python `3.12+` | `Python 3.12.3`; `pip check`: `No broken requirements found.` | OK |
| **Node.js & `nvm`** | Node `>= 22.18.0` (`.nvmrc`: `22.22.3`) | `nvm default -> 22 (-> v22.22.3)`; **non-interactive default `/usr/bin/node` is `v20.20.2` (`npm 10.8.2`)** | WARN |
| **Docker & Compose** | Docker Engine + Compose | `Docker version 28.3.2`, `Docker Compose version v2.38.2` | OK |
| **`caretaker-postgres`** | `postgres:16-alpine` on `:5432` | `Up (healthy)` on `5432`; `alembic_version = 0002_m6_omega_and_idempotency`; `public` schema has `21` tables (`20` app + `alembic_version`); `omega_studio` schema absent in dev DB until Omega runs | OK |
| **Fresh Alembic `upgrade head`** | Clean migration chain `0001` → `0002` | Tested on fresh temp DB `caretaker_verify_tmp_32537`: `0001_initial_schema` → `0002_m6_omega_and_idempotency (head)`, `21` tables, temp DB dropped | OK |
| **`caretaker-redis`** | `redis:7-alpine` on `:6379` | **`Created` (stopped)**. Port `6379` is occupied by unrelated container `inventory_redis_dev` (`Up`). Redis `PING: True` and ARQ pool round-trip hit `inventory_redis_dev`, **not** `caretaker-redis`. | CONFLICT |
| **`caretaker-egress-proxy`** | Running on `caretaker_egress` + `caretaker_checkout_internal` | **Not created / not running**; Docker network `caretaker_checkout_internal` does not exist yet | MISSING |
| **`caretaker-omega-runtime`** | Running on `:4180` | **Not created / not running** via Compose (standalone `omega serve` verified live on temp port `4281`) | NOT RUNNING |
| **`caretaker-sandbox-java:latest`** | Offline Java analyzer image | Present (`594MB`, created `2026-12-17 18:07:54 +0000 UTC`); UID `10001`, `CapEff=0`, read-only rootfs, no `/var/run/docker.sock` verified live | OK |
| **`caretaker-sandbox-tirion:latest`** | Contains `/usr/local/bin/tirion` | Present (`184MB`, created `2026-12-18 12:00:43 +0000 UTC`), **but `ls: /usr/local/bin/tirion: No such file or directory`!** Built before Dockerfile was updated to install Tirion. | FAIL |
| **Host CLI binaries** | Optional local `tirion`, `omega`, `sonar-scanner` | None on host `PATH` (`tirion: not on PATH`, `omega: not on PATH`, `sonar-scanner: not on PATH`) | INFO |
| **`.env` & `Settings()`** | Populated config, valid secrets (no values printed) | `Settings()` loaded OK: `APP_ENV=local`, `OMEGA_ENABLED=true`, `TIRION_ENABLED=false`, `TIRION_SANDBOX_NETWORK=None` (unset in `.env`!), `SANDBOX_CHECKOUT_NETWORK=caretaker_checkout_internal`, `OMEGA_BEARER_TOKEN` (`len=43`, valid base64url=`True`), `CARETAKER_INTERNAL_TOKEN` (`len=64`, non-placeholder), `SESSION_SIGNING_KEY` (`len=64`), `GITHUB_APP_ID` (`len=7`, nonzero), `secrets/github-app.private-key.pem` exists (`1675` bytes, `-rw-------`), `GEMINI_API_KEY` (`len=53`, non-placeholder), `SONAR_TOKEN` (`len=40`, non-placeholder), `SONAR_ORGANIZATION` (`len=10`) | WARN (`TIRION_SANDBOX_NETWORK` unset; `GEMINI_MODEL=gemini-2.5-flash` returns 404) |
| **Git remote & Governance** | Public GitHub remote + OSI `LICENSE` + `sonar-project.properties` | Apache-2.0 `LICENSE` present; `sonar-project.properties` present (`sonar.projectKey=codebase-caretaker`, missing `sonar.organization`); `.github/workflows/ci.yml` present; **`git remote -v` is empty** | WARN |
| **Structured JSON Log Redaction** | All secrets redacted (`collect_sensitive_secrets`) | JSON valid, `ghs_`, `sk-`, and `gemini_tok` redacted; `collect_sensitive_secrets()` in `packages/domain/logging.py:143-153` includes all 6 tokens (`session_signing_key`, `github_webhook_secret`, `gemini_api_key`, `omega_bearer_token`, `caretaker_internal_token`, `sonar_token`), used in both `apps/api/main.py:81` and `apps/worker/main.py:544`; `test_runtime_log_redaction_strips_omega_internal_and_sonar_secrets` **PASSED** | OK |
| **Hygiene After Verification** | Zero orphaned containers / temp DBs | `docker ps -a --filter 'label=caretaker.managed=true'` empty; zero `caretaker*tmp*` DBs remaining | OK |

---

## 3. Automated Test & Static Check Scoreboard

| Command | Total | Passed | Failed | Skipped | Exit Code | Notes |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `.venv/bin/pytest tests/unit -q` | 54 | 53 | 1 | 0 | `1` | `test_recon_reads_sample_repo_readonly_without_modifications` failed due to sibling repo advancing |
| `.venv/bin/pytest tests/security -q` | 23 | 23 | 0 | 0 | `0` | **All 23 security tests pass** (incl. `test_settings_reject_placeholder_secrets_in_production`, log redaction, `AT-01`..`AT-16`, `internal_llm_proxy`) |
| `.venv/bin/pytest tests/integration -q` | 13 | 11 | 2 | 0 | `1` | Both failures are in `test_eval_saas_billing_sandbox.py` against sibling repo `4eaaf52` |
| **`.venv/bin/pytest tests -v -rs` (Total)** | **90** | **87** | **3** | **0** | **`1`** | Duration `35.79s` (full run; note `README.md` still says `83 passed, 3 skipped`) |
| `.venv/bin/ruff check apps packages tests` | — | — | — | — | `0` | `All checks passed!` |
| `.venv/bin/mypy apps packages` | 82 files | 82 | 0 | 0 | `0` | `Success: no issues found in 82 source files` |
| `apps/omega_runtime`: `npm test` (Node `v22.22.3`) | 11 | 11 | 0 | 0 | `0` | Includes `auth_config`, `serve.mjs` fail-closed, `annotations.idempotent`, `scanWorkflow` & `remediationWorkflow` step propagation tests |
| `apps/web`: `npm run typecheck && npm run build` (Node `v22.22.3`) | — | — | — | — | `0` | `tsc --noEmit` + `vite build` (`44 modules`, `dist/assets/index-BREX9gJM.js` `203.64 kB`) |

### Exact Root Cause of All 3 Pytest Failures
The sibling repository `/home/devcontainers/Projects/Active/saas-subscription-billing-backend` is now at commit `4eaaf52` (`test,chore(dx): add unit, integration, failure, concurrency, and E2E tests plus Docker DX setup`), whereas the tests assume the older baseline commit `7237fa2` (`Phase 1: Baseline SaaS Subscription Management Backend with seeded issues`):

1. **`tests/unit/test_java_recon.py::test_recon_reads_sample_repo_readonly_without_modifications` (line 145):** Fails because `pom.xml` now includes `'Spring Actuator'` at index 5 (`['Spring Boot', ..., 'Spring Actuator', 'Flyway']` vs expected list without `'Spring Actuator'`).
2. **`tests/integration/test_eval_saas_billing_sandbox.py::test_eval_static_structural_rules_against_sample_repo_readonly` (line 64):** Fails asserting `'JAVA_STRUCT:UNUSED_PRIVATE_METHOD' in rules`; current repo produces `{'JAVA_STRUCT:COMPLEX_NESTED_METHOD', 'JAVA_STRUCT:DUPLICATE_BUSINESS_LOGIC'}`.
3. **`tests/integration/test_eval_saas_billing_sandbox.py::test_live_offline_docker_sandbox_analyzes_sample_repo_end_to_end` (line 145):** `java_structural` **PASSED** (`exit=0`, `11` findings), while `spotbugs`, `pmd`, `checkstyle`, and `jacoco` returned `FAILED` with `VALIDATION_ERROR: Unable to read workspace file 'target/spotbugsXml.xml'` (and `pmd.xml`, `checkstyle-result.xml`, `jacoco.xml`), because the offline Maven cache in `caretaker-sandbox-java:latest` predates dependencies added in `4eaaf52` / `f8c4f22`.

---

## 4. Live Runtime Verification Results

### Live-Verified (Executed Against Real Local Services / External APIs)
- **FastAPI Control Plane + PostgreSQL 16 (isolated temp DB `caretaker_live_e2e_tmp_9294`):**
  - Lifespan startup/shutdown clean; `GET /api/v1/health` → `200`, echoes `X-Request-Id`.
  - `POST /api/v1/auth/session` → `200`, `HttpOnly` cookie set; `DELETE /api/v1/auth/session` → `200`.
  - `AT-01` cross-workspace read → `403`.
  - RBAC: `VIEWER` kill switch → `403`, `MEMBER` kill switch → `403`, `MEMBER` audit events → `403`.
  - `ADMIN` kill switch ON/OFF → `200`/`200`; `audit_events` persisted (`audit_count=5`, `has_kill_switch_event=True`).
  - Internal bridge without token → `401`.
  - Tirion LLM proxy with forged predictable token `Bearer proxy_<ws>_<rem>` → `401` (now properly signed HS256 JWT via `verify_tirion_proxy_token` in `packages/domain/identity.py:129-151`!).
  - OpenAPI registers **35 paths, 42 operations** (all M1–M8 + internal bridge routes).
- **Omega Runtime (`omega serve` on Node `v22.22.3`, isolated temp DB `caretaker_omega_live_tmp_19262`, mock Control-Plane bridge):**
  - Started cleanly on port `4281`; created **`44` `omega_studio.*` tables** in PostgreSQL 16.
  - Unauthenticated `GET /studio/v1/threads` → **`401`**.
  - `caretaker-scan-workflow`: `status=succeeded`, `checkpoints=3`, `calls=2` (`['/api/v1/internal/scans/.../execute-analysis', '/api/v1/internal/scans/.../sonar-triage']`).
  - `caretaker-remediation-workflow`: `status=succeeded`, `checkpoints=3`, `calls=5` (`['.../plan', '.../tirion-edit', '.../verify', '.../sonar-gate', '.../publish']`).
  - **True Process-Group `SIGKILL` Pull-the-Plug Test** (killed entire `PGID=19391` including `omega.mjs` child mid-step-2; bridge logged `BrokenPipeError`): restarted `omega serve` → `resumed_ok=True`, `final_status=succeeded`, `calls_before=['.../execute-analysis', '.../sonar-triage']`, `calls_after=['.../sonar-triage']`, **`step1_repeated=False`**.
- **Docker Java Sandbox & Egress Proxy (`caretaker-sandbox-java:latest`, `infrastructure/docker/egress-proxy/proxy.py`):**
  - Verified live: `UID=10001 GID=10001`, `CapEff: 0000000000000000`, rootfs read-only (`Read-only file system`), `/var/run/docker.sock` absent.
  - `proxy.py` verified: blocks `127.0.0.1`, `169.254.169.254`, `10.0.0.1`, `192.168.1.1`, `100.64.0.1` (allows `140.82.121.4`), blocks `evil.com:443`, `github.com:80`, and `169.254.169.254:443`.
- **GitHub App (Read-Only):**
  - `RS256` App JWT signed cleanly (`len=448`, `3` parts).
  - `GET /app` → `200 OK` (`slug=codebase-caretaker-dev-mukul`, `permissions={'contents': 'write', 'metadata': 'read', 'pull_requests': 'write'}`, `events=['pull_request', 'push']`).
  - `GET /app/installations` → `200 OK` (**`count=0`** — App is not installed on any GitHub repository yet!).
- **Gemini LLM Gateway (Live):**
  - **With configured default `gemini-2.5-flash`:** **FAILED** — `ClientError 404 NOT_FOUND: This model models/gemini-2.5-flash is no longer available to new users. Please update your code to use models/gemini-3.5-flash-lite...`
  - **With `finding_enrichment_v1.schema.json`:** **FAILED** — `additionalProperties: false` causes HTTP `400 INVALID_ARGUMENT: Unknown name "additional_properties"`, and `"type": ["string", "null"]` causes `AttributeError: 'list' object has no attribute 'upper'` inside `google-genai`.
  - **With `gemini-3.5-flash-lite` + cleaned schema (no `additionalProperties`, no list `type`):** **PASSED** — `in_tok=114`, `out_tok=25`, `cost_usd=0.000032`, `latency_ms=11044`, `parsed={'status': 'ok', 'saw_literal_ghs_token': False, 'saw_redacted_marker': True}`. Prompt-injection ignored and `ghs_` secret scrubbed to `[REDACTED]` before dispatch!
- **SonarQube Cloud (Read-Only):**
  - `GET /api/authentication/validate` → `HTTP 200 {"valid":true}`.
  - `GET /api/organizations/search` → `HTTP 200 org_count=1`.
  - `GET /api/projects/search` → `HTTP 200 project_count=1 keys=['MUKULBUROL_saas-subscription-billing-backend']`.
  - `QualityGate(MUKULBUROL_saas-subscription-billing-backend)` → `status=UNAVAILABLE`, `raw=NONE` (`no analysis available yet`). **No SonarQube project exists yet for `codebase-caretaker` itself.**
- **Redis / ARQ Connectivity:**
  - `aioredis.ping()` → `True`, ARQ pool `set`/`get`/`delete` round-trip → `b'ok'` — **caveat:** port `6379` is currently answered by unrelated container `inventory_redis_dev`, NOT `caretaker-redis`.

### Mock-Verified Only (Not Yet Live-Verified Against Real External Systems)
- GitHub App installation callback, single-repo read/write installation token minting, private-repo clone via `egress-proxy`, `caretaker/*` branch push, PR creation, and merge webhook sync (`AT-02`, `AT-03`, `AT-08`, `AT-11`).
- Supervised Tirion CLI execution inside `caretaker-sandbox-tirion:latest` (blocked because `/usr/local/bin/tirion` is missing from the built image and `TIRION_SANDBOX_NETWORK` is unset).
- Remediation planning (`PLAN`), `VerificationRunner` (`DIFF_POLICY`..`BUILD`, `SONAR_QUALITY_GATE` failing-gate block `AT-16`, bounded retry stop at `2` `AT-10`).
- ARQ worker cron execution against dedicated `caretaker-redis`, `night_shift_runner.py` 6-hour soak (`AT-18`), and live browser E2E walkthrough of `apps/web`.

---

## 5. Requirements (`FR-01`–`FR-24`), Acceptance Tests (`AT-01`–`AT-18`) & Milestones (`M1`–`M10`) Mapping

### Functional Requirements (`FR-01`–`FR-24`)
| Req | Status | Source Evidence | Notes |
| --- | --- | --- | --- |
| `FR-01`–`FR-02` | **IMPLEMENTED (Mock + JWT Live)** | `apps/api/routes/github.py`, `repositories.py`, `packages/github_integration/{auth,client}.py` | Live App JWT works, `installations count=0`; live App missing `installation`/`installation_repositories` webhook events |
| `FR-03`–`FR-04` | **IMPLEMENTED** | `packages/domain/recon_service.py`, `scan_service.py`, `packages/analysis_engine/java_recon.py` | Test against sibling repo drifted due to `4eaaf52` |
| `FR-05`–`FR-08` | **IMPLEMENTED** | `packages/analysis_engine/analyzers/*`, `normalization.py`, `prioritization.py` | Offline Maven cache stale for `4eaaf52` |
| `FR-09` | **IMPLEMENTED** | `apps/api/routes/findings.py` (`GET/PATCH /findings/{id}`), `repositories.py` | Working & tested |
| `FR-10`–`FR-12` | **IMPLEMENTED (Mock)** / **BLOCKED (Live Tirion)** | `packages/remediation/{planner,policy,service}.py`, `packages/sandbox_adapter/tirion_adapter.py` | Code fixed (`Internal=True`, `GIT_ASKPASS`, `user-settings.toml`, `git add -N .`), **image rebuild needed** |
| `FR-13`–`FR-14` | **IMPLEMENTED (Mock)** | `packages/verification/runner.py` | `COVERAGE` always emits `UNAVAILABLE` during verify |
| `FR-15` | **IMPLEMENTED (Mock)** | `packages/github_integration/pr_publisher.py` | Live PR untested (no installation) |
| `FR-16` | **PARTIAL** | `apps/web/src/*` (7 routes, builds cleanly) | Missing API repo-picker in Onboarding Steps 1–2, 5s auto-poll on `RunsPage`, Dashboard coverage/PR/trend cards, lint/UI tests |
| `FR-17` | **IMPLEMENTED** | `apps/api/routes/repositories.py`, `apps/api/idempotency.py` | Falls back to process RAM if Redis down |
| `FR-18` | **IMPLEMENTED (Mock)** | `apps/api/routes/github.py`, `webhooks.py` | HMAC + dedupe verified |
| `FR-19` | **IMPLEMENTED (Partial)** | `apps/worker/main.py:592`, `packages/domain/night_shift.py` | `night_shift_runner.py` doesn't enqueue/run scans when `omega_enabled=False` |
| `FR-20` | **IMPLEMENTED (Live)** | `packages/domain/audit.py`, `apps/api/routes/workspaces.py` | Verified live on PG 16 |
| `FR-21` | **IMPLEMENTED (Live)** | `apps/omega_runtime/*`, `packages/agent_orchestrator/omega_client.py` | Verified live `omega serve` + `PGID SIGKILL` recovery |
| `FR-22` | **PARTIAL** | `apps/worker/night_shift_runner.py`, `packages/domain/night_shift.py` | 6h soak not yet run; `omega_run_id` not persisted by `night_shift_runner.py` |
| `FR-23` | **IMPLEMENTED (Auth Live)** | `packages/analysis_engine/analyzers/sonarqube.py`, `.github/workflows/ci.yml` | Auth/org/project verified live; no analysis pushed; `internal_sonar_triage` doesn't query `SonarQubeClient` |
| `FR-24` | **IMPLEMENTED (Code)** / **BLOCKED (Image)** | `packages/sandbox_adapter/tirion_adapter.py`, `infrastructure/docker/sandbox-tirion.Dockerfile` | Rebuild image to install `/usr/local/bin/tirion` |

### Acceptance Tests (`AT-01`–`AT-18`)
- **`AT-01`–`AT-06`, `AT-13`, `AT-15` (code/mock), `AT-07`–`AT-10`, `AT-12`, `AT-16`:** Covered and passing in `tests/security/` (`23/23` exit `0`).
- **`AT-11` (`PRPublisher` + merge webhook):** Passing in `tests/integration/test_m6_m8_m10_workflows.py` (mocked GitHub).
- **`AT-14` (`SIGKILL` recovery):** Passing in unit/integration (`InMemoryOmegaWorkflowClient`) **AND live-verified** against real `omega serve` + PostgreSQL 16 (`PGID` kill, `step1_repeated=False`).
- **`AT-17` (epoch dedupe):** Passing in `tests/integration/test_m6_m8_m10_workflows.py`.
- **`AT-18` (`>= 6h` unattended soak):** **Not executed yet** (only short smoke entries in `runs/night-shift.log`, `158` lines).

### Milestones (`M1`–`M10`)
- **`M1` Foundation:** Implemented & Live-Verified (`caretaker-redis` stopped/port conflict).
- **`M2` Auth & RBAC:** Implemented & Live-Verified on PG 16.
- **`M3` GitHub & Security:** Implemented & Mock-Verified; Live JWT OK, `installations=0`.
- **`M4` Recon & Sandbox:** Implemented & Live-Verified (`caretaker-sandbox-java` hardened); `egress-proxy` container not started yet.
- **`M5` Analysis & Prioritization:** Implemented & Mock-Verified; blocked on **Gemini model `404` + schema crash** and **stale sibling repo cache**.
- **`M6` Governance, Omega Runtime & Crash Recovery:** `LICENSE` + `ADR-009`–`016` + `0002` + **live `omega serve` + `SIGKILL` recovery VERIFIED**; SonarQube CI not yet run on GitHub (`git remote` empty).
- **`M7` Supervised Tirion & Verification:** Code complete & mock-verified; **blocked on `caretaker-sandbox-tirion:latest` rebuild + `TIRION_SANDBOX_NETWORK` config**.
- **`M8` PR Delivery & Missing APIs:** Code complete & mock-verified (all 35 OpenAPI paths registered); live PR untested (`installations=0`).
- **`M9` Web Dashboard (`apps/web`):** Compiles & builds (`tsc` + `vite build`); UX gaps remain (see §6).
- **`M10` Night Shift 6h Soak, Evals & Demo:** Scheduler/Morning Report/evals implemented; **6h soak, demo video, and `saas-subscription-billing-backend` pin alignment pending**.

---

## 6. What Fails / Is Missing (Prioritized Critical → Low)

### Critical
1. **Live Gemini Gateway Broken on Configured Model & Real Schemas** (`packages/domain/config.py:57`, `.env`, `.env.example:24`, `packages/agent_orchestrator/gemini_gateway.py:74-85,131`, `agent-assets/schemas/finding_enrichment_v1.schema.json:5,38,42`, `packages/remediation/planner.py:21`):
   - `gemini-2.5-flash` returns HTTP `404 NOT_FOUND` (`use models/gemini-3.5-flash-lite`).
   - Passing raw JSON Schema containing `"additionalProperties": false` (HTTP `400 INVALID_ARGUMENT`) and `"type": ["string", "null"]` (`AttributeError: 'list' object has no attribute 'upper'`) crashes `google-genai`.
   - `except (OSError, RuntimeError, ValueError)` in `gemini_gateway.py:131` does **not** catch `ClientError` or `AttributeError`, letting raw SDK exceptions escape.
2. **`caretaker-sandbox-tirion:latest` Image Missing `/usr/local/bin/tirion` & `TIRION_SANDBOX_NETWORK` Unset** (`infrastructure/docker/sandbox-tirion.Dockerfile`, `.env`, `packages/domain/config.py:101`):
   - Built image (`184MB`, `2026-12-18 12:00:43`) has no `tirion` binary; must be rebuilt from the updated Dockerfile.
   - `TIRION_SANDBOX_NETWORK` is unset in `.env` (`None`), so `TirionDockerAdapter` will fail closed with `PolicyBlockedError` once `TIRION_ENABLED=true`.
3. **Core Compose Services Not Running & Redis Port Collision** (`docker-compose.yml`):
   - `caretaker-redis` is `Created` (stopped); port `6379` is held by unrelated `inventory_redis_dev`.
   - `caretaker-egress-proxy`, `caretaker-omega-runtime`, and `caretaker_checkout_internal` network do not exist yet.

### High
4. **3 Pytest Failures Against Updated Sibling Repo** (`tests/unit/test_java_recon.py:145`, `tests/integration/test_eval_saas_billing_sandbox.py:64,145`):
   - `saas-subscription-billing-backend` moved from `7237fa2` to `4eaaf52`; tests fail on `'Spring Actuator'`, missing `JAVA_STRUCT:UNUSED_PRIVATE_METHOD`, and offline Maven build missing newer deps (`spotbugs`/`pmd`/`checkstyle`/`jacoco` XMLs missing).
5. **External Onboarding Incomplete (GitHub App, SonarQube Cloud, Git Remote):**
   - `git remote -v` is empty (no GitHub remote for Caretaker repo / CI SonarQube action).
   - GitHub App `codebase-caretaker-dev-mukul` has `0` installations and subscribes to `['pull_request', 'push']` (missing `installation` and `installation_repositories` events documented in `SECURITY.md §3`).
   - SonarQube Cloud project `MUKULBUROL_saas-subscription-billing-backend` has `NONE` analysis; **no SonarQube project exists for `codebase-caretaker`** (`sonar-project.properties` also lacks `sonar.organization`).
6. **`night_shift_runner.py` Local Fallback & Omega Correlation Gaps** (`apps/worker/night_shift_runner.py:77-88`):
   - When `omega_enabled=False`, dispatched `ScanRun`s stay `QUEUED` and never execute.
   - When `omega_enabled=True`, returned `omega_thread_id` / `omega_run_id` are not saved onto `AgentRun`.
7. **Non-Interactive Default Node Is `v20.20.2`** (`/usr/bin/node`):
   - `nvm` default is `v22.22.3`, but shells/scripts that don't load `nvm` pick up `v20.20.2` (below Omega's `>= 22.18.0`).

### Medium
8. **Omega HITL Interrupts & Per-Retry Supersteps Not Native** (`apps/omega_runtime/workflows/remediation_workflow.mjs:78-106,170-190`):
   - `NEEDS_REVIEW` sets `halted: true` instead of calling Omega `workflowInterrupt()`, so `POST /agent-runs/{id}/approve` has no real Omega interrupt to resolve; bounded retries run inside a single `toolStep`.
   - `tirion_supervisor.mjs` creates a `SubagentSupervisor` object but calls `bridgeExecutor(...)` directly instead of `supervisor.run(...)`.
9. **`VerificationRunner` Always Emits `COVERAGE = UNAVAILABLE`** (`packages/verification/runner.py:400-407`): Does not parse JaCoCo XML delta during verification.
10. **`internal_sonar_triage` Is a DB Read Pass-Through** (`apps/api/routes/internal.py:112-131`): Does not invoke `SonarQubeClient` (Sonar issue ingestion happens in Step 1 inside `scan_service.py`).
11. **`MockLLMGateway` Returns `DIAGNOSIS` Schema for `task_type="PLAN"`** (`packages/agent_orchestrator/mock_llm.py:83-98`): Triggers fallback warning on mock remediation plans.
12. **Web Dashboard UX & Testing Gaps** (`apps/web`): No `lint` script or frontend tests; Onboarding Steps 1–2 require manual UUID/ID entry instead of calling `/github/installations/state` + repo picker; `RunsPage` has no 5s auto-polling; `DashboardPage` lacks coverage %, trend, and open-PR cards; `FindingsPage` lacks pagination controls.

### Low
13. **In-Memory Fallback for OAuth State JTI & `Idempotency-Key`** (`apps/api/routes/github.py`, `apps/api/idempotency.py`): Single-process only if Redis is unavailable.
14. **6-Hour Unattended Soak (`AT-18`) & Demo Video Not Executed Yet.**

---

## 7. Docs vs Code Mismatches

1. **`README.md` (line 7):** Claims `"83 passed, 3 skipped"` and `"Milestones M1–M10 Implemented & Locally Verified"` — actual pytest is **`87 passed, 3 failed, 0 skipped`** (`exit 1`), and live Gemini, Tirion image, and Compose stack are not yet working.
2. **`docs/api/API_SPECIFICATION.md`:** Still marks `GET/PATCH /findings/{id}`, `POST /findings/{id}/remediations`, `GET /remediations/{id}`, `POST /agent-runs/{id}/cancel`, and `POST /agent-runs/{id}/approve` as `[Planned M8]` even though all are implemented and registered in FastAPI; omits `GET /api/v1/agent-runs`, `GET /api/v1/workspaces/{workspace_id}/morning-report`, and all 9 `/api/v1/internal/*` routes.
3. **`docs/implementation/COMPLETION_REPORT.md` §7 & `IMPLEMENTATION_BACKLOG.md`:** Still mark `M6`–`M10` as `Planned`, conflicting with `README.md` and actual code in `apps/omega_runtime`, `packages/remediation`, `packages/verification`, `apps/web`, and `apps/worker/night_shift_runner.py`.
4. **`docs/engineering/ENGINEERING_GUIDE.md` (lines 94, 97):** Lists `OMEGA_SERVER_URL` and `SONAR_PROJECT_KEY`, whereas `.env.example` and `packages/domain/config.py` use `OMEGA_SERVE_URL` and `SONAR_ORGANIZATION`.
5. **`docs/decisions/ADR-009`–`ADR-016`:** Metadata headers say `Status: Accepted (Approved by Product Owner 2026-12-18)`, while bodies still contain `## Proposed Decision` / `## Decision (Proposed for Approval)` headings (`ADR-010:38` also still labels `OD-18` `(Unresolved)`).
6. **`docs/security/SECURITY.md` §3 vs Live GitHub App:** Docs specify webhook events `pull_request`, `installation`, `installation_repositories`; live App `codebase-caretaker-dev-mukul` has `['pull_request', 'push']`.
7. **`docs/decisions/ADR-011` / `LLD.md` §2 vs `remediation_workflow.mjs`:** Docs describe conditional Omega graph retry edges (`VERIFYING -> RECOVERING -> EDITING`) and Omega `requireApproval` interrupts; code uses a single-step `while` loop and `halted: true`.
8. **`pyproject.toml` / `OPEN_DECISIONS.md` vs `.venv`:** Docs pin `omega-client==1.5.0`; `pyproject.toml` allows `>=1.5.0,<2.0.0` and `.venv` has `omega-client 1.6.0`.
9. **`docs/database/DATABASE_SCHEMA.md` & `sonar-project.properties`:** `sonar-project.properties` omits `sonar.organization` required by SonarQube Cloud CLI/CI.

---

## 8. Exact Top 5 Actions To Fix Before Launch/Demo

1. **Fix `GeminiLLMGateway` & default model (`gemini-2.5-flash` → `gemini-3.5-flash-lite`):**
   - Update `GEMINI_MODEL` in `.env`, `.env.example`, and `packages/domain/config.py:57` to `gemini-3.5-flash-lite`.
   - Strip `additionalProperties` and convert `"type": ["string", "null"]` → `{"type": "string", "nullable": true}` before calling `google-genai` `response_schema` in `packages/agent_orchestrator/gemini_gateway.py` (keep full strict Pydantic/JSON Schema validation locally after parsing!).
   - Catch `ClientError` / `Exception` cleanly in `gemini_gateway.py:131` so structured `CaretakerError` is always returned.
2. **Rebuild `caretaker-sandbox-tirion:latest` & configure internal network:**
   - Run `docker build -f infrastructure/docker/sandbox-tirion.Dockerfile -t caretaker-sandbox-tirion:latest infrastructure/docker` and verify `/usr/local/bin/tirion --version` succeeds inside the image.
   - Set `TIRION_SANDBOX_NETWORK=caretaker_checkout_internal` (or dedicated `Internal=True` `caretaker_tirion_internal` network wired in `docker-compose.yml`) and test one real bounded Tirion run.
3. **Resolve Redis port conflict & bring up the full Compose stack:**
   - Stop `inventory_redis_dev` (or remap `caretaker-redis` port) and run `docker compose up -d postgres redis egress-proxy omega-runtime`, verifying `caretaker-redis`, `caretaker-egress-proxy`, `caretaker-omega-runtime`, and `caretaker_checkout_internal` (`Internal=True`) are all healthy.
4. **Fix the 3 pytest failures cleanly (pin sample repo commit or refresh fixtures & Maven cache):**
   - Update `tests/unit/test_java_recon.py` and `tests/integration/test_eval_saas_billing_sandbox.py` to either checkout/snapshot commit `7237fa2` in a temp worktree or update expected frameworks/structural rules and warm the `caretaker-sandbox-java:latest` offline Maven cache for `4eaaf52`. Re-run `.venv/bin/pytest tests -v` to achieve `90/90` green (`exit 0`).
5. **Complete External Onboarding & Doc Alignment before the 6h Soak:**
   - Push Caretaker repo to GitHub (`git remote add origin ...`), add `sonar.organization` to `sonar-project.properties`, connect Caretaker's own SonarQube Cloud project so CI `main` passes an unweakened Quality Gate, and run one analysis on `MUKULBUROL_saas-subscription-billing-backend`.
   - Install `codebase-caretaker-dev-mukul` on your test repo and add `installation` + `installation_repositories` webhook events.
   - Update `README.md`, `API_SPECIFICATION.md`, `ENGINEERING_GUIDE.md`, `COMPLETION_REPORT.md`, and `ADR-009`–`016` headings, then run the `>= 6h` unattended Night Shift soak (`AT-18`) and record the `<= 3 min` demo video.

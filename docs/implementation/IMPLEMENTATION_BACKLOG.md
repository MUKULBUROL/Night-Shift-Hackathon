# Implementation Backlog: Codebase Caretaker (M1–M10 Reconciled)

**Status:** Post-M5 Reconciled Backlog (`M1`–`M5` implemented & verified; `M6`–`M10` migration plan integrating Omega, Tirion, SonarQube, Remediation, PR Delivery, Web UI & Night Shift Soak — see [POST_M5_ALIGNMENT_AUDIT.md](POST_M5_ALIGNMENT_AUDIT.md))  
**Stack:** `Python 3.12 + FastAPI + PostgreSQL 16 + Redis/ARQ` | `Node >=22.18 + Omega Runtime (PROPOSED M6)` | `Tirion CLI Worker (PROPOSED M7)` | `SonarQube Cloud (PROPOSED M6–M7)` | `Hardened Docker Sandbox` | `React + Vite + TypeScript`

---

## Backlog Rules
- **M1–M5** reflect verified implemented work (plus M5 idempotency/gap fixes tracked cleanly in M6).
- Execute **M6 → M10** in dependency order **after** `PROPOSED` ADRs (`ADR-009`–`ADR-016`) and `P0` decisions (`OD-14`–`OD-17`) are approved.
- Every task referencing an Acceptance Test (`AT-01`–`AT-18`) is incomplete until that automated test passes.
- Never bypass `Owns` / `Must Not Own` boundaries ([HLD §4](../architecture/HLD.md)).

---

## Completed Baseline: Milestones M1–M5 (Verified 2026-12-18)

| Milestone | Implemented Modules | Verified Evidence |
| --- | --- | --- |
| **M1 — Foundation** | `apps/api`, `apps/worker`, `packages/domain/config.py`, `logging.py`, `errors.py`, `0001_initial_schema.py` | `alembic current` at head (20 tables); `test_config_and_logging.py`, `test_health_and_db.py`, `test_worker_noop.py` pass. |
| **M2 — Auth & RBAC** | `packages/domain/identity.py`, `audit.py`, `apps/api/deps.py`, `routes/auth.py`, `workspaces.py` | `AT-01` passes (`test_at01_workspace_isolation.py`, `test_schemas_and_auth.py`). |
| **M3 — GitHub & Security** | `packages/github_integration/*`, `apps/api/routes/github.py`, `repositories.py` | `AT-02`, `AT-03` pass (`test_at02_at03_webhooks.py`, `test_github_and_repo_api.py`, `test_phase1_security_fixes.py`). |
| **M4 — Recon & Sandbox** | `packages/analysis_engine/java_recon.py`, `packages/sandbox_adapter/*`, `infrastructure/docker/` | `AT-04`, `AT-05`, `AT-06`, `AT-13` pass (`test_sandbox_adapter.py`, `test_at04_at05_at06_at13_sandbox.py`, live Docker test). |
| **M5 — Analysis & Prioritization** | `packages/analysis_engine/analyzers/*`, `packages/agent_orchestrator/{enrichment,gemini_gateway,mock_llm,scrubber,validation}.py`, `packages/domain/{prioritization,scan_service}.py`, `apps/api/routes/scans.py` | `69/69` pytest passing (including live offline Docker scan on `saas-subscription-billing-backend`), `ruff` & `mypy` (66 files) clean. |

---

## Milestone M6 — Governance, Omega Runtime & Crash-Safe State Alignment

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M6-01** | Approve `ADR-009`–`016` & `OD-14`–`017`; add OSI `LICENSE` at repo root; upgrade runtime Node.js to `>= 22.18.0`; commit M1–M5 baseline cleanly without secrets. | Repo root, `docs/decisions/` | Post-M5 Audit | `LICENSE` present; `node -v >= 22.18.0`; zero committed secrets. |
| **M6-02** | Connect public GitHub repository to **SonarQube Cloud** (`sonar-project.properties` + GitHub Actions CI integration) keeping default Quality Gate unweakened. | `.github/workflows/`, `sonar-project.properties` | `M6-01` | `main` branch passes SonarQube Cloud Quality Gate. |
| **M6-03** | Create Alembic `0002` migration (`agent_runs.omega_thread_id`/`omega_run_id`, `UNIQUE (finding_id, scan_run_id)` on `finding_occurrences`, `usage_records.idempotency_key`, `repository_settings.sonar_project_key`), add `SONAR_QUALITY_GATE` enum, extend `FORBIDDEN_SANDBOX_ENV_KEYS`, and fix `_persist_findings` crash-retry idempotency in `scan_service.py`. | `packages/domain`, `packages/sandbox_adapter` | `M6-01` | `alembic upgrade head` succeeds; duplicate `FindingOccurrence` & `UsageRecord` impossible on scan resume (`AT-17`). |
| **M6-04** | Stand up `apps/omega_runtime` (Node `>= 22.18.0`, stock `omega serve --run-store-url` managing `omega_studio.*`), `packages/agent_orchestrator` `omega-client` bridge, and authenticated Control-Plane internal bridge (zero Docker socket in Omega; propagating kill switch & `409` lease-aware recovery). | `apps/omega_runtime`, `packages/agent_orchestrator`, `apps/worker` | `M6-03` | Scan workflow runs via Omega + `omega-client` and passes **`AT-14` pull-the-plug `SIGKILL` recovery test** with 0 duplicate findings. |
| **M6-05** | Integrate SonarQube issue ingestion (`search_sonar_issues_in_projects` via MCP/REST) into Omega scan/triage workflow alongside M5 Java analyzers. | `apps/omega_runtime`, `packages/analysis_engine` | `M6-02`, `M6-04` | Omega triage agent consumes both deterministic Java findings and SonarQube Cloud issues. |

---

## Milestone M7 — Supervised Tirion Remediation & Deterministic Verification

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M7-01** | Build `caretaker-sandbox-tirion` container (`OD-14`) with non-root UID, `cap_drop=ALL`, disabled telemetry/traces, LLM-only egress proxy, and Omega `SubagentSupervisor` wrapper (`inheritEnv: false`, `tirion --prompt ... --format result-json`). | `infrastructure/docker`, `apps/omega_runtime`, `packages/sandbox_adapter` | `M6-04` | **`AT-15` passes:** Tirion cannot read Control-Plane `.env`/`.pem`; `result-json` usage recorded in `usage_records`. |
| **M7-02** | Implement `PolicyEvaluator` & `RemediationPlan` schema validator (`packages/remediation`) + Omega Planner–Solver–Verifier workflow with `requireApproval` HITL interrupts for `HIGH` risk / `NEEDS_REVIEW`. | `packages/remediation`, `apps/omega_runtime`, `packages/domain` | `M7-01` | **`AT-07` passes:** plans touching excluded/migration paths or widening `allowed_paths` are blocked (`POLICY_BLOCKED`). |
| **M7-03** | Implement `VerificationRunner` (`packages/verification`) running `DIFF_POLICY`, `SECRET_SCAN`, offline `STATIC_ANALYSIS`, `TARGETED_TESTS`, `SUITE_TESTS`, `BUILD`, `COVERAGE`, `PLAN_DRIFT` in `--network=none` `DockerSandboxAdapter`, plus **`SONAR_QUALITY_GATE`**, and Omega bounded `RECOVERING` (`<= 2` retries). | `packages/verification`, `apps/omega_runtime` | `M7-02` | **`AT-09`, `AT-10`, `AT-12`, `AT-16` pass:** failing tests or failed SonarQube Quality Gate block promotion; retries stop strictly at `2`. |

---

## Milestone M8 — GitHub PR Delivery & Missing Product APIs

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M8-01** | Implement `PRPublisher` (`packages/github_integration`): pre-flight check (`verification == PASSED` + `SONAR_QUALITY_GATE == PASSED`), default-branch block, idempotent `caretaker/{id}-{slug}` branch push, evidence-backed PR body, `pull_requests` persistence, and `pull_request` merge/close webhook sync. | `packages/github_integration`, `apps/api` | `M7-03` | **`AT-08` & `AT-11` pass:** verified Tirion fix opens PR on `saas-subscription-billing-backend`; default-branch write blocked; merge marks finding `FIXED`. |
| **M8-02** | Implement missing REST endpoints (`GET/PATCH /findings/{id}`, `POST /findings/{id}/remediations`, `GET /remediations/{id}`, `POST /agent-runs/{id}/cancel`, `POST /agent-runs/{id}/approve`) and HTTP `Idempotency-Key` support. | `apps/api/routes` | `M7-03`, `M8-01` | API endpoints match [API_SPECIFICATION.md](../api/API_SPECIFICATION.md) with `AT-01` workspace checks. |

---

## Milestone M9 — Web Dashboard (`apps/web`)

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M9-01** | Build authenticated React + Vite + TypeScript app shell, 4-step Guided Onboarding Wizard, Repository Health Overview, Findings & Triage drawer, Live Omega Run Timeline + HITL Approve/Cancel, Remediation & SonarQube Evidence View, Settings & Audit Log. | `apps/web` | `M8-02` | All UI states (`Loading/Empty/Error/Partial/Success`) implemented; `web-design-guidelines` accessibility audit passed. |

---

## Milestone M10 — Night Shift 6-Hour Soak, Evals & Hackathon Submission

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M10-01** | Wire ARQ epoch-deduplicated scheduler (`OD-18`) for `RepositorySettings.scan_schedule_cron` dispatching via `omega-client`, timestamped `runs/night-shift.log` writer, and structured **Morning Report** generator. | `apps/worker`, `apps/omega_runtime`, `packages/domain` | `M8-01` | Duplicate scheduler ticks never double-queue an epoch (`AT-17`); Morning Report summarizes wins, failures & PRs awaiting review. |
| **M10-02** | Calibrate `OD-08`/`OD-09` limits & health score against `evals/` (`saas-subscription-billing-backend`, including intentional abstention cases) and run Omega CI release gate (`54-ci-release-gate`) + full `AT-01`–`AT-18` suite. | `evals/`, `tests/security`, `.github/workflows` | `M10-01` | 18/18 acceptance tests pass; abstention cases transition to `NEEDS_REVIEW`; SonarQube Quality Gate green on `main`. |
| **M10-03** | Execute **>= 6-hour unattended Night Shift run** (`AT-18`), record **<= 3-minute demo video** (Tirion + Omega + SonarQube + pull-the-plug test + Morning Report), verify 0 secrets in public repo, and submit feedback form. | `runs/`, `tests/e2e`, `README.md` | `M9-01`, `M10-02` | `>= 6h` log saved; live pull-the-plug recovery demonstrated cleanly; submission checklist 100% complete. |

---

*(Historical Reference: The original Phase 0 `M0`–`M7` backlog was reconciled into `M1`–`M10` above during the 2026-12-18 Post-M5 Alignment Audit.)*

# Implementation Backlog: Codebase Caretaker (M0–M7)

**Status:** Phase 0 Planning Deliverable (Derived directly from `PRD`, `HLD`, `LLD`, `DATABASE_SCHEMA`, `API_SPECIFICATION`, `SECURITY`, and `AI_AGENT_ARCHITECTURE`)  
**Locked Stack:** `Python 3.12 + FastAPI + PostgreSQL + Redis/ARQ` | `React + Vite + TypeScript` | `Hardened Docker Sandbox` | `Gemini API`

---

## Backlog Rules
- Execute milestones in order (`M0` → `M7`); keep the system runnable and testable after each milestone.
- Every task referencing an Acceptance Test (`AT-01`–`AT-13`) is incomplete until that automated test passes.
- Never bypass `Owns` / `Must Not Own` boundaries ([HLD §4](../architecture/HLD.md)).

---

## Milestone M0 — Foundation & Control Plane Skeleton

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M0-01** | Set up Python `3.12` virtual environment, FastAPI app factory, `pydantic-settings` config, structured JSON logger with `request_id` correlation & secret redaction filter. | `apps/api`, `apps/worker` | Phase 0 | `GET /api/v1/health` returns `200`; `ruff` and `pytest` run in CI. |
| **M0-02** | Configure Alembic + SQLAlchemy 2.0 models and initial DDL migrations for all core tables (`workspaces`, `users`, `memberships`, `github_installations`, `repositories`, `autonomy_policies`, `scan_runs`, `findings`, `agent_runs`, `remediations`, `verification_runs`, `pull_requests`, `audit_events`, `usage_records`). | `packages/domain` | `M0-01` | `alembic upgrade head` applies cleanly on PostgreSQL 16; unique indexes verified. |
| **M0-03** | Implement `identity` authentication (session/JWT), workspace RBAC (`ADMIN`/`MEMBER`/`VIEWER`), and mandatory server-side `workspace_id` dependency guard. | `packages/domain`, `apps/api` | `M0-02` | **`AT-01` passes:** cross-workspace reads/mutations denied (`403`/`404`). |
| **M0-04** | Configure Redis + ARQ worker skeleton, job envelope with `traceparent`/`request_id`, and `audit_events` writer service. | `apps/worker`, `packages/domain` | `M0-02` | Enqueueing a no-op job persists state and emits structured log + `audit_event`. |
| **M0-05** | Set up GitHub Actions CI workflow (lint, typecheck, unit tests, migration smoke test) and React + Vite TypeScript app shell. | `.github/workflows`, `apps/web` | `M0-01` | CI green on push; Vite dev server & build succeed. |

---

## Milestone M1 — GitHub App Integration & Webhooks

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M1-01** | Implement GitHub App JWT signer + short-lived scoped installation access token minter (`contents:read` vs. `contents:write, pull_requests:write` split). | `packages/github_integration` | `M0-01` | Token minting unit-tested with mocked GitHub API; verified against live test App (`OD-07`). |
| **M1-02** | Implement `POST /api/v1/github/installations/callback`, `GET /api/v1/repositories`, and `POST /api/v1/repositories` (explicit repo selection + `llm_consent_granted` validation). | `apps/api`, `packages/github_integration` | `M0-03`, `M1-01` | Only selected repos become `selected = true`; callback state verified (`FR-01`, `FR-02`). |
| **M1-03** | Implement `GET/PATCH /api/v1/repositories/{id}/settings` with optimistic locking (`version`), `autonomy_policies`, and `exclusion_rules`. | `apps/api`, `packages/domain` | `M1-02` | Stale `version` returns `409 CONFLICT`; onboarding gate enforced (`FR-03`). |
| **M1-04** | Implement `POST /api/v1/webhooks/github` with constant-time `X-Hub-Signature-256` verification and `webhook_deliveries` deduplication on `X-GitHub-Delivery`. | `apps/api`, `packages/github_integration` | `M0-02`, `M0-04` | **`AT-02` & `AT-03` pass:** invalid signature returns `401`; duplicate delivery spawns 0 duplicate jobs. |

---

## Milestone M2 — Hardened Sandbox & Baseline Analysis Pipeline

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M2-01** | Build `SandboxAdapter` (Docker SDK) enforcing non-root UID, `cap_drop=ALL`, read-only rootfs, no Docker socket, CPU/RAM/PID/TTL limits, egress isolation, and guaranteed cleanup. | `packages/sandbox_adapter`, `infrastructure/docker` | `M0-04` | **`AT-05`, `AT-06`, `AT-13` pass:** sandbox cannot read host secrets and destroys on error/timeout. |
| **M2-02** | Implement pinned `commit_sha` shallow git checkout using temporary read-only token, scrubbing git credentials prior to build/analysis. | `packages/sandbox_adapter` | `M1-01`, `M2-01` | **`AT-04` passes:** exact 40-char SHA checked out; token scrubbed from container before build steps. |
| **M2-03** | Run Java static analyzer POC (`OD-06`: SpotBugs/PMD/Checkstyle + JaCoCo + Maven detector) on `saas-subscription-billing-backend` inside sandbox. | `packages/analysis_engine` | `M2-02` | Deterministic `AnalyzerAdapter` produces normalized quality/reliability/testing findings (`FR-05`–`FR-07`). |
| **M2-04** | Implement finding deduplication (`fingerprint`), transparent `priority_score` formula, and `POST /api/v1/repositories/{id}/scans` + `GET /api/v1/scans/{id}` + `GET /api/v1/repositories/{id}/findings`. | `packages/domain`, `apps/api`, `apps/worker` | `M2-03` | Manual scan runs end-to-end on sample repo and stores ranked findings + baseline health summary. |

---

## Milestone M3 — Web Dashboard & Guided UX

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M3-01** | Build authenticated workspace shell, navigation, and **4-step Guided Onboarding Wizard** (GitHub connect → repo select → policy/exclusions/consent → start baseline scan). | `apps/web` | `M1-03`, `M2-04` | User completes guided onboarding without manual DB edits; all error/empty states handled. |
| **M3-02** | Build **Repository Health Overview** (KPI cards, category/severity counts, coverage indicator, trend delta with comparability badge, top recommended actions). | `apps/web` | `M3-01` | Displays health metrics clearly with Loading/Empty/Partial/Error states. |
| **M3-03** | Build **Findings List & Detail Drawer** (filters, confidence buckets, transparent priority breakdown, exclusion & false-positive actions) and **Settings / Audit Log** pages. | `apps/web` | `M3-01` | `PATCH /api/v1/findings/{id}` updates exclusions/status; keyboard nav & non-color status badges verified. |
| **M3-04** | Build **Live Agent Run Timeline** (`QUEUED`..`COMPLETED` stepper + Cancel action) and **Remediation / PR Evidence View**. | `apps/web` | `M3-01` | Live polling updates run timeline cleanly; runs `web-design-guidelines` accessibility audit. |

---

## Milestone M4 — Hybrid Agent Orchestration & Constrained Remediation

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M4-01** | Build `LLMGateway` (Gemini API adapter, prompt loader from `agent-assets/prompts/`, secret scrubber, strict JSON Schema validator, `usage_records` metering, token cap). | `packages/agent_orchestrator` | `M0-04` | Invalid model JSON triggers bounded schema retry & safe failure; zero secrets sent externally. |
| **M4-02** | Implement `OrchestratorService` persisted state machine (`QUEUED` → `COMPLETED`/`FAILED`/`CANCELLED`/`NEEDS_REVIEW`) with worker lease recovery and kill-switch support. | `packages/agent_orchestrator`, `apps/worker` | `M0-04`, `M2-01` | Worker restart recovers or fails orphaned jobs cleanly; `POST /kill-switch` halts active runs. |
| **M4-03** | Implement `Planning` & `PolicyEvaluator` (`remediation-policy` contract: risk tiers, `allowed_paths`, `exclusion_rules`, `NEEDS_REVIEW` escalation). | `packages/remediation`, `packages/domain` | `M4-01`, `M4-02` | **`AT-07` passes:** plans touching excluded/migration paths are blocked (`POLICY_BLOCKED` / `NEEDS_REVIEW`). |
| **M4-04** | Implement constrained `PatchApplicator` + `POST /api/v1/findings/{id}/remediations` applying diffs strictly inside sandbox `allowed_paths`. | `packages/remediation`, `apps/api` | `M4-03` | Seeded reliability & test-gap issues in sample repo can be planned and patched inside sandbox. |

---

## Milestone M5 — Deterministic Verification & Bounded Recovery

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M5-01** | Implement `VerificationRunner` (`DIFF_POLICY`, `SECRET_SCAN`, `STATIC_ANALYSIS`, `TARGETED_TESTS`, `SUITE_TESTS`, `BUILD`, `COVERAGE`, `PLAN_DRIFT`) persisting `verification_checks`. | `packages/verification` | `M4-04` | **`AT-09` & `AT-12` pass:** failing or missing tests never return `PASSED`; raw redacted logs saved. |
| **M5-02** | Implement `RECOVERING` bounded repair loop (`max_recovery_retries = 2`) passing redacted failure output back to remediation without widening `allowed_paths`. | `packages/agent_orchestrator` | `M5-01` | **`AT-10` passes:** recovery stops strictly at `retry_count == 2`; policy/auth errors never retry. |

---

## Milestone M6 — GitHub PR Publication & Lifecycle Sync

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M6-01** | Implement `PRPublisher` (verifies `verification_run == PASSED`, blocks `default_branch`, mints short-lived write token, pushes `caretaker/{id}-{slug}`, opens PR with evidence template). | `packages/github_integration`, `apps/worker` | `M5-01`, `M1-01` | **`AT-08` & `AT-11` pass:** verified fix opens PR on sample repo; default branch write blocked. |
| **M6-02** | Handle incoming GitHub `pull_request` (`closed`, `merged`) webhooks to sync `pull_requests.state` and `findings.status = FIXED` and compute health delta. | `packages/github_integration`, `packages/domain` | `M1-04`, `M6-01` | Merging Caretaker PR updates dashboard status and triggers optional post-merge comparison scan. |

---

## Milestone M7 — Security Hardening, Evals & Demo Readiness

| ID | Task | Module(s) | Dependencies | Acceptance / Exit Criteria |
| --- | --- | --- | --- | --- |
| **M7-01** | Run full security acceptance suite (`AT-01`–`AT-13`), prompt-injection tests, and secret-redaction tests in CI. | `tests/security` | `M6-01` | 13/13 critical acceptance tests pass with 0 security regressions. |
| **M7-02** | Calibrate `OD-08` numeric limits and `OD-09` health score/confidence buckets against `evals/` benchmark cases (including intentional abstention cases). | `evals/` | `M6-02` | Benchmark precision, verified rate, and abstention accuracy documented; `OD-08`/`OD-09` closed. |
| **M7-03** | Verify repeatable end-to-end hackathon demo script on `saas-subscription-billing-backend` (happy-path verified PR + safe `NEEDS_REVIEW` / `FAILED` stop case). | `tests/e2e`, `docs/` | `M7-01`, `M7-02` | Full live demo completes cleanly with 0 manual DB interventions. |

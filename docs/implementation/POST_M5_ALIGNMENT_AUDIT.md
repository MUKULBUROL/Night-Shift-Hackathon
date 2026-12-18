# Post-M5 Architecture & Documentation Alignment Audit

**Audit Date:** 2026-12-18  
**Role:** Principal Software Architect, Technical Documentation Auditor & Engineering Governance Lead  
**Scope:** Post-M5 Baseline Verification, WeMakeDevs Night Shift Compliance Audit, Target Architecture Alignment (`Omega` + `Tirion` + `SonarQube`), Documentation Reconciliation & Antigravity Skill Alignment  
**Change Boundary:** Documentation, ADRs, Audit & Skill Contracts only — **zero** application source, database migration, API contract, or test code modified.

---

## 1. Executive Summary

Codebase Caretaker has completed a strong, test-verified **M1–M5 Python backend foundation** (`66` type-checked files under `apps/` and `packages/`, `69/69` pytest cases passing including live PostgreSQL 16 and live offline Docker Java sandbox analysis against `saas-subscription-billing-backend`, `ruff` clean, `0` orphaned containers). However, comparing the repository against the **WeMakeDevs Night Shift Hackathon** constraints (reviewed **2026-12-18**) reveals significant architectural and operational gaps:

1. **Mandatory Stack Integration Gap:** The project currently has **no Omega runtime**, **no Tirion coding-agent integration**, and **no SonarQube Cloud quality-gate integration** (`sonar-project.properties`, CI scanner, or MCP/API gate).
2. **Unimplemented Downstream Pipeline:** `packages/remediation` and `packages/verification` are 1-line stubs; `packages/agent_orchestrator` implements `LLMGateway` finding enrichment (`M5`), not a full orchestration state machine, patcher, verifier, or `PRPublisher`; `apps/web` contains only `package.json`.
3. **Crash Recovery & Idempotency Gaps:** `apps/worker/main.py` runs `execute_scan_run` monolithically without mid-scan checkpoints, `worker_lease_expires_at` is unimplemented, and `_persist_findings` in `packages/domain/scan_service.py` lacks an idempotency guard on `FindingOccurrence` insertion if a scan resumes mid-flight.
4. **Environment & Compliance Blockers:** No `LICENSE` file exists in the repository root (mandatory for Night Shift), WSL `node -v` is `v20.20.2` (Omega requires `>= 22.18.0`), and `docs/implementation/COMPLETION_REPORT.md` still contains contradictory Phase 0 statements claiming no code or skills exist.

This audit resolves these conflicts without discarding working M1–M5 infrastructure by proposing a **FastAPI Control Plane + Omega TypeScript Agent Runtime (`omega-client`) + Supervised Tirion Sandbox Worker + SonarQube Quality Gate** target architecture ([ADR-009](../decisions/ADR-009-omega-execution-ownership.md) through [ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md), all marked `PROPOSED` pending user approval).

---

## 2. Phase 0 — Verified Repository Baseline

### 2.1 Git & Filesystem State (Observed 2026-12-18)
- **Branch:** `main`
- **HEAD Commit:** `6daf507` — `Phase 1: add benchmark eval catalog for saas-subscription-billing-backend` (preceded by `c927c4e` — `Phase 0: docs, ADRs, Antigravity skills, dev env, and backlog`).
- **Uncommitted Working Tree:** All M1–M5 backend code, Alembic migration (`0001_initial_schema.py`), CI workflow (`.github/workflows/ci.yml`), Docker egress proxy (`infrastructure/docker/egress-proxy/`), agent prompt/schema assets (`agent-assets/`), and `69` tests exist as untracked/modified working-tree files on top of `6daf507` (10 modified tracked files including `.env.example`, `.gitignore`, `README.md`, `docker-compose.yml`, `docs/README.md`, `docs/api/API_SPECIFICATION.md`, `docs/engineering/ENGINEERING_GUIDE.md`, `docs/implementation/COMPLETION_REPORT.md`, `infrastructure/docker/sandbox-java.Dockerfile`, `pyproject.toml`). **All uncommitted work was preserved untouched.**
- **Missing Compliance File:** No `LICENSE` file exists at repository root.
- **Runtime Toolchain Check (WSL):** Python `3.12.3` (`.venv`), Node.js `v20.20.2` (below Omega's `>= 22.18.0` requirement), `npm 10.8.2`; `tirion`, `omega`, and `sonar-scanner` are not installed.

### 2.2 Independent Verification of M1–M5 Claims

| Claim in Prior M5 Report | Independently Verified Result (2026-12-18) | Notes & Discrepancies |
| --- | --- | --- |
| `ruff` passes | **PASSED** (`ruff check apps packages tests` exit `0`) | Verified clean. |
| `mypy` passes on 67 files | **PASSED on 66 source files** (`mypy apps packages` exit `0`) | Prior report stated 67 files; actual count is **66**. |
| 69 pytest tests pass | **PASSED (`60` unit/security + `9` integration = `69/69`)** | Verified live PostgreSQL (`test_live_postgres_connectivity_when_running`) and live offline Docker Java scan (`test_live_offline_docker_sandbox_analyzes_sample_repo_end_to_end`) both executed and passed without skipping. |
| Alembic upgrade at head | **VERIFIED** (`alembic current` → `0001_initial_schema (head)`) | All 20 tables created. |
| Zero orphaned containers | **VERIFIED** (`docker ps -a --filter 'label=caretaker.managed=true'` empty) | Clean teardown confirmed. |
| Live Gemini API | **MOCKED IN TESTS** (`MockLLMGateway` / mocked `google-genai`) | Live Gemini SDK requires `GEMINI_API_KEY` at runtime. |

### 2.3 M1–M5 Milestone Audit (Actual Code vs. Documentation)

> **Milestone Numbering Discrepancy:** Phase 0 docs ([IMPLEMENTATION_GUIDE.md](IMPLEMENTATION_GUIDE.md), [IMPLEMENTATION_BACKLOG.md](IMPLEMENTATION_BACKLOG.md)) numbered milestones `M0`–`M7`, whereas M5 execution and [COMPLETION_REPORT.md](COMPLETION_REPORT.md) §7 numbered them `M1`–`M5` (with M6–M10 planned). Below is the verified actual implementation per the M1–M5 numbering used in the prompt:

| Milestone | Implemented & Verified | Incomplete / Missing / Needs Attention |
| --- | --- | --- |
| **M1 — Foundation** | FastAPI factory (`apps/api/main.py`), `Settings` (`packages/domain/config.py`), structured JSON logger + secret redaction (`packages/domain/logging.py`), correlation IDs, canonical `ErrorEnvelope`, SQLAlchemy 2.0 + Alembic `0001_initial_schema.py` (20 tables), ARQ worker skeleton (`apps/worker/main.py`). | `agent_runs.worker_lease_expires_at` exists in DB schema but no lease heartbeat or orphan-reclamation loop is implemented. |
| **M2 — Auth & RBAC** | Scrypt password hashing, HS256 JWT (`packages/domain/identity.py`), cookie/Bearer auth (`apps/api/deps.py`), workspace RBAC (`ADMIN`/`MEMBER`/`VIEWER`), `AT-01` cross-workspace denial tests (`test_at01_workspace_isolation.py`), audit trail & emergency kill switch (`apps/api/routes/workspaces.py`). | No user registration endpoint (`POST /auth/users`); workspace auth assumes pre-seeded or single-tenant bootstrap users. |
| **M3 — GitHub & Security** | App RS256 JWT + single-repo scoped token minter (`packages/github_integration/auth.py`, `client.py`), signed single-use callback state (`_claim_state_jti`), webhook HMAC-SHA256 + `webhook_deliveries` dedupe + installation suspend/revoke (`apps/api/routes/github.py`), SSRF host validation, `llm_consent_granted` check, repo settings optimistic locking (`version`). | `PRPublisher` (`createBranchAndPR`) is not implemented; `GitHubRepositoryProvider.create_pull_request` raises/is untested against live PR delivery; `Idempotency-Key` header documented in `API_SPECIFICATION.md` is not handled on `POST /repositories/{id}/scans`. |
| **M4 — Recon & Sandbox** | Safe path/tree reader (`packages/analysis_engine/reader.py`, `paths.py`), deterministic Java/Spring Boot/Maven/Gradle `JavaAnalyzerAdapter.build_profile` (`java_recon.py`), `DockerSandboxAdapter` (non-root `10001:10001`, `cap_drop=ALL`, `read_only=True`, `--network=none` + internal `egress-proxy`, TTL reaper), `sandbox-java.Dockerfile` offline Maven cache. | `DockerSandboxAdapter._records` and `_containers` live in-process memory (worker crash loses handle map, though Docker label `caretaker.managed=true` + `caretaker.expires_at` enables label-based reaping). |
| **M5 — Analysis & Prioritization** | Offline SpotBugs 4.8.6.4, PMD 3.25.0, Checkstyle 3.5.0, JaCoCo 0.8.12 + `JavaStructuralChecks`, XXE-safe XML parser, SHA-256 fingerprinting & cross-tool deduplication, `LLMGateway` (`GeminiLLMGateway`, `MockLLMGateway`, `scrubber.py`, `validation.py`, `enrichment.py`), deterministic 0–100 `priority_score`, scan/findings routes (`POST /repositories/{id}/scans`, `GET /scans/{id}`, `GET /scans/{id}/findings`, `GET /repositories/{id}/findings`), ARQ worker scan job. | `FindingOccurrence` insert in `_persist_findings` lacks `(finding_id, scan_run_id)` deduplication check/constraint for crash retries; `GET /findings/{id}`, `PATCH /findings/{id}`, `scan_schedule_cron` execution, `packages/remediation`, `packages/verification`, and `apps/web` UI are not implemented. |

---

## 3. Phase 1 — Official Night Shift Requirements & External Tool Research

**Official Sources Reviewed (2026-12-18):**
- Event Main: `https://www.wemakedevs.org/hackathons/nightshift`
- Rules: `https://www.wemakedevs.org/hackathons/nightshift/rules`
- Resources: `https://www.wemakedevs.org/hackathons/nightshift/resources`
- Schedule: `https://www.wemakedevs.org/hackathons/nightshift/schedule`
- Omega Repo & Docs: `https://github.com/future-agi/omega` (`README.md`, `ARCHITECTURE.md`, `quickstart.md`, `connect-from-python.md`, `resume-after-a-crash.md`, `save-checkpoints-to-your-own-store.md`, `schedule-a-nightly-agent.md`, `supervise-cli-coding-agents.md`), PyPI `omega-client` v1.5.0
- Tirion Repo & Docs: `https://github.com/tirioncode/tirion` (`README.md`), `https://www.tirioncode.com/docs/automation/`, `/docs/mcp/`, `/docs/providers/`
- SonarQube Docs: `https://docs.sonarsource.com/sonarqube-cloud/getting-started/github/`, `https://docs.sonarsource.com/sonarqube-mcp-server/`

### 3.1 Verified Hackathon Rules & Scorecard

- **Window:** Dec 17, 2026 (12:01 AM IST) – Dec 23, 2026 (11:59 PM IST).
- **Mandatory Requirements:**
  1. Built with **Tirion** (primary coding tool; list any other AI tools in `README.md`).
  2. Agents run on **Omega**.
  3. Public GitHub repository with an **open-source `LICENSE`**, `README.md` (explaining agents & how to run), and **zero committed secrets**.
  4. Connected to **SonarQube Cloud** with the **main branch passing the event's SonarQube quality gate** (never weaken or alter the gate).
  5. **>= 6-hour unattended agent run** during the hackathon, with timestamped logs (e.g., `runs/night-shift.log`).
  6. **Pull-the-plug test:** Interrupt the running agent mid-job (`SIGKILL` / close terminal), restart it, and prove it resumes from its last saved step without redoing finished work. (Judges re-run this test on top finalists.)
  7. **Demo video <= 3 minutes** showing Tirion, Omega agents running, and the pull-the-plug test (plus Morning Report bonus opportunity).
  8. **Timing Rule (Rule 2 — Governance Flag):** *"You can plan beforehand, but your code, agents and SonarQube project must be created during the hackathon."* Because M1–M5 code currently sits uncommitted on top of commit `6daf507` (dated within the Dec 17–18 hackathon window), the repository history, public repo creation, Tirion build sessions, and SonarQube Cloud setup must be kept clean and transparent for eligibility.
- **Verified Scorecard (100 points):**
  - Tirion & SonarQube: **25 pts** (Sonar)
  - Omega: **25 pts** (Future AGI)
  - Integration between tools (`Good` / `Better` / `Best` — **tie-breaker**): **20 pts** (Sonar & Future AGI)
  - Real-team trustworthiness ("Would a real team leave this running?"): **20 pts** (WeMakeDevs)
  - Demo video: **10 pts** (WeMakeDevs)

### 3.2 Technical Findings on Tirion, Omega, and SonarQube

1. **Tirion (`tirioncode/tirion`):**
   - Proprietary SonarSource preview binary (free in beta); public repo hosts signed release installers only (`install.sh` / `install.ps1`).
   - Supports headless automation: `tirion --prompt "..." --format result-json` (emits `final_text`, `outcome`, `session_id`, `usage`) or `--format jsonl`, `--resume <session_id>`, and automation exit codes (`0` ok, `1` failure, `2` malformed CLI, `75` retryable connection loss, `143` timeout/cancel).
   - Supports 31 model providers + local Ollama/LM Studio, MCP servers (`/config mcp-servers`), and built-in OS sandbox (`Best effort`, `Required`, `Off`, `tirion doctor --linux-sandbox`).
   - **Privacy Warning:** Telemetry is ON by default; session trace uploads ask at setup. Must explicitly disable (`[telemetry] enabled = false`, `[traces] uploads_enabled = false`) in sandboxed runs handling customer code.
2. **Omega (`future-agi/omega`):**
   - Core framework (`@future-agi/omega-core`, `@future-agi/omega-sdk`, `@future-agi/omega-memory` — **never** `@omega` scope on npm, `@omega/*` is internal workspace only) requires **Node.js >= 22.18.0**.
   - **Python Integration (`omega-client` v1.5.0 on PyPI):** Zero-dependency HTTP/SSE client calling a running TypeScript `omega serve` deployment (`threads`, `runs.wait`, `runs.join`, `runs.cancel`, `runs.stream` with `Last-Event-ID`, `idempotency_key`, and HITL `interrupts.list` / `interrupts.resolve`). Agents, workflows, and teams themselves are authored in TypeScript.
   - **Checkpoint Semantics:** `AgentWorkflowRunner` snapshots `after_superstep` via `onEvent` (`workflow.checkpointed`) and awaits `onEvent` before starting the next superstep. **Critical Limitation:** Any step (and sibling steps in the same superstep) in flight when `SIGKILL` arrives **re-executes on resume**, requiring explicit idempotency keys.
3. **SonarQube Cloud & MCP Server:**
   - Free for public GitHub projects; integrates via GitHub App / GitHub Actions for `main` branch and PR quality gates.
   - Official **SonarQube MCP Server** (`SONARQUBE_TOOLSETS="issues,quality-gates"`) exposes `get_project_quality_gate_status`, `list_quality_gates`, `search_sonar_issues_in_projects`, and `change_sonar_issue_status` for Omega/Tirion agent consumption.

### 3.3 Official Omega Cookbook Evaluation

| Cookbook Recipe | What It Demonstrates & Problem Solved | Reusable Concepts for Codebase Caretaker | Python Fit & Required Adaptations | What NOT to Copy Directly |
| --- | --- | --- | --- | --- |
| **39 · Crash-Safe Workflow** (`examples/cookbook/39-crash-safe-workflow`) + `save-checkpoints-to-your-own-store.md` | Sequential `AgentWorkflowRunner` saving `after_superstep` checkpoints via `onEvent`; killed with `SIGKILL` mid-step and resumed from disk without repeating prior supersteps. | One linear superstep per logical stage; awaiting checkpoint persistence before next superstep; mandatory idempotency keys & `annotations: { idempotent: true }` on in-flight external calls; `tools: []` strict allowlist on writer agents. | Runs via stock `omega serve --run-store-url` persisting `after_superstep` checkpoints into PostgreSQL `omega_studio.*`, triggered & resumed (`continue_run`) via `omega-client` from Python. | Do NOT store checkpoints only in ephemeral local files (`checkpoint.json`) or assume checkpointing gives exactly-once semantics without idempotency keys. |
| **41 · Nightly Scheduled Agent** (`examples/cookbook/41-nightly-scheduled-agent`) | `DurableRunController` + `DurableRunDueTaskScheduler` + `DurableRunWorker` (`recoverStaleAfterMs`) with deterministic epoch IDs (`scheduleId::taskId::epochId`) so duplicate/late cron ticks never double-queue. | Epoch-keyed scheduled scan deduplication for Night Shift 6-hour/nightly runs; stale worker lease recovery; `lastRunAt` advancement only on completion. | Because stock `omega serve --run-store-url` refuses `/studio/v1/crons` (`OD-18`), ARQ cron evaluates `scan_schedule_cron` with PostgreSQL epoch dedupe and dispatches via `omega-client` (`idempotency_key`). | Do NOT rely on `echo` CLI model, `/studio/v1/crons` with `--run-store-url`, or local `.omega/runs.sqlite` as a separate source of truth from PostgreSQL. |
| **45 · Triage Handoff Desk** (`examples/cookbook/45-triage-handoff-desk`) | `triage` agent routing to specialists via `omega_handoff` allowlist + `handoffPolicies: [{ requireApproval: true }]` blocking unapproved escalations (`metadata.handoffBlocked`). | Separating triage routing from deterministic approval enforcement; never letting an LLM auto-escalate into high-risk actions without human/policy sign-off. | Maps directly to Caretaker finding triage (`ELIGIBLE` vs `NEEDS_REVIEW`) + `omega_client` `interrupts.resolve(...)` for human-in-the-loop approval in the dashboard/API. | Do NOT use `omega_handoff` as the sole security boundary — `PolicyEvaluator` in Python/PostgreSQL remains deterministic authority. |
| **46 · Planner–Solver–Verifier Team** (`examples/cookbook/46-planner-solver-verifier-team`) | Fixed-order `defineTeam({ handoff: "previous" })` where Planner plans, Solver uses tools, and Verifier checks with an independent tool (`check_quote`). | Strict separation of roles and tools (Planner has `tools: []`; Verifier uses independent deterministic tools, never Solver's claims). | **Crucial Adaptation:** `defineTeam` alone does **not** fail or retry on a rejected verification! Implement Caretaker's remediation loop as an explicit `AgentWorkflow` graph with conditional `VERIFYING -> RECOVERING -> EDITING` edges (`max_retries = 2`). | Do NOT use a plain `defineTeam` pipeline for `RECOVERING` loops or trust text verdicts (`"VERIFIED:"`) instead of `VerificationRun.status == PASSED`. |
| **52 · Supervise CLI Subagents** (`examples/cookbook/52-supervise-cli-subagents`) | `CommandSubagentRunner` + `SubagentSupervisor` launching CLI workers with `inheritEnv: false`, `timeoutMs`, `cancel()`, `replay-compare`, and `omega workers recovery-plan` / `apply-recovery`. | Wrapping `tirion --prompt ... --format result-json` as a bounded, cancellable, time-boxed CLI subagent session with zero Control-Plane env leakage (`inheritEnv: false`) and replay metrics. | Wrap Tirion inside **DockerSandboxAdapter / Tirion container** rather than bare host `LocalSandbox`, and enforce `DIFF_POLICY` + `VerificationRunner` after every Tirion exit. | **NEVER** use bare host `LocalSandbox` on the Control-Plane worker to run Tirion against untrusted customer repositories (`AT-05`/`AT-06` violation). |
| **54 · CI Release Gate** (`examples/cookbook/54-ci-release-gate`) | 7-step CLI release gate (`contract`, `eval`, `framework bundle/check`, `deployment check`, `release create`, `promote`, `rollback`). | Gating **Caretaker's own Omega agent specs** in GitHub Actions CI alongside `ruff`, `mypy`, `pytest`, and SonarQube Quality Gate. | Run in CI for Caretaker's `omega-runtime/` package releases (`evals/` + `contract --policy release`). | Do NOT confuse `omega release promote` with target-repo PR delivery (which uses `VerificationRunner` + `SONAR_QUALITY_GATE` + `PRPublisher`). |

---

## 4. Phase 2 & 3 — Current Architecture vs. Gap Analysis

### 4.1 Current Implemented Architecture (M1–M5 Verified)

```mermaid
flowchart LR
    User["User / Browser"] -->|JWT / Cookie| API["FastAPI Control Plane (apps/api)"]
    GH["GitHub App & Webhooks"] -->|HMAC-SHA256| API
    API -->|Enqueue JobEnvelope| Redis["Redis / ARQ"]
    API <--> PG[("PostgreSQL 16 (20 tables)")]
    Redis --> Worker["ARQ Worker (apps/worker/main.py)"]
    Worker <--> PG
    Worker -->|Pinned SHA Checkout via Proxy| Proxy["egress-proxy (GitHub only)"]
    Worker -->|Offline Scan & Tools| SBX["DockerSandboxAdapter (--network=none)"]
    Worker -->|DIAGNOSIS JSON| LLM["LLMGateway (Gemini / Mock)"]
```

### 4.2 Requirement-to-Implementation Gap Matrix

| ID / Area | Category | Requirement Summary | Status | Evidence Location | Required Change & Target Milestone |
| --- | --- | --- | --- | --- | --- |
| `FR-01`–`FR-03` | Product | GitHub App install, signed state, selected repos, settings optimistic lock | **IMPLEMENTED** | `apps/api/routes/github.py`, `repositories.py`, `test_github_and_repo_api.py` | Keep intact. |
| `FR-04`–`FR-08` | Product | Pinned-SHA sandbox scan, Java analyzers, dedupe, priority scoring | **IMPLEMENTED** | `packages/domain/scan_service.py`, `prioritization.py`, `test_m5_scan_pipeline.py` | Add `(finding_id, scan_run_id)` occurrence idempotency guard (`M6`). |
| `FR-09` | Product | Finding status triage (`PATCH /findings/{id}`) | **DOCUMENTED ONLY** | `docs/api/API_SPECIFICATION.md` | Implement `GET/PATCH /findings/{id}` (`M8`). |
| `FR-10`–`FR-12` | Product | `RemediationPlan`, `PolicyEvaluator`, bounded sandbox code edits | **NOT IMPLEMENTED** | `packages/remediation/__init__.py` (1-line stub) | Implement via Omega Planner + PolicyEvaluator + Tirion worker (`M7`). |
| `FR-13`–`FR-14` | Product | Deterministic `VerificationRunner` + bounded `RECOVERING` (`<= 2`) | **NOT IMPLEMENTED** | `packages/verification/__init__.py` (1-line stub) | Implement `VerificationRunner` + `SONAR_QUALITY_GATE` + Omega retry edges (`M7`). |
| `FR-15` | Product | Branch push `caretaker/*` & evidence-backed GitHub PR (`PRPublisher`) | **NOT IMPLEMENTED** | `packages/github_integration/client.py` (skeleton protocol only) | Implement `PRPublisher` + `pull_request` webhook state sync (`M8`). |
| `FR-16` | Product | React/Vite Web Dashboard (`apps/web`) | **PARTIALLY IMPLEMENTED** | `apps/web/package.json` only | Build Onboarding, Overview, Findings, Run Timeline, Remediation/PR UI (`M9`). |
| `FR-17` | Product | Manual scan + `Idempotency-Key` header | **PARTIALLY IMPLEMENTED** | `apps/api/routes/repositories.py` (SHA dedupe works; header unused) | Add HTTP `Idempotency-Key` support (`M8`). |
| `FR-18` | Product | PR-triggered webhook scan | **IMPLEMENTED** | `apps/api/routes/github.py`, `apps/worker/main.py` | Route through Omega durable workflow in `M6`. |
| `FR-19` | Product | Scheduled scans (`scan_schedule_cron`) | **DOCUMENTED ONLY** | `RepositorySettings.scan_schedule_cron` column only | Wire ARQ epoch-deduplicated scheduler → `omega-client` (`OD-18`, `M6` / `M10`). |
| `FR-20` | Security | Append-oriented `audit_events` & Kill Switch | **IMPLEMENTED** | `packages/domain/audit.py`, `apps/api/routes/workspaces.py` | Propagate kill switch cancellation into Omega `runs.cancel` (`M6`). |
| `NH-01` | Hackathon | Project built with **Tirion** & runtime Tirion worker | **NOT IMPLEMENTED** | Not installed; no Tirion adapter | Install Tirion, build M6+ with Tirion, wrap Tirion via Omega `SubagentSupervisor` (`M6`–`M7`). |
| `NH-02` | Hackathon | Agents run on **Omega** (Node `>= 22.18.0`, `omega-client`) | **NOT IMPLEMENTED** | Node `v20.20.2`; no `omega-runtime` or `omega-client` | Upgrade Node `>= 22.18.0`, add `omega-runtime/` + `omega-client` bridge (`M6`). |
| `NH-03` | Hackathon | **SonarQube Cloud** on `main` (unweakened gate) + agent integration | **NOT IMPLEMENTED** | No `sonar-project.properties` or CI Sonar job | Connect public repo to SonarQube Cloud + add `SONAR_QUALITY_GATE` & MCP reader (`M6`–`M7`). |
| `NH-04` | Hackathon | **6-hour unattended run** + `runs/night-shift.log` + Morning Report | **NOT IMPLEMENTED** | No overnight runner or report emitter | Implement Night Shift scheduler, `runs/` logger & Morning Report (`M10`). |
| `NH-05` | Hackathon | **Pull-the-plug test** (kill mid-job, restart, resume without redo) | **NOT IMPLEMENTED** | `AgentRun` has no checkpoint/lease recovery | Implement PostgreSQL Omega checkpoints + idempotency + automated kill/resume E2E test (`M6`, `M10`). |
| `NH-06` | Hackathon | Public repo, open-source `LICENSE`, updated `README`, 0 secrets, <=3m demo | **PARTIALLY IMPLEMENTED** | `README.md` exists; **no `LICENSE` file** | Add OSI `LICENSE`, update `README`, record <=3m demo (`M6`, `M10`). |
| `AT-01`–`AT-06`, `AT-13` | Security | Isolation, HMAC webhooks, SHA pinning, secret isolation, cleanup | **IMPLEMENTED** | `tests/security/test_at01..at06_at13*.py`, `test_phase1_security_fixes.py` | Extend `AT-05`/`AT-06`/`AT-13` to cover Tirion container & Omega runtime (`M7`). |
| `AT-07`–`AT-12` | Security | Exclusion block on diff, default-branch block, no false verification, bounded retries | **NOT IMPLEMENTED** | `test_sandbox_adapter.py` tests diff path helper only | Implement & test full `AT-07`–`AT-12` in `tests/security/` (`M7`–`M8`). |

---

## 5. Phase 4 & 5 — Target Architecture Proposal

### 5.1 Architectural Resolutions (Summary of ADRs 009–016, Status: `PROPOSED`)

| Question | Recommended Architecture Choice | Key Rationale |
| --- | --- | --- |
| **6.1 Omega Ownership** | **Option A:** FastAPI Control Plane + Omega TypeScript Runtime owns all multi-step durable agent workflows; ARQ handles fast intake & container reaping ([ADR-009](../decisions/ADR-009-omega-execution-ownership.md)). | Avoids rewriting M1–M5 Python services while eliminating competing state machines. |
| **6.2 `AgentOrchestrator`** | Keep `packages/agent_orchestrator` as Control-Plane `LLMGateway` + `OmegaWorkflowClient` facade + deterministic `PolicyEvaluator` boundary ([ADR-009](../decisions/ADR-009-omega-execution-ownership.md), [ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md)). | Single workflow state machine in Omega; Python owns policy gates & DB contracts. |
| **6.3 Tirion Role** | Dual role: (1) primary dev-time coding tool; (2) Omega-supervised bounded worker (`tirion --prompt ... --format result-json`) inside an isolated Docker Tirion container ([ADR-011](../decisions/ADR-011-tirion-supervised-coding-worker.md), [ADR-015](../decisions/ADR-015-sandbox-isolation-for-agent-execution.md)). | Achieves Night Shift "Best" tier without exposing host files or `.pem`/DB secrets. |
| **6.4 SonarQube Role** | Authoritative external Quality Gate (`SONAR_QUALITY_GATE`) for Caretaker's `main` branch + target repo PRs, paired with M5 offline Java analyzers for fast pre-push checks ([ADR-012](../decisions/ADR-012-sonarqube-quality-gate-authority.md)). | Satisfies Night Shift Rule 5 and preserves M5 offline `--network=none` tests. |
| **6.5 Durable State** | **PostgreSQL** owns all product entities (`public.*`) + stock `omega serve --run-store-url` checkpoints (`omega_studio.*`); `AgentRun` tracks `omega_thread_id`/`omega_run_id` ([ADR-013](../decisions/ADR-013-durable-workflow-state-and-postgresql.md)). | Prevents split-brain between `.omega/` files and PostgreSQL product state. |
| **6.6 Pull-the-Plug** | 1 side effect per superstep + PostgreSQL checkpointing + startup lease/container reaper + idempotency keys (`FindingOccurrence`, `PullRequestRecord`) ([ADR-014](../decisions/ADR-014-crash-recovery-and-idempotency.md)). | Accounts for Omega's actual at-least-once in-flight superstep replay semantics. |
| **6.7 Sandbox** | Two-phase Docker isolation: LLM-only egress container for Tirion editing; `--network=none` offline `DockerSandboxAdapter` for untrusted `mvn test` / SpotBugs / builds ([ADR-015](../decisions/ADR-015-sandbox-isolation-for-agent-execution.md)). | Prevents untrusted `pom.xml`/tests from accessing LLM APIs or host network. |
| **6.8 `LLMGateway`** | Keep `LLMGateway` for Python structured calls; bridge Omega & Tirion token usage into PostgreSQL `usage_records` under `llm_consent_granted` ([ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md)). | Preserves consent, secret scrubbing, and unified cost accounting. |

### 5.2 Target High-Level Design (HLD)

```mermaid
flowchart TB
    User["Founder / CTO / Eng Lead"] -->|HTTPS| Web["React + Vite Dashboard (apps/web)"]
    Web -->|REST /api/v1| API["FastAPI Control Plane (apps/api)"]
    GH["GitHub (Repos, PRs, Webhooks)"] -->|HMAC Webhooks| API
    API <--> PG[("PostgreSQL 16 (Product Truth + Omega Checkpoints)")]
    API -->|Fast Queue / Reaper| Redis["Redis + ARQ"]
    API & Redis -->|omega-client HTTP/SSE + idempotency_key| Omega["Omega Runtime (Node >=22.18, omega serve)"]
    Omega -->|Persist after_superstep in omega_studio.*| PG
    Omega -->|Read Issues & Gate Status| Sonar["SonarQube Cloud & MCP Server"]
    Omega -->|Authenticated Internal Bridge (No Docker Socket)| API
    API -->|Control-Plane LLM Proxy + DockerSandboxAdapter| TirionSBX["Isolated Tirion Code-Gen Container (--internal, No Raw Keys)"]
    API -->|Verification & Offline Analyzers| VerifySBX["Hardened DockerSandboxAdapter (--network=none)"]
    VerifySBX -->|Checkout Only| GHProxy["egress-proxy (GitHub HTTPS only)"]
    API -->|PRPublisher (only after VERIFIED + SONAR PASS/UNAVAILABLE)| GH
```

### 5.3 Concrete Pull-the-Plug Recovery Scenario

1. **Trigger:** Nightly or manual scan/remediation starts via `POST /api/v1/repositories/{id}/scans` (or ARQ epoch-deduplicated scheduler `OD-18`). FastAPI creates `ScanRun` + `AgentRun` (`QUEUED`) and submits to Omega (`omega-client`) with `idempotency_key = scan:<scan_run_id>`.
2. **Superstep 1 (`prepare_and_analyze`):** Omega invokes Control Plane → `DockerSandboxAdapter` (`--network=none`) checks out pinned `commit_sha`, runs SpotBugs/PMD/Checkstyle/JaCoCo + structural checks, destroys sandbox, persists `Finding` + `FindingOccurrence` (idempotent on `(finding_id, scan_run_id)`), and emits `workflow.checkpointed` (`after_superstep 1`, saved to PostgreSQL + `runs/night-shift.log`).
3. **Superstep 2 (`plan_and_policy_gate`):** Omega Planner queries SonarQube issues + top eligible finding, produces `RemediationPlan`, Control Plane `PolicyEvaluator` validates `allowed_paths`, and `workflow.checkpointed` (`after_superstep 2`) is committed to PostgreSQL.
4. **Superstep 3 (`tirion_remediate` — PLUG PULLED):** Omega `SubagentSupervisor` launches Tirion inside `TirionSBX` for the approved plan. Mid-execution, the operator terminates the Omega/worker process (`SIGKILL`).
5. **Restart & Reconcile:** Supervisor/Docker Compose restarts `omega serve` + ARQ worker. Startup recovery reaps any orphaned `caretaker.managed=true` containers (`reap_orphaned_sandboxes_job` / run-label reaper), waits out Omega's ~30s runtime lease expiry (`409 ConflictError` backoff until `status == "interrupted"` in `omega_studio.studio_runs`), and calls `omega-client` `runs.continue_run(omega_run_id)`.
6. **Resume Without Redo:** Supersteps 1 and 2 are **not repeated** (zero duplicate findings, zero duplicate analysis sandbox runs). Superstep 3 (`tirion_remediate`) re-runs cleanly from pinned `source_sha`, produces a unified diff, and transitions to Superstep 4 (`deterministic_verify` in `--network=none` `DockerSandboxAdapter`), Superstep 5 (`sonarqube_gate`), Superstep 6 (`publish_pr`, guarded by `pull_requests.remediation_id` uniqueness), and Superstep 7 (`morning_report`).

---

## 6. Open Decisions & Next-Milestone Migration Dependencies

- **Immediate Governance Actions (Before M6 Code):**
  1. User approval of `PROPOSED` ADRs (`ADR-009`–`ADR-016`) and Open Decisions (`OD-14`–`OD-18`).
  2. Add an OSI-approved `LICENSE` file (e.g., Apache-2.0 or MIT) to repo root.
  3. Upgrade WSL / CI Node.js runtime to `>= 22.18.0` for Omega.
  4. Connect public GitHub repo to SonarQube Cloud and verify live baseline Quality Gate on `main` + PR check (`SONAR_TOKEN`).

---

## 7. Reconciled Architecture Audit Findings & Consistent M6 Baseline (2026-12-18)

Cross-checking `ADR-001`–`ADR-016` against `PRD.md`, `HLD.md`, `LLD.md`, `API_SPECIFICATION.md`, `DATABASE_SCHEMA.md`, `.agents/skills/*`, and actual M1–M5 implementation (`apps/`, `packages/`, `0001_initial_schema.py`) surfaced the following discrepancies, now reconciled in docs and queued for M6 code/migration updates:

| Audit Area | Discrepancy / Gap Observed in M1–M5 Code vs. Specs | Reconciled Target Baseline |
| --- | --- | --- |
| **Tirion Sandbox & Supervision (`ADR-011`)** | Unverified against real `tirion` CLI until `/tmp/caretaker-tirion-poc/` (`tirion 0.5.0.983`). Discovered `--shell-sandbox external --in-process --ephemeral --deny-tool shell` and writable `--tmpfs /home/sandbox` (for `file-mutation-leases-v1`) are required inside hardened non-root Docker. | Lock `ADR-011` flags, Caretaker-controlled `Edit(<allowed_paths>)` `[access_profiles.caretaker]` + `--prompt-permission-mode fail-on-ask`, `tools.errors == 0` check, and `DIFF_POLICY`. |
| **Omega Docker Isolation (`ADR-015`)** | Prior drafts showed Omega directly spawning `TirionSBX` / `DockerSandboxAdapter`, risking Docker socket exposure in Omega. | Omega runtime gets **zero** `/var/run/docker.sock` access; Python `DockerSandboxAdapter` remains sole Docker provisioner behind an authenticated Control-Plane internal bridge (`X-Caretaker-Internal-Token`). |
| **LLM Scrubbing, Consent & Budgets (`ADR-016`)** | `scrubber.py` & `LLMGateway` covered M5 `DIAGNOSIS` only; no workspace-level rolling budget, `RemediationPlan` owner open, and Tirion key boundary unclear. | Consent checked at Control Plane; Omega `Planner` calls `LLMGateway(task_type="PLAN")`; Tirion routes `openai_compatible` through Control-Plane LLM Proxy (scrubbing + consent + budgets + raw key isolation); `usage_records.idempotency_key` added in M6 `0002`. |
| **SonarQube Unconfigured Repos (`ADR-012`)** | Assumed all customer repos already have a SonarQube Cloud project. | Caretaker's own `main`/PRs require live SonarQube Cloud gate; unconfigured target repos record `SONAR_QUALITY_GATE = UNAVAILABLE` honestly (never `PASSED`) and rely on M5 offline Java analyzers unless customer opts into SonarQube provisioning (`sonar_project_key`). |
| **Checkpoint Schema (`ADR-013`)** | Docs (`DATABASE_SCHEMA.md`, `LLD.md`, `OPERATIONS_AND_RUNBOOKS.md`, `omega-durable-workflows` skill) still referenced custom `omega_workflow_checkpoints` & `runner.resume` instead of stock `omega serve --run-store-url` (`omega_studio.*`). | All docs & skills unified on `omega_studio.*` + `agent_runs.omega_thread_id`/`omega_run_id` + `runs.continue_run()` with ~30s lease-expiry `409` backoff. |
| **Enum & Schema Drift (`enums.py`, `schemas.py`, `models.py`)** | `VerificationCheckType` lacks `SONAR_QUALITY_GATE`; `LLD.md` §5 JSON omitted `root_cause_hypothesis`, `verification_commands`, `rollback_considerations` required by `RemediationPlanContract`; `FindingOccurrence` lacks `(finding_id, scan_run_id)` uniqueness; `FORBIDDEN_SANDBOX_ENV_KEYS` lacks `SONAR_TOKEN`/`OMEGA_BEARER_TOKEN`/`CARETAKER_INTERNAL_TOKEN`; `WorkerSettings` lacks periodic cron registration for `reap_orphaned_sandboxes_job`. | `LLD.md` §5 aligned with `RemediationPlanContract`; M6 `0002` migration + code tasks in `M6-03`/`M6-04` explicitly include enum, `FORBIDDEN_SANDBOX_ENV_KEYS`, `FindingOccurrence` & `UsageRecord` uniqueness, and run-label sandbox reaping. |
| **Cron Scheduling (`OD-18`)** | Backlog & skills still referenced `DurableRunDueTaskScheduler`, which stock `omega serve --run-store-url` rejects on `/studio/v1/crons`. | Reconciled to Choice A (`OD-18`): ARQ cron tick + PostgreSQL epoch dedupe dispatching durable Omega workflows via `omega-client`. |

- **Revised Roadmap Summary:** See [IMPLEMENTATION_GUIDE.md](IMPLEMENTATION_GUIDE.md) and [IMPLEMENTATION_BACKLOG.md](IMPLEMENTATION_BACKLOG.md) for full `M6`–`M10` tasks, dependencies, and exit gates.

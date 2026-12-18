# Open Decisions Register

**Purpose:** Track unresolved technical, operational, and product validation decisions without silently locking unconfirmed assumptions.

---

## Priority Legend
- **Decided (Phase 0):** Explicitly confirmed and locked via ADR.
- **P0 — Blocks Implementation Milestone:** Must be decided before writing code for the affected milestone.
- **P1 — Pre-Beta / Calibration Required:** Does not block skeleton implementation; must be closed via POC/benchmark before production or judged demo hardening (M7).
- **P2 — Commercial / Post-MVP Validation:** Product/business hypotheses requiring customer interviews or post-MVP engineering.

---

## Phase 0 Locked Decisions (`Decided`)

| ID | Decision | Locked Choice | Date | Related ADR |
| --- | --- | --- | --- | --- |
| **OD-01** | **Caretaker Platform Backend API & Worker Stack** | **Python 3.12 + FastAPI** (Control Plane API & Orchestrator Worker). *Target demo repo remains Java + Spring Boot + PostgreSQL.* | 2026-12-17 | [ADR-002](ADR-002-backend-api-stack-evaluation.md) |
| **OD-02** | **Frontend Web Framework** | **React + Vite + TypeScript** SPA communicating with `/api/v1`. | 2026-12-17 | [ADR-003](ADR-003-frontend-stack-evaluation.md) |
| **OD-03** | **Primary Sandbox Execution Provider & Isolation Level** | **Hardened Ephemeral Docker Sandbox** behind `SandboxAdapter` for MVP/hackathon (non-root, `cap_drop=ALL`, read-only rootfs, no Docker socket, egress firewall, strict cgroups); microVM upgradeable via adapter later. | 2026-12-17 | [ADR-005](ADR-005-ephemeral-sandbox-isolation.md) |
| **OD-04** | **Primary LLM Provider & Fallback Strategy** | **Gemini API** as primary MVP provider behind provider-neutral `LLMGateway` with strict JSON Schema validation. | 2026-12-17 | [ADR-007](ADR-007-llm-provider-abstraction-and-context.md) |
| **OD-05** | **Durable Job Queue / Workflow Engine** | **Redis-backed job queue** (ARQ) for dispatch + PostgreSQL product state; **PROPOSED amendment ([ADR-009](ADR-009-omega-execution-ownership.md), [ADR-010](ADR-010-arq-and-omega-boundaries.md)):** adopt **Omega** for durable multi-step agent workflows while keeping ARQ for intake & container reaping. | 2026-12-17 | [ADR-001](ADR-001-modular-monolith-and-async-workers.md), [ADR-009](ADR-009-omega-execution-ownership.md) |

---

## Post-M5 Night Shift Architecture Decisions (`Decided` — Approved 2026-12-18)

| ID | Decision | Locked Choice & Implementation Notes | Status | Related ADR |
| --- | --- | --- | --- | --- |
| **OD-14** | **Tirion Sandbox & Model Egress Topology** | **Decided:** Control Plane (`DockerSandboxAdapter`) provisions `caretaker-sandbox-tirion` on `--internal` network pointing `openai_compatible` `base_url` to Control-Plane LLM Egress Proxy (`--shell-sandbox external --in-process --ephemeral --deny-tool shell`, writable `--tmpfs /home/sandbox`), keeping raw LLM keys & Docker socket out of Tirion/Omega; offline verification runs separately in `--network=none` `DockerSandboxAdapter`. | **Decided** | [ADR-011](ADR-011-tirion-supervised-coding-worker.md), [ADR-015](ADR-015-sandbox-isolation-for-agent-execution.md), [ADR-016](ADR-016-llm-gateway-and-provider-boundaries.md) |
| **OD-15** | **Omega Runtime Deployment & Bridge Topology** | **Decided:** Run Node `22.24+` + stock `omega serve --run-store-url` (`omega_studio.*` isolated PG role) accessed via `omega-client==1.5.0`; Omega invokes sandboxes, Tirion, `LLMGateway`, and `public.*` mutations solely via authenticated Control-Plane internal bridge (`X-Caretaker-Internal-Token`). | **Decided** | [ADR-009](ADR-009-omega-execution-ownership.md), [ADR-013](ADR-013-durable-workflow-state-and-postgresql.md), [ADR-015](ADR-015-sandbox-isolation-for-agent-execution.md) |
| **OD-16** | **SonarQube Gate Execution & Unconfigured Repo Handling** | **Decided (Live Cloud Gate Check Pending Credentials):** Poll `ce/task` + `qualitygates/project_status` + GitHub check for SonarQube-connected repos; for customer repos without a SonarQube project, record `SONAR_QUALITY_GATE = UNAVAILABLE` honestly (never `PASSED`) and rely on M5 offline Java pack unless customer opts into Caretaker-managed SonarQube provisioning (`sonar_project_key`). | **Decided** | [ADR-012](ADR-012-sonarqube-quality-gate-authority.md) |
| **OD-17** | **Open-Source License & Hackathon Repo Governance** | **Decided:** Add **Apache-2.0** `LICENSE` at repo root (matching Omega); document all AI coding tools in `README.md` with Tirion as primary. | **Decided** | [POST_M5_ALIGNMENT_AUDIT.md](../implementation/POST_M5_ALIGNMENT_AUDIT.md) |
| **OD-18** | **Scheduled Scan Orchestration Ownership under `--run-store-url`** | **Decided (Choice A):** ARQ cron evaluates `RepositorySettings.scan_schedule_cron` with PostgreSQL epoch dedupe and dispatches durable Omega workflows via `omega-client` (`idempotency_key = schedule:<repo_id>:<epoch>`), keeping stock `omega serve` intact. | **Decided** | [ADR-010](ADR-010-arq-and-omega-boundaries.md), [ADR-009](ADR-009-omega-execution-ownership.md) |

---

## P1: Pre-Beta / Calibration Decisions (Updated Post-M5)

| ID | Decision | Blocks | Options & Trade-offs | Recommended Practical Default | Related ADR |
| --- | --- | --- | --- | --- | --- |
| **OD-06** | **Exact Java Static Analyzers & Rule Pack** | **Implemented (M5)**; Calibration in M7 | M5 implemented **SpotBugs 4.8.6.4 + PMD 3.25.0 + Checkstyle 3.5.0 + JaCoCo 0.8.12 + `JavaStructuralChecks`** offline in Docker; SonarQube Cloud added as authoritative Quality Gate ([ADR-012](ADR-012-sonarqube-quality-gate-authority.md)). | Retain M5 offline Java pack for `--network=none` sandbox checks; pair with SonarQube Cloud MCP/API issues and Quality Gate. | [ADR-004](ADR-004-hybrid-deterministic-llm-orchestration.md), [ADR-012](ADR-012-sonarqube-quality-gate-authority.md) |
| **OD-07** | **GitHub App Manifest Permission Verification** | M1 GitHub Integration | Verify exact GitHub App REST/Git token scopes (`contents`, `pull_requests`, `metadata`) and branch protection interaction against live GitHub App API. | Validate with a real test GitHub App installation in M1 before finalizing permission docs. | [ADR-008](ADR-008-github-app-least-privilege-and-pr-delivery.md) |
| **OD-08** | **Numeric Execution, Token, Cost & Retry Budgets** | M7 Hardening | Guesswork limits either kill valid Maven builds prematurely or permit runaway costs. | Measure M2/M4 runs on the seeded Java sample repo; start with `15m` timeout, `100k` tokens, `2` retries, `3` files / `150` diff lines. | [OPERATIONS_AND_RUNBOOKS.md](../operations/OPERATIONS_AND_RUNBOOKS.md) |
| **OD-09** | **Health Score Formula & Confidence Calibration** | M3 / M7 | Uncalibrated numbers mislead CTOs. | Show concrete indicator counts + coverage % first; calibrate composite `0–100` formula and confidence buckets on benchmark repo. | [METRICS_AND_EVALUATION.md](../product/METRICS_AND_EVALUATION.md) |
| **OD-10** | **Exact Retention Windows & Privacy Disclosures** | Production / Customer Beta | 7 vs. 30 vs. 90 days for redacted artifacts/audit logs; GDPR/customer DPA text. | `30 days` default redacted artifact TTL; ephemeral sandbox destroyed immediately; publish clear privacy notice before external users. | [DATABASE_SCHEMA.md](../database/DATABASE_SCHEMA.md) |

---

## P2: Commercial & Post-MVP Validation (Still Open)

| ID | Decision | Validation Method | Notes |
| --- | --- | --- | --- |
| **OD-11** | **ICP Urgency, Pricing & Willingness to Pay** | Customer discovery interviews with early-stage CTOs (2–10 engineers) | Confirmed as an assumption to validate ([PRD §6](../product/PRD.md)). |
| **OD-12** | **Next Language Adapters (Python vs. TypeScript)** | Post-MVP customer demand | Modular `AnalyzerAdapter` ensures no core orchestrator rewrite. |
| **OD-13** | **PostgreSQL Row-Level Security (RLS) Activation** | Post-MVP multi-tenant SaaS rollout | Schema already includes `workspace_id`; enable RLS when hosting multi-tenant SaaS ([ADR-006](ADR-006-postgresql-and-workspace-tenancy.md)). |

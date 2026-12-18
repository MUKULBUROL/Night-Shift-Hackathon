# Codebase Caretaker Documentation Index

**Version:** 2.1 (Post-M5 Architecture & Night Shift Alignment Audit)  
**Baseline Source:** `Codebase_Caretaker_Complete_Product_and_Technical_Documentation_v2_with_Antigravity_Skills.docx` (17 December 2026) + Post-M5 Audit (`2026-12-18`)  
**Status:** Reconciled Specification — M1–M5 Backend Verified; `ADR-009`–`ADR-016` Accepted (`M6` Implementation Active)

---

## 1. How to Use This Documentation

This repository documentation is the single source of truth for **Codebase Caretaker** across product management, architecture, security, AI orchestration, frontend UX, infrastructure, and AI coding-agent execution.

### Status Classification Legend

Every specification item in these documents falls into one of three explicit categories. **Do not treat proposals or open decisions as confirmed customer requirements.**

| Badge / Label | Meaning | Rule for Engineers & Coding Agents |
| --- | --- | --- |
| **Confirmed** | Explicitly decided during product discovery (Appendix A of baseline spec). | Treat as binding constraint; do not alter without explicit product-owner approval. |
| **Proposed Default** | Practical engineering default recommended where evidence supports it. | Safe to adopt for MVP unless superseded by an ADR; verify benchmarks/limits before production. |
| **Open Decision** | Unresolved stack, vendor, or calibration choice tracked in [OPEN_DECISIONS.md](decisions/OPEN_DECISIONS.md). | Do not silently lock; preserve interface boundaries until resolved via an ADR. |

---

## 2. Document Authority Hierarchy

When resolving ambiguity or reviewing implementation changes, apply this precedence order:

1. **Confirmed Discovery Decisions & Security Invariants** — [PRD.md](product/PRD.md#5-confirmed-discovery-decisions) and [SECURITY.md](security/SECURITY.md)
2. **Accepted Architecture Decision Records (ADRs)** — [docs/decisions/](decisions/)
3. **Architecture & Contract Specs** — [HLD.md](architecture/HLD.md), [LLD.md](architecture/LLD.md), [AI_AGENT_ARCHITECTURE.md](ai-agents/AI_AGENT_ARCHITECTURE.md), [DATABASE_SCHEMA.md](database/DATABASE_SCHEMA.md), [API_SPECIFICATION.md](api/API_SPECIFICATION.md)
4. **Product, UX, Engineering & Operations Guides** — [PERSONAS_AND_JOURNEYS.md](product/PERSONAS_AND_JOURNEYS.md), [UX_AND_FRONTEND_SPEC.md](ux/UX_AND_FRONTEND_SPEC.md), [ENGINEERING_GUIDE.md](engineering/ENGINEERING_GUIDE.md), [OPERATIONS_AND_RUNBOOKS.md](operations/OPERATIONS_AND_RUNBOOKS.md)
5. **Implementation Guide & Project Skills** — [IMPLEMENTATION_GUIDE.md](implementation/IMPLEMENTATION_GUIDE.md) and `.agents/skills/*/SKILL.md` (indexed in [MANIFEST.md](../.agents/skills/MANIFEST.md)).

---

## 3. Complete Documentation Map

### Product (`docs/product/`)
- **[PRD.md](product/PRD.md)** — Product vision, mission, problem statement, goals, non-goals, MVP scope vs. explicit exclusions, confirmed discovery decisions, demo scenario, and roadmap.
- **[PERSONAS_AND_JOURNEYS.md](product/PERSONAS_AND_JOURNEYS.md)** — Primary/secondary personas (Founder/CTO, Engineering Lead) and step-by-step end-to-end user journeys.
- **[REQUIREMENTS_AND_ACCEPTANCE.md](product/REQUIREMENTS_AND_ACCEPTANCE.md)** — Detailed Functional Requirements (`FR-01`–`FR-20`) with Given/When/Then acceptance criteria, Non-Functional Requirements, error states, and edge cases.
- **[METRICS_AND_EVALUATION.md](product/METRICS_AND_EVALUATION.md)** — Success metrics, exact measurement formulas, anti-gaming guardrails, repository health baseline methodology, and benchmark evaluation criteria.

### Architecture (`docs/architecture/`)
- **[HLD.md](architecture/HLD.md)** — Architecture principles, system context, logical layers, component boundaries (`Owns` vs. `Must Not Own`), deployment topology, and stack status.
- **[LLD.md](architecture/LLD.md)** — Domain modules, orchestration state machine (`QUEUED` → `COMPLETED`/`FAILED`/`CANCELLED`/`NEEDS_REVIEW`), event/job contracts, prioritization model, remediation plan schema, and error model.
- **[PIPELINES_AND_LIFECYCLES.md](architecture/PIPELINES_AND_LIFECYCLES.md)** — End-to-end sequence diagrams and stage contracts for the Repository Analysis Pipeline and Remediation Lifecycle.
- **[DATA_FLOW_AND_TRUST_BOUNDARIES.md](architecture/DATA_FLOW_AND_TRUST_BOUNDARIES.md)** — Control plane vs. data/sandbox execution plane, secret injection boundaries, and untrusted input flows.

### Database & API (`docs/database/`, `docs/api/`)
- **[DATABASE_SCHEMA.md](database/DATABASE_SCHEMA.md)** — Mermaid ERD, full PostgreSQL table definitions, foreign keys, constraints, indexes, multi-tenant readiness (`workspace_id`), and retention/deletion rules.
- **[API_SPECIFICATION.md](api/API_SPECIFICATION.md)** — Authentication, workspace RBAC, standard headers, pagination, error envelope, GitHub webhook HMAC verification, idempotency, and full REST endpoint contracts with JSON examples.

### Security (`docs/security/`)
- **[SECURITY.md](security/SECURITY.md)** — Security objectives, STRIDE/threat model, GitHub App least-privilege permissions, secret management, sandbox isolation, prompt injection & malicious build defenses, SSRF/egress controls, resource limits, audit logging, privacy/retention, and incident response.

### AI & Agents (`docs/ai-agents/`)
- **[AI_AGENT_ARCHITECTURE.md](ai-agents/AI_AGENT_ARCHITECTURE.md)** — Agent component responsibilities, hybrid deterministic/LLM boundary, model-provider abstraction, token-budgeted context construction, tool allowlists, confidence & risk scoring, bounded retry/recovery, human escalation rules, and output schema validation.

### Frontend & UX (`docs/ux/`)
- **[UX_AND_FRONTEND_SPEC.md](ux/UX_AND_FRONTEND_SPEC.md)** — Information architecture, sitemap, page specifications (Onboarding, Health Overview, Findings, Agent Runs, Remediations & PR Review, Settings, Audit), UI state matrix (Loading/Empty/Error/Partial/Success), responsive design, and WCAG 2.1 AA accessibility requirements.

### Engineering & Operations (`docs/engineering/`, `docs/operations/`)
- **[ENGINEERING_GUIDE.md](engineering/ENGINEERING_GUIDE.md)** — Target repository structure, local development environment, environment variables catalog, CI/CD pipeline, test pyramid, security acceptance tests, and benchmark evaluation repository.
- **[GITHUB_SETUP_GUIDE.md](engineering/GITHUB_SETUP_GUIDE.md)** — GitHub organization, two-repository push workflow, least-privilege GitHub App registration, and local `.env` setup.
- **[OPERATIONS_AND_RUNBOOKS.md](operations/OPERATIONS_AND_RUNBOOKS.md)** — Cloud deployment architecture, environment matrix, observability (structured logs, metrics, OTel traces, alerts), backup & recovery, cost controls/quotas, and operational incident runbooks.

### Decisions & ADRs (`docs/decisions/`)
- **[OPEN_DECISIONS.md](decisions/OPEN_DECISIONS.md)** — Prioritized catalog of unresolved technical and product decisions (`P0` blocking, `P1` pre-beta, `P2` post-MVP).
- **[ADR-001](decisions/ADR-001-modular-monolith-and-async-workers.md)** through **[ADR-008](decisions/ADR-008-github-app-least-privilege-and-pr-delivery.md)** — Accepted Phase 0 baseline architecture decisions (preserved for historical trace).
- **[ADR-009](decisions/ADR-009-omega-execution-ownership.md)** *(Accepted)* — Omega Adoption and Durable Workflow Execution Ownership.
- **[ADR-010](decisions/ADR-010-arq-and-omega-boundaries.md)** *(Accepted)* — ARQ and Omega Responsibility Boundaries.
- **[ADR-011](decisions/ADR-011-tirion-supervised-coding-worker.md)** *(Accepted)* — Tirion as a Supervised Bounded Coding Worker.
- **[ADR-012](decisions/ADR-012-sonarqube-quality-gate-authority.md)** *(Accepted)* — SonarQube as Authoritative Quality Gate.
- **[ADR-013](decisions/ADR-013-durable-workflow-state-and-postgresql.md)** *(Accepted)* — Durable Workflow State and PostgreSQL Ownership.
- **[ADR-014](decisions/ADR-014-crash-recovery-and-idempotency.md)** *(Accepted)* — Pull-the-Plug Crash Recovery and Idempotency Boundaries.
- **[ADR-015](decisions/ADR-015-sandbox-isolation-for-agent-execution.md)** *(Accepted)* — Sandbox Isolation Boundaries for Omega and Tirion Execution.
- **[ADR-016](decisions/ADR-016-llm-gateway-and-provider-boundaries.md)** *(Accepted)* — Existing `LLMGateway` and Multi-Runtime Provider Boundaries.

### Implementation & Antigravity Readiness (`docs/implementation/`)
- **[POST_M5_ALIGNMENT_AUDIT.md](implementation/POST_M5_ALIGNMENT_AUDIT.md)** — Comprehensive post-M5 baseline audit, Night Shift requirements research, Omega cookbook review, gap matrix, and target architecture proposal.
- **[IMPLEMENTATION_GUIDE.md](implementation/IMPLEMENTATION_GUIDE.md)** — Coding-agent reading order, revised M1–M10 milestone roadmap, boundary enforcement rules, verification gates, and Antigravity project skills.
- **[IMPLEMENTATION_BACKLOG.md](implementation/IMPLEMENTATION_BACKLOG.md)** — Dependency-ordered engineering backlog mapped to modules, `FR-*` requirements, and `AT-01`–`AT-18` acceptance tests.
- **[COMPLETION_REPORT.md](implementation/COMPLETION_REPORT.md)** — Documentation and implementation audit report with verified M1–M5 status and known gaps.

---

## 4. Canonical Terminology Glossary

Use these exact terms across code, schemas, APIs, UI, and prompts:

| Term | Canonical Definition |
| --- | --- |
| **Workspace** | The tenant boundary owning users, memberships, GitHub installations, repositories, policies, runs, and audit events. |
| **Repository** | A single GitHub repository explicitly selected and registered within a Workspace via a GitHub App installation. |
| **Scan Run (`scan_run`)** | An asynchronous analysis job pinned to an exact `commit_sha` and `scan_profile` producing normalized findings and baseline metrics. |
| **Finding (`finding`)** | A deduplicated engineering issue in a repository belonging to `CODE_QUALITY`, `RELIABILITY`, or `TESTING`, linked to one or more `finding_occurrence` records. |
| **Autonomy Policy (`autonomy_policy`)** | Workspace- or repository-level rules governing eligible categories, risk tiers, exclusions, change budgets, and scan triggers. |
| **Agent Run (`agent_run`)** | An orchestrated workflow instance executing the deterministic state machine for analysis or remediation. |
| **Remediation (`remediation`)** | A bounded attempt to resolve one eligible finding (or tightly coupled finding group) via a validated `remediation_plan`, sandbox patch, verification run, and PR publication. |
| **Sandbox (`sandbox`)** | An ephemeral, isolated, non-root cloud execution environment with strict CPU/memory/disk/time/network limits where untrusted repository code is checked out and executed. |
| **Verification Run (`verification_run`)** | Deterministic execution of diff checks, linters/static analysis, targeted tests, full/budgeted test suite, and build commands producing machine-captured `verification_check` evidence. |
| **Control Plane** | The Caretaker FastAPI API, PostgreSQL database, ARQ/Redis dispatcher, Policy Engine, and secrets manager—must never execute arbitrary repository code or hold repo checkouts on shared host disks. |
| **Execution Plane** | The isolated Docker sandbox infrastructure (`DockerSandboxAdapter` and confined Tirion code-gen container) that fetches a pinned commit SHA with short-lived tokens and executes untrusted code/builds/edits. |
| **LLM Provider** | External or local model inference backend (e.g., Gemini, OpenAI, Anthropic, Ollama)—never synonymous with an agent runtime or coding agent. |
| **LLM Gateway (`LLMGateway`)** | Caretaker's Python provider-neutral inference adapter (`packages/agent_orchestrator`) enforcing secret redaction, customer consent, JSON Schema validation, and token caps for single-shot Control-Plane calls. |
| **Agent Runtime (Omega)** | `future-agi/omega` (TypeScript / Node.js `>= 22.18.0` service accessed from Python via `omega-client`), providing durable agent teams, handoffs, scheduling, and superstep execution. |
| **Workflow Orchestrator** | The durable execution coordinator combining Omega's `AgentWorkflowRunner` state progression with Caretaker's deterministic `PolicyEvaluator` gates—never split into two independent state machines. |
| **Coding Agent (Tirion)** | `tirioncode/tirion`, Sonar's CLI/desktop coding agent invoked in bounded headless mode (`tirion --prompt ... --format result-json`) by Omega inside an isolated workspace boundary. |
| **Background Job Queue (ARQ)** | Redis-backed async dispatch and infrastructure maintenance queue (`apps/worker/main.py`) for webhook buffering, Omega run submission, and orphaned sandbox reaping. |
| **Sandbox Executor (`SandboxAdapter`)** | `DockerSandboxAdapter` (`packages/sandbox_adapter`) enforcing non-root UID, `cap_drop=ALL`, read-only rootfs, network isolation, and guaranteed container cleanup. |
| **Static Analyzer** | Deterministic code inspection adapters (`SpotBugs`, `PMD`, `Checkstyle`, `JaCoCo`, `JavaStructuralChecks`) running offline inside `--network=none` sandboxes. |
| **Quality Gate (SonarQube)** | Authoritative external pass/fail policy evaluation via **SonarQube Cloud** (`SONAR_QUALITY_GATE`) on Caretaker's `main` branch and target-repository PRs—never weakened or overridden by LLM output. |
| **Product Database** | PostgreSQL (`packages/domain/db/models.py`), authoritative store for workspaces, repositories, scan runs, findings, remediations, verification evidence, PRs, audit events, and usage records. |
| **Workflow Checkpoint** | Serialized Omega `after_superstep` execution snapshot persisted by stock `omega serve --run-store-url` into PostgreSQL `omega_studio.*` (`studio_runs` / `studio_run_events`) for pull-the-plug crash recovery. |
| **Demonstration Repository** | The initial reference target codebase: **SaaS Subscription Management Backend** (`Java + Spring Boot + PostgreSQL`) with deliberately seeded realistic issues. |

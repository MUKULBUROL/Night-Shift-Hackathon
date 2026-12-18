# Implementation Guide for Engineers & Coding Agents

**Purpose:** Define how human engineers and AI coding agents (including Antigravity) must read, interpret, plan, implement, validate, and update the Codebase Caretaker specification.

---

## 1. How Coding Agents Must Read & Interpret Documentation

Before proposing or writing any application code, a coding agent must:
1. Read [docs/README.md](../README.md) for the **Authority Hierarchy** and **Status Classification Legend** (`Confirmed` vs. `Proposed Default` vs. `Open Decision`).
2. Read [PRD.md](../product/PRD.md) to lock in MVP scope, non-goals, and confirmed discovery decisions.
3. Read [SECURITY.md](../security/SECURITY.md) and [DATA_FLOW_AND_TRUST_BOUNDARIES.md](../architecture/DATA_FLOW_AND_TRUST_BOUNDARIES.md) so no design weakens isolation, tenancy, or GitHub permissions.
4. Read [HLD.md](../architecture/HLD.md), [LLD.md](../architecture/LLD.md), [DATABASE_SCHEMA.md](../database/DATABASE_SCHEMA.md), [API_SPECIFICATION.md](../api/API_SPECIFICATION.md), [AI_AGENT_ARCHITECTURE.md](../ai-agents/AI_AGENT_ARCHITECTURE.md), and [POST_M5_ALIGNMENT_AUDIT.md](POST_M5_ALIGNMENT_AUDIT.md) for the module you are touching.
5. Check [OPEN_DECISIONS.md](../decisions/OPEN_DECISIONS.md) and `docs/decisions/ADR-*.md` (`ADR-001`–`008` Accepted; `ADR-009`–`016` `PROPOSED`) before choosing frameworks, libraries, or numeric thresholds.

### Non-Negotiable Rules for Coding Agents
- **Never override Confirmed Decisions:** Do not add auto-merge, direct default-branch commits, broad org-wide GitHub scopes, or in-process execution of customer code.
- **Never silently lock Open Decisions:** If an `Open Decision` (`OD-01`–`OD-17`) or `PROPOSED` ADR (`ADR-009`–`ADR-016`) blocks your task, obtain explicit approval and mark the ADR `Accepted` before implementation.
- **Never fabricate verification:** Only report tests, builds, or checks as passing if you executed them and observed `exit_code = 0`.
- **Use Tirion & respect SonarQube gates:** Build new milestones with Tirion as primary coding tool, keep `SONAR_QUALITY_GATE` unweakened, and keep MVP scope disciplined.

---

## 2. Preserving Architecture & Security Boundaries

When writing code, enforce these hard structural rules:
1. **Control Plane vs. Sandbox:** `apps/api` and `apps/worker` must **never** run `mvn`, `gradle`, or customer test scripts on the host OS. All repo code runs via `packages/sandbox-adapter`.
2. **Module Independence:** Respect `Owns` / `Must Not Own` in [HLD.md §4](../architecture/HLD.md). For example, `remediation` must never call GitHub write APIs directly; only `pull_request` (`PR Publisher`) pushes branches and opens PRs after `verification` returns `PASSED`.
3. **Tenant Scoping:** Every DB query and service method on customer-owned entities must require and filter by `workspace_id` from the server-side auth context.
4. **Policy Outside the LLM:** `autonomy_policies`, `exclusion_rules`, `allowed_paths`, and `max_diff_lines` must be validated deterministically in `packages/domain` / `policy`, never entrusted to prompt wording alone.

---

## 3. Revised Post-M5 Milestone Execution Plan (M1–M10)

> **Milestone Reconciliation Note:** Phase 0 originally sketched `M0`–`M7`; actual implementation executed `M1`–`M5` (Foundation, Auth/GitHub, Recon, Sandbox, Analysis/Prioritization). To eliminate ambiguity, **M1–M5** record the verified baseline and **M6–M10** define the approved migration path integrating Omega, Tirion, SonarQube, Remediation, Verification, PR Delivery, Web UI, and Night Shift verification:

| Milestone | Scope | Exit & Validation Gate |
| --- | --- | --- |
| **M1–M5 — Verified Baseline** | FastAPI, Alembic (`0001_initial_schema`), RBAC, GitHub App/webhooks, Java recon, hardened Docker sandbox, SpotBugs/PMD/Checkstyle/JaCoCo, `LLMGateway`, priority scoring, scan APIs. | **VERIFIED (2026-12-18):** `ruff` clean, `mypy` 66 files clean, `69/69` pytest passing (live Postgres + live offline Docker scan), 0 orphaned containers. |
| **M6 — Governance, Omega Runtime & Crash Recovery** | Approve `ADR-009`–`016`; add `LICENSE`; upgrade Node `>= 22.18.0`; connect SonarQube Cloud on `main`; add `apps/omega_runtime` (stock `omega serve --run-store-url` + `omega-client`), Alembic `0002` (`omega_thread_id`/`omega_run_id`, `FindingOccurrence` & `UsageRecord` uniqueness), M5 idempotency fixes, and `AT-14`/`AT-17`. | `main` passes SonarQube Quality Gate; Omega scan workflow runs end-to-end and passes automated pull-the-plug `SIGKILL` resume test (`AT-14`) with 0 duplicate findings. |
| **M7 — Supervised Tirion Remediation & SonarQube Verification** | Build `caretaker-sandbox-tirion` (`OD-14`, telemetry disabled), `packages/remediation` (`PolicyEvaluator`, `RemediationPlan`, Omega Planner–Solver–Verifier workflow supervising `tirion --prompt`), `packages/verification` (`DIFF_POLICY`..`BUILD` + `SONAR_QUALITY_GATE`), and `AT-07`/`AT-09`/`AT-10`/`AT-12`/`AT-15`/`AT-16`. | Eligible seeded issue in `saas-subscription-billing-backend` planned, patched by Tirion in isolated container, verified offline + SonarQube gated; out-of-scope/failing gate cases stop safely. |
| **M8 — GitHub PR Delivery & Missing Product APIs** | Implement `PRPublisher` (`caretaker/*` branch, evidence PR body, `AT-08`/`AT-11`), `pull_request` webhook sync, `GET/PATCH /findings/{id}`, `POST /findings/{id}/remediations`, `GET /remediations/{id}`, `POST /agent-runs/{id}/cancel`, `POST /agent-runs/{id}/approve`, and HTTP `Idempotency-Key`. | Verified Tirion fix opens evidence-backed PR on sample repo; default-branch push blocked (`AT-08`); merge webhook marks finding `FIXED`. |
| **M9 — Web Dashboard (`apps/web`)** | Build React + Vite + TypeScript dashboard: 4-step Onboarding Wizard, Health Overview, Findings & Triage, Live Omega Run Timeline + HITL Approval, Remediation/PR Evidence, Audit Trail. | All UI states (`Loading/Empty/Error/Partial/Success`) implemented; `web-design-guidelines` accessibility audit passed. |
| **M10 — Night Shift 6-Hour Soak, Evals & Hackathon Demo** | Wire ARQ epoch-deduplicated scheduler (`OD-18`) for `RepositorySettings.scan_schedule_cron` dispatching via `omega-client`, `runs/night-shift.log`, Morning Report emitter; calibrate `OD-08`/`OD-09` on `evals/`; execute `>= 6h` unattended run (`AT-18`), pull-the-plug verification, and `<= 3 min` demo video. | `>= 6h` unattended run log verified; pull-the-plug demo repeatable; public repo, `LICENSE`, `README`, SonarQube Cloud link, and feedback form ready. |

---

## 4. Antigravity Agent Skills Status & Integration Contract

> **Verified Repository State (Post-M5 Audit):** Seven project-specific skills are authored and tracked under `.agents/skills/<skill-name>/SKILL.md` (indexed in [MANIFEST.md](../../.agents/skills/MANIFEST.md)), updated for Omega, Tirion, and SonarQube alignment.

### 4.1 Seven Project-Specific Skills (Installed in `.agents/skills/`)

| Skill Name | Location | Purpose & Guardrails |
| --- | --- | --- |
| `repository-onboarding` | [SKILL.md](../../.agents/skills/repository-onboarding/SKILL.md) | Read-only repo reconnaissance: detect Java/Maven/Gradle build, SonarQube & Omega configs, entry points, tests, CI, exclusions; produce `RepoProfile` without modifying files. |
| `remediation-policy` | [SKILL.md](../../.agents/skills/remediation-policy/SKILL.md) | Enforce deterministic boundaries between Omega Planner, Tirion execution, human approval (`NEEDS_REVIEW`), `allowed_paths`, and `exclusion_rules`. |
| `sandbox-execution` | [SKILL.md](../../.agents/skills/sandbox-execution/SKILL.md) | Execute untrusted builds/analyzers in `--network=none` Docker sandboxes and isolate Omega-supervised Tirion tasks in LLM-egress-only containers with zero host/DB/GitHub secrets. |
| `fix-verification` | [SKILL.md](../../.agents/skills/fix-verification/SKILL.md) | Run `DIFF_POLICY`, `SECRET_SCAN`, static checks, targeted/suite tests, build, and authoritative `SONAR_QUALITY_GATE`; require real exit-code/gate evidence. |
| `github-pr-delivery` | [SKILL.md](../../.agents/skills/github-pr-delivery/SKILL.md) | Push `caretaker/*` branch and open evidence-backed PR only after policy + local verification + `SONAR_QUALITY_GATE` pass; never push to `default_branch` or auto-merge. |
| `omega-durable-workflows` | [SKILL.md](../../.agents/skills/omega-durable-workflows/SKILL.md) | Design crash-safe Omega workflows with `after_superstep` PostgreSQL checkpoints, idempotency keys, epoch scheduling, `requireApproval` handoffs, and pull-the-plug recovery. |
| `sonarqube-quality-gate` | [SKILL.md](../../.agents/skills/sonarqube-quality-gate/SKILL.md) | Connect SonarQube Cloud & MCP Server, consume project issues, and enforce unweakened `main` and PR Quality Gates. |

### 4.2 External Skills Status
- **Verified Present in User Environment:** `web-design-guidelines` was verified on disk at user-level global skills (`C:\Users\mukul\.agents\skills\web-design-guidelines\SKILL.md`) and can be used for UI accessibility/quality review during Milestone M3.
- **Recommended External Skills (Not Yet Installed in Project):** `obra/superpowers` (`writing-plans`, `executing-plans`, `test-driven-development`, `systematic-debugging`, `verification-before-completion`, `requesting-code-review`), `anthropics/skills` (`frontend-design`), `MatiDegli/engineering-skills` (`auditing-repositories` — evaluate first), and `arjunprabhulal/agent-skills` (selective security review). Before copying any external skill into `.agents/skills/`, inspect its `SKILL.md`, license, and scripts, pin the commit SHA/tag, and verify it does not bypass security or autonomy boundaries.

---

## 5. How to Update Documentation When Decisions Change

Documentation must stay synchronized with code:
1. **Resolving an Open Decision:** Update its status in [OPEN_DECISIONS.md](../decisions/OPEN_DECISIONS.md), update or create the corresponding `ADR-NNN-*.md` (`Status: Accepted`), and update affected specs (`ENGINEERING_GUIDE.md`, `API_SPECIFICATION.md`, etc.).
2. **Changing API or Schema:** Update [DATABASE_SCHEMA.md](../database/DATABASE_SCHEMA.md) and [API_SPECIFICATION.md](../api/API_SPECIFICATION.md) in the **same PR** as the migration or controller change.
3. **Changing Security/Autonomy Policy:** Requires explicit human/product-owner review and corresponding updates to [SECURITY.md](../security/SECURITY.md) and security acceptance tests (`tests/security/`).

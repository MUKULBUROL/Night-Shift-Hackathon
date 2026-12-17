# Implementation Guide for Engineers & Coding Agents

**Purpose:** Define how human engineers and AI coding agents (including Antigravity) must read, interpret, plan, implement, validate, and update the Codebase Caretaker specification.

---

## 1. How Coding Agents Must Read & Interpret Documentation

Before proposing or writing any application code, a coding agent must:
1. Read [docs/README.md](../README.md) for the **Authority Hierarchy** and **Status Classification Legend** (`Confirmed` vs. `Proposed Default` vs. `Open Decision`).
2. Read [PRD.md](../product/PRD.md) to lock in MVP scope, non-goals, and confirmed discovery decisions.
3. Read [SECURITY.md](../security/SECURITY.md) and [DATA_FLOW_AND_TRUST_BOUNDARIES.md](../architecture/DATA_FLOW_AND_TRUST_BOUNDARIES.md) so no design weakens isolation, tenancy, or GitHub permissions.
4. Read [HLD.md](../architecture/HLD.md), [LLD.md](../architecture/LLD.md), [DATABASE_SCHEMA.md](../database/DATABASE_SCHEMA.md), [API_SPECIFICATION.md](../api/API_SPECIFICATION.md), and [AI_AGENT_ARCHITECTURE.md](../ai-agents/AI_AGENT_ARCHITECTURE.md) for the module you are touching.
5. Check [OPEN_DECISIONS.md](../decisions/OPEN_DECISIONS.md) and `docs/decisions/ADR-*.md` before choosing frameworks, libraries, or numeric thresholds.

### Non-Negotiable Rules for Coding Agents
- **Never override Confirmed Decisions:** Do not add auto-merge, direct default-branch commits, broad org-wide GitHub scopes, or in-process execution of customer code.
- **Never silently lock Open Decisions:** If an `Open Decision` (`OD-01`–`OD-13`) blocks your task, present the options from the ADR/Open Decisions doc and ask for confirmation or explicitly record an ADR update once approved.
- **Never fabricate verification:** Only report tests, builds, or checks as passing if you executed them and observed `exit_code = 0`.
- **Keep MVP scope disciplined:** Do not build Phase-2/Phase-3 features (multi-language Python/TS adapters, CVE scanner, auto-merge, Kubernetes/Kafka) during MVP milestones.

---

## 2. Preserving Architecture & Security Boundaries

When writing code, enforce these hard structural rules:
1. **Control Plane vs. Sandbox:** `apps/api` and `apps/worker` must **never** run `mvn`, `gradle`, or customer test scripts on the host OS. All repo code runs via `packages/sandbox-adapter`.
2. **Module Independence:** Respect `Owns` / `Must Not Own` in [HLD.md §4](../architecture/HLD.md). For example, `remediation` must never call GitHub write APIs directly; only `pull_request` (`PR Publisher`) pushes branches and opens PRs after `verification` returns `PASSED`.
3. **Tenant Scoping:** Every DB query and service method on customer-owned entities must require and filter by `workspace_id` from the server-side auth context.
4. **Policy Outside the LLM:** `autonomy_policies`, `exclusion_rules`, `allowed_paths`, and `max_diff_lines` must be validated deterministically in `packages/domain` / `policy`, never entrusted to prompt wording alone.

---

## 3. Milestone Execution Plan (M0–M7)

Implement incrementally so the repository remains runnable and testable at the end of every milestone:

| Milestone | Scope | Exit & Validation Gate |
| --- | --- | --- |
| **M0 — Foundation** | Lock `OD-01`/`OD-02`/`OD-05`; repo skeleton, CI, DB migrations, auth/workspace RBAC, structured logging, `.env.example`. | App boots; DB migrations apply; `AT-01` workspace auth skeleton tests pass; CI lint/unit green. |
| **M1 — GitHub Integration** | GitHub App manifest validation (`OD-07`), installation callback, selected-repo persistence, HMAC webhook endpoint + delivery dedupe. | Selected repo registered; `AT-02` (forged webhook) and `AT-03` (duplicate delivery) pass. |
| **M2 — Baseline Scan** | Sandbox provider (`OD-03`), pinned SHA checkout, Java analyzer POC (`OD-06`), finding normalization & scoring. | `AT-04`, `AT-05`, `AT-06`, `AT-13` pass on seeded demo repo; baseline findings persisted. |
| **M3 — Dashboard** | Guided onboarding wizard, repo health overview, findings list/detail, exclusion UI, run timeline (all UI states). | All UI states (`Loading/Empty/Error/Partial/Success`) implemented; keyboard/accessibility review passed. |
| **M4 — Agent Workflow** | LLM provider (`OD-04`), `LLMGateway`, `RemediationPlan` schema validation, `RECOVERING` state transitions, constrained patcher. | Eligible seeded issue planned & patched in sandbox; `AT-07` exclusion enforcement passes. |
| **M5 — Verification** | Diff policy, secret scan, static checks, Maven/Gradle tests, build check, bounded recovery (`<= 2`). | `AT-09`, `AT-10`, `AT-12` pass; failing tests never marked `PASSED`. |
| **M6 — PR Publication** | Short-lived write token, `caretaker/*` branch push, PR body with evidence, `audit_events`, PR webhook state sync. | `AT-08` default-branch block and `AT-11` evidence PR creation pass. |
| **M7 — Hardening & Demo** | Calibrate `OD-08`/`OD-09` limits, full security suite (`AT-01`–`AT-13`), eval benchmark, intentional failure demo path. | Complete end-to-end demo repeatable on SaaS Subscription Management Backend; 0 critical security failures. |

---

## 4. Antigravity Agent Skills Status & Integration Contract

> **Verified Repository State (Phase 0 Complete):** All five project-specific skills are now authored and tracked under `.agents/skills/<skill-name>/SKILL.md` (indexed in [MANIFEST.md](../../.agents/skills/MANIFEST.md)).

### 4.1 Five Project-Specific Skills (Installed in `.agents/skills/`)

| Skill Name | Location | Purpose & Guardrails |
| --- | --- | --- |
| `repository-onboarding` | [SKILL.md](../../.agents/skills/repository-onboarding/SKILL.md) | Read-only repo reconnaissance: detect Java/Maven/Gradle build, entry points, tests, CI, exclusions; produce `RepoProfile` without modifying files. |
| `remediation-policy` | [SKILL.md](../../.agents/skills/remediation-policy/SKILL.md) | Classify candidate fixes by impact, reversibility, confidence, and surface; enforce risk tiers, `allowed_paths`, `exclusion_rules`, and `NEEDS_REVIEW` escalation. |
| `sandbox-execution` | [SKILL.md](../../.agents/skills/sandbox-execution/SKILL.md) | Execute analysis and patching only inside isolated sandboxes with CPU/RAM/disk/time/network limits and zero host secrets; capture logs/exit codes. |
| `fix-verification` | [SKILL.md](../../.agents/skills/fix-verification/SKILL.md) | Run `DIFF_POLICY`, `SECRET_SCAN`, static checks, targeted/suite tests, and build; require real exit-code evidence and report skipped checks honestly. |
| `github-pr-delivery` | [SKILL.md](../../.agents/skills/github-pr-delivery/SKILL.md) | Push `caretaker/*` branch and open evidence-backed PR only after policy + verification gates pass; never push to `default_branch` or auto-merge. |

### 4.2 External Skills Status
- **Verified Present in User Environment:** `web-design-guidelines` was verified on disk at user-level global skills (`C:\Users\mukul\.agents\skills\web-design-guidelines\SKILL.md`) and can be used for UI accessibility/quality review during Milestone M3.
- **Recommended External Skills (Not Yet Installed in Project):** `obra/superpowers` (`writing-plans`, `executing-plans`, `test-driven-development`, `systematic-debugging`, `verification-before-completion`, `requesting-code-review`), `anthropics/skills` (`frontend-design`), `MatiDegli/engineering-skills` (`auditing-repositories` — evaluate first), and `arjunprabhulal/agent-skills` (selective security review). Before copying any external skill into `.agents/skills/`, inspect its `SKILL.md`, license, and scripts, pin the commit SHA/tag, and verify it does not bypass security or autonomy boundaries.

---

## 5. How to Update Documentation When Decisions Change

Documentation must stay synchronized with code:
1. **Resolving an Open Decision:** Update its status in [OPEN_DECISIONS.md](../decisions/OPEN_DECISIONS.md), update or create the corresponding `ADR-NNN-*.md` (`Status: Accepted`), and update affected specs (`ENGINEERING_GUIDE.md`, `API_SPECIFICATION.md`, etc.).
2. **Changing API or Schema:** Update [DATABASE_SCHEMA.md](../database/DATABASE_SCHEMA.md) and [API_SPECIFICATION.md](../api/API_SPECIFICATION.md) in the **same PR** as the migration or controller change.
3. **Changing Security/Autonomy Policy:** Requires explicit human/product-owner review and corresponding updates to [SECURITY.md](../security/SECURITY.md) and security acceptance tests (`tests/security/`).

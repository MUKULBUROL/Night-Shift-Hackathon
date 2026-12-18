# Product Requirements Document (PRD): Codebase Caretaker

**Version:** 2.1  
**Status:** Reconciled Product Specification (M1–M5 Baseline + Night Shift Hackathon Constraints)  
**Primary Audience:** Product Owner, Engineering Team, Security Architect, Coding Agents, Hackathon Judges

---

## 1. Executive Summary

**Codebase Caretaker** is an autonomous AI engineering agent designed for early-stage startups (2–10 engineers). It connects to explicitly selected GitHub repositories via a least-privilege GitHub App, builds an understanding of the repository in an isolated cloud sandbox, diagnoses actionable **code quality**, **reliability**, and **testing** issues, ranks them with transparent prioritization, implements bounded fixes on dedicated branches, runs comprehensive deterministic verification, and opens evidence-backed GitHub Pull Requests.

Codebase Caretaker is **not** a passive linter or a code-review comment bot. Its core differentiator is a complete, bounded, safety-enforced remediation loop:

```
Repository Understanding → Issue Detection → Prioritization → Remediation Planning → Code Changes → Verification → GitHub Pull Request
```

Human engineers remain in control at all times: Caretaker never merges Pull Requests automatically into the default branch in the MVP.

---

## 2. Vision, Mission, and Problem Statement

- **Vision:** Help small engineering teams maintain healthy, reliable, and maintainable codebases while continuing to ship product features.
- **Mission:** Reduce avoidable engineering maintenance burden through repository-aware analysis, safe autonomous remediation, and deterministically verifiable outcomes.
- **Problem Statement:** Early-stage startups optimize for feature velocity with limited engineering capacity. Shortcuts, inconsistent patterns, fragile error handling, and missing tests accumulate rapidly, slowing future changes and increasing regression risk. Founders and CTOs lack dedicated platform or quality engineers to continuously inspect codebase health and coordinate routine remediation.

---

## 3. Product Goals and Non-Goals

### 3.1 Product Goals (`Confirmed`)
1. Analyze a selected repository at a pinned `commit_sha` and establish a reproducible baseline.
2. Identify actionable issues across **code quality**, **reliability**, and **testing**.
3. Prioritize findings using transparent impact, severity, confidence, scope, and effort factors—while allowing CTOs/leads to adjust or exclude rules and paths.
4. Autonomously remediate eligible, bounded issues inside isolated cloud sandboxes.
5. Run deterministic verification (build, static checks, tests, diff policy) and report raw tool evidence.
6. Push changes to a dedicated branch and open a Pull Request; **never** merge automatically into the default branch.
7. Measure and display before/after repository health indicators.

### 3.2 Explicit Non-Goals (`Confirmed`)
1. Replacing developers, engineering leads, or human code reviewers.
2. Autonomous merging, production deployment, or direct modification of default/protected branches.
3. Unrestricted repository-wide rewrites or speculative architectural redesigns.
4. Guaranteeing that every generated change is semantically bug-free (human review remains mandatory).
5. Building a full enterprise application security / SAST / vulnerability management platform in the MVP.
6. Supporting every programming language in the first release (extensible architecture; Java + Spring Boot first).

---

## 4. MVP Scope vs. Explicit Exclusions

| Capability Area | MVP Scope (`Confirmed`) | Explicit Out-of-Scope / Future Roadmap |
| --- | --- | --- |
| **Target Language & Stack** | Extensible adapter architecture; **Java + Spring Boot** first (demonstrated on SaaS Subscription Management Backend with PostgreSQL). | Python, TypeScript, Go, multi-language monorepo orchestration. |
| **Code Quality** | Duplication, cyclomatic/cognitive complexity, dead code, poor local structure, and unnecessary complexity where reliably detectable. | Large-scale architectural refactoring, cross-service boundary redesigns. |
| **Reliability** | Potential runtime errors (e.g., null dereference, resource leaks), fragile control flow, exception-handling gaps, clearly reproducible logic defects. | Live production APM/observability correlation, automated incident response. |
| **Testing** | Test-gap identification, targeted unit/integration test generation, coverage measurement (where supported), regression checks. | Mutation testing, fuzzing, exhaustive formal verification. |
| **Security & Dependencies** | Platform security controls required to operate safely (sandbox isolation, secret redaction, least-privilege GitHub App). | Dedicated CVE/dependency upgrade bot or enterprise SAST product. |
| **Performance** | None (no dedicated optimization workflow in MVP). | Continuous profiling, query plan optimization, load testing. |
| **Triggers & Delivery** | Scheduled, PR-triggered, and manual scans; branch creation + PR publication with evidence. | Auto-merge, stacked PR chains, Jira/Linear bi-directional sync. |
| **Tenancy & Hosting** | Cloud-first isolated execution; single-tenant MVP deployment with multi-tenant-ready schema (`workspace_id`). | Self-hosted enterprise runner, multi-region SaaS control plane, SSO/SAML. |

---

## 5. Confirmed Discovery Decisions

The following decisions from initial product discovery are **binding constraints** (`Confirmed`):

| Decision Area | Confirmed Direction |
| --- | --- |
| **Product Direction** | Autonomous Codebase Caretaker |
| **Ambition** | Focused MVP; optimize for strongest hackathon submission and reliable end-to-end demo |
| **Primary Market & ICP** | Startups; early-stage startups with 2–10 engineers (hypothesis to validate commercially) |
| **Primary Buyer** | Founder / CTO |
| **Secondary User** | Engineering Lead / Senior Developer |
| **Problem Scope** | Technical debt + engineering quality (code quality, reliability, testing) |
| **Repository Access** | GitHub App with selected repositories by default and least privilege |
| **Fix Execution** | Automatic dedicated branch + Pull Request (no auto-merge) |
| **Prioritization** | Hybrid: agent ranks transparently; CTO/lead can adjust or exclude |
| **Analysis Frequency** | Hybrid: scheduled + PR-triggered + manual |
| **Verification** | Comprehensive deterministic verification (no self-reported LLM passes) |
| **Autonomy** | Fully autonomous for eligible changes within configurable restrictions |
| **UX** | Web dashboard + GitHub Pull Request workflow |
| **Language Strategy** | Extensible architecture; Java / Spring Boot first |
| **AI Strategy** | Hybrid: LLM reasoning + deterministic engineering tools |
| **Agent Architecture** | Hybrid orchestrator + specialized components |
| **Execution Infrastructure** | Cloud-first isolated execution; self-hosted later |
| **Failure Handling** | Bounded automatic recovery; safe stop and transparent reporting |
| **Deployment** | Single-tenant MVP; multi-tenant-ready schema and authorization design |
| **Data Retention** | Configurable; minimal retention by default (ephemeral source checkouts) |
| **Primary Success Metric** | Measurable repository health improvement |
| **Onboarding** | Guided onboarding (permissions, exclusions, limits) before first scan |
| **Code Change Boundaries** | Risk-based: low/bounded targeted fixes automated; broad/high-risk changes escalated |

> **Stack Clarification:** The initial demonstration target repository is **Java + Spring Boot + PostgreSQL** (*SaaS Subscription Management Backend*). The Caretaker platform's own Backend API framework (`FastAPI` vs. `Spring Boot`) remains an **Open Decision** documented in [ADR-002](../decisions/ADR-002-backend-api-stack-evaluation.md).

---

## 6. Product Assumptions to Validate

These hypotheses are **not** proven facts and must be validated during customer discovery:
1. Early-stage CTOs experience codebase maintenance and technical debt as an urgent, recurring pain point.
2. Startup teams are willing to install a GitHub App even with narrowly scoped selected-repository permissions.
3. PR-based autonomous remediation integrates cleanly into small-team review workflows without creating review fatigue.
4. Codebase Caretaker produces measurable value beyond existing static linters (Checkstyle/SpotBugs/Sonar) and AI PR reviewers.
5. The value of verified fixes exceeds the token/sandbox cost and human review time of generated PRs.

---

## 7. Demonstration & Hackathon Acceptance Scenario

To prove end-to-end product value without hand-waving—and satisfy the **WeMakeDevs Night Shift Hackathon** constraints (reviewed 2026-12-18)—the MVP targets a repeatable demonstration on a seeded **SaaS Subscription Management Backend** (`Java + Spring Boot + PostgreSQL`) containing realistic, non-trivial issues:

1. **Onboarding:** Connect the demo repository via the GitHub App, confirm selected-repo access, configure autonomy limits and exclusions.
2. **Baseline Scan:** Run baseline scan at pinned `commit_sha` inside an isolated sandbox; view ranked findings across code quality, reliability, and testing, supplemented by SonarQube Cloud issues where connected.
3. **Omega + Tirion Remediation:** Omega agents plan an eligible fix, enforce `PolicyEvaluator` bounds, and delegate bounded code editing to **Tirion** (`tirion --prompt`) inside an isolated workspace; inspect raw deterministic build/test/static check logs and **SonarQube Quality Gate** evaluation.
4. **PR Delivery & Health Delta:** View the opened GitHub Pull Request with rationale, evidence, limitations, and before/after repository health comparison (zero auto-merge).
5. **Safe Failure Path:** Trigger an intentionally failing or policy-blocked case (e.g., failing test after bounded recovery, SonarQube gate failure, or protected-path violation) to demonstrate safe stopping (`NEEDS_REVIEW` / `FAILED`), honest reporting, zero default-branch writes, and complete sandbox cleanup.
6. **Pull-the-Plug Crash Recovery & 6-Hour Unattended Night Shift:** Interrupt an active Omega workflow mid-run (`SIGKILL`), restart services, and demonstrate resumption from saved PostgreSQL checkpoints without repeating finished steps; run unattended for `>= 6 hours` producing timestamped `runs/night-shift.log` and a structured **Morning Report**.

### 7.1 External Hackathon Mandates (Night Shift)
- **Built with Tirion:** Tirion is the primary coding tool used to build and evolve the project (other tools disclosed in `README.md`), and acts as the Omega-supervised bounded coding worker at runtime ([ADR-011](../decisions/ADR-011-tirion-supervised-coding-worker.md)).
- **Agents Run on Omega:** All long-running agent workflows execute on Omega (`future-agi/omega`, [ADR-009](../decisions/ADR-009-omega-execution-ownership.md)).
- **SonarQube Quality Gate:** Public GitHub repository connected to SonarQube Cloud with `main` passing an unweakened Quality Gate, and target PR delivery gated on SonarQube verification ([ADR-012](../decisions/ADR-012-sonarqube-quality-gate-authority.md)).
- **Open-Source Public Readiness:** Public repository with an OSI-approved `LICENSE`, accurate `README.md`, zero committed secrets, `>= 6h` run log, and `<= 3 min` demo video.

---

## 8. Future Roadmap (Post-MVP)

| Phase | Scope |
| --- | --- |
| **MVP** | Java/Spring Boot adapter, quality/reliability/testing diagnosis, bounded autonomous remediation, deterministic verification, GitHub PR delivery, web dashboard, audit trail. |
| **Phase 2: Expansion** | Python & TypeScript/Node adapters, dependency/CVE security checks, deeper semantic indexing, custom rule templates, PR comment feedback loop. |
| **Phase 3: Scale & Enterprise** | Architectural/performance remediation workflows, multi-tenant SaaS hosting, SSO/RBAC, self-hosted execution runners, organization-wide health benchmarking. |

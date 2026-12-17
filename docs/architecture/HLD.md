# High-Level Design (HLD): Codebase Caretaker

**Status:** Baseline Architecture Specification (`Confirmed` modular monolith & hybrid architecture; stack selections labeled `Proposed Default` or `Open Decision`)

---

## 1. Architecture Principles (`Confirmed`)

1. **Modular Monolith First:** Build the control-plane API and domain orchestration as a cleanly modularized monolith with explicit module boundaries. Do **not** introduce microservices, Kubernetes, or Kafka unless a demonstrated operational bottleneck requires them.
2. **Asynchronous Long-Running Work:** Scans, analysis, remediation, and verification run asynchronously on durable job queues. Never hold HTTP requests open for agent or sandbox execution.
3. **LLM as Probabilistic Reasoner, Not Verifier:** Deterministic tools are the sole source of truth for parsing, static checks, builds, tests, coverage, and policy enforcement.
4. **Isolated Untrusted Execution:** Customer repository checkouts, build scripts (`mvn`/`gradle`), and tests execute **only** inside ephemeral, isolated cloud sandboxes—never in the API process or shared worker host.
5. **Reproducibility via Pinned Commit SHAs:** Every scan and remediation binds to an exact 40-character `commit_sha`, `policy_version`, and immutable run record.
6. **Observable & Auditable Transitions:** Every state transition, tool invocation, and sensitive action is persisted and correlated across API → Queue → Worker → Sandbox → GitHub.

---

## 2. System Context

```mermaid
flowchart LR
    User["Founder / CTO & Eng Lead"] -->|HTTPS| Web["Web Dashboard"]
    Web -->|REST JSON| API["Caretaker Control Plane API"]
    GH["GitHub (Repos, PRs, Webhooks)"] -->|HMAC Webhooks| API
    API -->|Enqueue Jobs| Queue["Job Queue (Redis)"]
    Queue -->|Claim Job| Worker["Orchestrator Worker"]
    Worker -->|Persistent State| DB["PostgreSQL"]
    Worker -->|Artifacts & Logs| Obj["Private Object Storage"]
    Worker -->|Reasoning Requests| LLM["LLM Provider Gateway"]
    Worker -->|Provision & Exec| SBX["Isolated Sandbox Provider"]
    SBX -->|Short-Lived Token Checkout| GH
    Worker -->|Branch Push & PR API| GH
```

### External Actors & Systems
- **Founder / CTO & Engineering Lead:** Configure onboarding, autonomy policies, and exclusions; inspect health, findings, and run timelines; review and merge PRs on GitHub.
- **GitHub:** Source repository host, App authorization provider, webhook emitter, and PR review/merge system of record.
- **LLM Providers:** External reasoning/code-generation APIs accessed solely through the provider-neutral LLM Gateway (never inside the sandbox).
- **Deterministic Tools:** Language parsers, static analyzers, build tools (`Maven`/`Gradle`), test runners, and secret scanners executing inside the sandbox.
- **Cloud Infrastructure:** Hosts Control Plane (Web, API, Worker, PostgreSQL, Redis, Object Storage, Secrets Manager) separated by a hard trust boundary from the Execution Plane (Sandbox Provider).

---

## 3. Logical Architecture & Layering

| Layer | Responsibilities | Implementation Status |
| --- | --- | --- |
| **Web Client** | Onboarding, repository settings, findings, health overview, run timelines, remediation evidence, audit view. | `Proposed Default`: React + TypeScript ([ADR-003](../decisions/ADR-003-frontend-stack-evaluation.md)) |
| **Application API** | Authentication, workspace RBAC, GitHub App/OAuth callbacks, REST endpoints, HMAC webhook intake. | `Open Decision`: FastAPI vs. Spring Boot ([ADR-002](../decisions/ADR-002-backend-api-stack-evaluation.md)) |
| **Domain Modules** | Identity, GitHub, Repository, Scan, Analysis, Findings, Policy, Agent, Sandbox, Verification, Remediation, PR, Audit. | `Confirmed`: Modular monolith ([ADR-001](../decisions/ADR-001-modular-monolith-and-async-workers.md)) |
| **Orchestrator** | Deterministic state machine, job scheduling, bounded retry/recovery, cancellation. | `Confirmed`: Explicit state machine + durable queue ([ADR-004](../decisions/ADR-004-hybrid-deterministic-llm-orchestration.md)) |
| **Analysis Adapters** | Language/build detection, static analysis, test/coverage discovery, finding normalization. | `Confirmed` direction: Java-first (`SaaS Subscription Management Backend`) |
| **LLM Gateway** | Provider abstraction, prompt versioning, strict JSON schema validation, token/cost metering. | `Confirmed` architecture; primary provider `Open Decision` ([ADR-007](../decisions/ADR-007-llm-provider-abstraction-and-context.md)) |
| **Execution Service** | Ephemeral sandbox lifecycle, pinned SHA checkout, resource/network limits, artifact capture, cleanup. | `Confirmed` requirement; sandbox vendor `Open Decision` ([ADR-005](../decisions/ADR-005-ephemeral-sandbox-isolation.md)) |
| **GitHub Integration** | App installation tokens, repo metadata, webhook verification & dedupe, branch push, PR creation. | `Confirmed`: GitHub App ([ADR-008](../decisions/ADR-008-github-app-least-privilege-and-pr-delivery.md)) |
| **Persistence** | Workspace-scoped relational state, run state machine, findings, audit events, usage records. | `Confirmed` direction: PostgreSQL ([ADR-006](../decisions/ADR-006-postgresql-and-workspace-tenancy.md)) |
| **Queue / Cache** | Async job dispatch, delivery deduplication, short-lived coordination locks. | `Proposed Default`: Redis-backed queue |
| **Object Storage** | Redacted verification logs, test/coverage reports, bounded patch bundles with TTL lifecycle. | `Proposed Default`: Private S3-compatible object storage |

---

## 4. Component Boundaries (`Owns` vs. `Must Not Own`)

Strict enforcement of these boundaries prevents security leaks and spaghetti orchestration:

| Component | Owns | Must Not Own |
| --- | --- | --- |
| **Identity & Workspace** | Users, sessions, workspaces, roles, memberships, server-side tenant checks. | Repository code execution or GitHub tokens. |
| **GitHub Integration** | App installation state, short-lived installation token minting, webhook HMAC validation, GitHub REST calls. | Agent reasoning, prioritization, or local code patching. |
| **Repository Registry** | Selected repository identity, default branch, language metadata, settings, exclusion rules. | Persistent source code checkouts on control-plane disk. |
| **Scan Manager** | Scan lifecycle, trigger metadata, pinned `commit_sha`, scan summary/metrics. | LLM prompt internals or direct sandbox VM APIs. |
| **Analysis Engine** | Deterministic tool adapters (`AnalyzerAdapter`) and normalized finding emission. | GitHub PR publication or policy eligibility overrides. |
| **Finding & Policy Engine** | Deduplication, transparent scoring, `autonomy_policy` evaluation, exclusion enforcement. | Executing shell commands or calling LLMs directly. |
| **Agent Orchestrator** | State machine transitions, budget enforcement, retry limits, component coordination. | Direct host filesystem/shell access or bypassing Policy Engine. |
| **Sandbox Manager** | Provisioning isolated sandboxes, executing allowlisted commands, collecting redacted artifacts, guaranteed cleanup. | Workspace authorization decisions or long-lived secret storage. |
| **Remediation Engine** | Bounded patch planning & constrained diff generation within `allowed_paths`. | Publishing directly to GitHub or expanding its own file scope. |
| **Verification Engine** | Executing diff checks, secret scans, linters, tests, builds; capturing raw exit codes & artifacts. | Declaring verification passed based on LLM claims. |
| **PR Publisher** | Creating feature branches (`caretaker/...`), pushing verified commits, opening PRs with evidence. | Writing to `default_branch` or merging PRs. |
| **Audit & Reporting** | Append-oriented `audit_events`, `usage_records`, run history, health delta summaries. | Storing plaintext GitHub private keys or unredacted secrets. |

---

## 5. Main End-to-End Data Flow

1. **Trigger:** User clicks *Run Scan* / *Remediate*, scheduler fires, or GitHub delivers an HMAC-signed webhook.
2. **Intake & Authorization:** API authenticates actor (or validates webhook signature + `X-GitHub-Delivery` dedupe), verifies `workspace_id` ownership, and persists a `QUEUED` run + durable job.
3. **Claim & Prepare:** Worker claims job idempotently, resolves `commit_sha` and `autonomy_policy` snapshot, and asks Sandbox Manager to provision an ephemeral sandbox.
4. **Checkout & Analyze:** Sandbox fetches only the pinned `commit_sha` using a short-lived scoped GitHub installation token; Analysis Engine runs deterministic tools and optional bounded LLM contextual diagnosis; findings are normalized, deduplicated, and scored.
5. **Plan & Gate:** If remediation is requested/eligible, Planning creates a `remediation_plan`; Policy Engine verifies allowed paths, exclusions, risk tier, and budgets.
6. **Edit & Verify:** Remediation Engine applies a bounded patch inside the sandbox; Verification Engine runs diff policy, secret scan, static checks, targeted/budgeted tests, and build.
7. **Recover or Stop:** Failed verification triggers bounded repair (`<= max_retries`) without widening scope; policy/permission failures stop immediately (`NEEDS_REVIEW` or `FAILED`).
8. **Publish & Clean Up:** Only on verified pass, PR Publisher pushes a non-default branch and opens a GitHub PR with evidence. Audit & usage records are persisted and the sandbox + ephemeral token are destroyed unconditionally.

---

## 6. Deployment Topology Overview

- **Control Plane:** Web App + API deployment + Worker deployment + PostgreSQL + Redis + Secrets Manager + Private Object Storage.
- **Execution Plane (Isolated):** Dedicated Sandbox Provider (ephemeral containers/microVMs) separated at the network and host boundary from API/Worker containers. **No arbitrary repository scripts or customer builds ever run on the API or Worker host.**

See [OPERATIONS_AND_RUNBOOKS.md](../operations/OPERATIONS_AND_RUNBOOKS.md) for full topology diagrams and environment controls, and [DATA_FLOW_AND_TRUST_BOUNDARIES.md](DATA_FLOW_AND_TRUST_BOUNDARIES.md) for trust boundaries.

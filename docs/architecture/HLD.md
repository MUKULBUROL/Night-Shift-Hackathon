# High-Level Design (HLD): Codebase Caretaker

**Status:** Post-M5 Reconciled Architecture (`Confirmed` modular monolith & hybrid principles; M1–M5 Python baseline implemented; `Omega` + `Tirion` + `SonarQube` target integration `PROPOSED` in [ADR-009](../decisions/ADR-009-omega-execution-ownership.md)–[ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md))

---

## 1. Architecture Principles (`Confirmed`)

1. **Modular Monolith First:** Build the control-plane API and domain orchestration as a cleanly modularized monolith with explicit module boundaries. Do **not** introduce microservices, Kubernetes, or Kafka unless a demonstrated operational bottleneck requires them.
2. **Asynchronous Long-Running Work:** Scans, analysis, remediation, and verification run asynchronously on durable job queues. Never hold HTTP requests open for agent or sandbox execution.
3. **LLM as Probabilistic Reasoner, Not Verifier:** Deterministic tools are the sole source of truth for parsing, static checks, builds, tests, coverage, and policy enforcement.
4. **Isolated Untrusted Execution:** Customer repository checkouts, build scripts (`mvn`/`gradle`), and tests execute **only** inside ephemeral, isolated cloud sandboxes—never in the API process or shared worker host.
5. **Reproducibility via Pinned Commit SHAs:** Every scan and remediation binds to an exact 40-character `commit_sha`, `policy_version`, and immutable run record.
6. **Observable & Auditable Transitions:** Every state transition, tool invocation, and sensitive action is persisted and correlated across API → Queue → Worker → Sandbox → GitHub.

---

## 2. System Context (Target Post-M5 Architecture — `PROPOSED`)

> **Implementation Honesty Note:** Currently (M1–M5 verified), FastAPI + ARQ + PostgreSQL + `DockerSandboxAdapter` + Java analyzers + Python `LLMGateway` are implemented. The **Omega Runtime**, **Supervised Tirion Container**, **SonarQube Cloud MCP/API integration**, `VerificationRunner`, `PRPublisher`, and `apps/web` UI represent the **target post-M5 architecture** (`M6`–`M10`, [POST_M5_ALIGNMENT_AUDIT.md](../implementation/POST_M5_ALIGNMENT_AUDIT.md)).

```mermaid
flowchart LR
    User["Founder / CTO & Eng Lead"] -->|HTTPS| Web["Web Dashboard (apps/web)"]
    Web -->|REST JSON /api/v1| API["Caretaker Control Plane API (FastAPI)"]
    GH["GitHub (Repos, PRs, Webhooks)"] -->|HMAC Webhooks| API
    API -->|Fast Dispatch & Reaper| Queue["Redis + ARQ"]
    API <-->|Product State & Checkpoints| DB["PostgreSQL 16"]
    API & Queue -->|omega-client HTTP/SSE + idempotency_key| Omega["Omega Runtime (Node >=22.18, omega serve)"]
    Omega -->|workflow.checkpointed| DB
    Omega -->|Read Issues & Gate| Sonar["SonarQube Cloud & MCP"]
    Omega -->|Single-Shot Enrich / Policy API| LLM["Control-Plane LLMGateway"]
    Omega -->|Control-Plane Internal Bridge| API
    API -->|SubagentSupervisor / Tirion Bridge| Tirion["Tirion Coding Container (Control-Plane LLM Proxy)"]
    API -->|Provision & Offline Verify| SBX["Hardened DockerSandboxAdapter (--network=none)"]
    SBX -->|Short-Lived Token Checkout via egress-proxy| GH
    API -->|Branch Push & PR API (after VERIFIED + SONAR PASS)| GH
```

### External Actors & Systems
- **Founder / CTO & Engineering Lead:** Configure onboarding, autonomy policies, and exclusions; inspect health, findings, run timelines, and Morning Reports; resolve approval interrupts; review and merge PRs on GitHub.
- **GitHub:** Source repository host, App authorization provider, webhook emitter, and PR review/merge system of record.
- **Omega Runtime (`future-agi/omega`):** TypeScript durable agent runtime (`Node >= 22.18.0`, stock `omega serve --run-store-url`) owning multi-step workflows, agent teams, handoffs, `SubagentSupervisor` (via Control-Plane Tirion sandbox bridge), and `after_superstep` checkpoints persisted to PostgreSQL `omega_studio.*` ([ADR-009](../decisions/ADR-009-omega-execution-ownership.md), [ADR-013](../decisions/ADR-013-durable-workflow-state-and-postgresql.md)).
- **Tirion (`tirioncode/tirion`):** Sonar's coding agent invoked headless (`tirion --prompt ... --format result-json`) by Omega inside an isolated code-gen container strictly within `RemediationPlan.allowed_paths` ([ADR-011](../decisions/ADR-011-tirion-supervised-coding-worker.md)).
- **SonarQube Cloud:** Authoritative external Quality Gate for Caretaker's own `main` branch and target-repository PR readiness, plus issue discovery via SonarQube MCP Server / REST API ([ADR-012](../decisions/ADR-012-sonarqube-quality-gate-authority.md)).
- **LLM Providers & `LLMGateway`:** External/local inference APIs accessed via Control-Plane `LLMGateway` (M5 enrichment), Omega provider registry, or Tirion's isolated provider config under `llm_consent_granted` and budget metering ([ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md)).
- **Deterministic Tools:** Offline Java analyzers (`SpotBugs`, `PMD`, `Checkstyle`, `JaCoCo`, `JavaStructuralChecks`), build tools (`Maven`/`Gradle`), test runners, and secret scanners executing inside `--network=none` `DockerSandboxAdapter`.

---

## 3. Logical Architecture & Layering

| Layer | Responsibilities | Implementation Status |
| --- | --- | --- |
| **Web Client** | Onboarding, repository settings, findings, health overview, run timelines, remediation evidence, audit view. | `M9 Planned` (`package.json` only): React + TypeScript ([ADR-003](../decisions/ADR-003-frontend-stack-evaluation.md)) |
| **Application API** | Authentication, workspace RBAC, GitHub App/OAuth callbacks, REST endpoints, HMAC webhook intake. | `M1–M5 Implemented`: Python 3.12 + FastAPI ([ADR-002](../decisions/ADR-002-backend-api-stack-evaluation.md)) |
| **Domain Modules** | Identity, GitHub, Repository, Scan, Analysis, Findings, Policy, Agent Facade, Sandbox, Verification, Remediation, PR, Audit. | `M1–M5 Core Implemented`; `remediation`/`verification`/`PRPublisher` planned (`M7`–`M8`) |
| **Omega Agent Runtime** | Durable multi-step workflows, `after_superstep` checkpoints, agent teams, handoffs, nightly epoch scheduling, CLI supervision. | `PROPOSED (M6)`: TypeScript Omega Runtime (`Node >= 22.18`) + `omega-client` ([ADR-009](../decisions/ADR-009-omega-execution-ownership.md)) |
| **ARQ Background Queue** | Webhook buffering, Omega job submission, orphaned sandbox container reaping (`reap_orphaned_sandboxes_job`). | `M1–M5 Implemented`; scoped to dispatch/reaping in [ADR-010](../decisions/ADR-010-arq-and-omega-boundaries.md) |
| **Analysis Adapters** | Language/build detection, offline static analysis (SpotBugs/PMD/Checkstyle/JaCoCo/structural), finding normalization. | `M4–M5 Implemented`: Java-first (`saas-subscription-billing-backend`) |
| **LLM Gateway** | Provider abstraction, prompt versioning, strict JSON schema validation, secret scrubbing, token/cost metering. | `M5 Implemented` (`GeminiLLMGateway` / `MockLLMGateway`); aligned with Omega/Tirion in [ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md) |
| **Coding Worker (Tirion)** | Headless bounded code generation (`tirion --prompt ... --format result-json`) supervised by Omega inside isolated container. | `PROPOSED (M7)`: [ADR-011](../decisions/ADR-011-tirion-supervised-coding-worker.md), [ADR-015](../decisions/ADR-015-sandbox-isolation-for-agent-execution.md) |
| **Quality Gate (SonarQube)** | Authoritative external Quality Gate (`SONAR_QUALITY_GATE`) on `main` and target PRs + issue feed via SonarQube MCP/API. | `PROPOSED (M6–M7)`: [ADR-012](../decisions/ADR-012-sonarqube-quality-gate-authority.md) |
| **Execution Service** | Ephemeral Docker sandbox lifecycle, pinned SHA checkout (`egress-proxy`), resource/network limits, artifact capture, cleanup. | `M4–M5 Implemented`: `DockerSandboxAdapter` ([ADR-005](../decisions/ADR-005-ephemeral-sandbox-isolation.md), [ADR-015](../decisions/ADR-015-sandbox-isolation-for-agent-execution.md)) |
| **GitHub Integration** | App installation tokens, repo metadata, webhook verification & dedupe; branch push & PR creation (`M8`). | `M3 Implemented` (auth/webhooks); `PRPublisher` planned (`M8`) ([ADR-008](../decisions/ADR-008-github-app-least-privilege-and-pr-delivery.md)) |
| **Persistence** | Workspace-scoped product truth (`ScanRun`, `Finding`, `AgentRun`, `AuditEvent`) + persisted Omega checkpoints (`M6`). | `M1–M5 Implemented`: PostgreSQL 16 (`0001_initial_schema.py`) ([ADR-006](../decisions/ADR-006-postgresql-and-workspace-tenancy.md), [ADR-013](../decisions/ADR-013-durable-workflow-state-and-postgresql.md)) |
| **Object Storage** | Redacted verification logs, test/coverage reports, bounded patch bundles with TTL lifecycle. | `M5 Config Ready` (`local` mode); `ArtifactStore` implementation planned (`M7`) |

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
| **Agent Orchestrator Facade (`packages/agent_orchestrator`)** | Control-Plane `LLMGateway` (consent, redaction, budgets), `OmegaWorkflowClient` bridge (`omega-client`), correlation mapping. | Maintaining a competing Python workflow state machine or direct host shell access. |
| **Omega Agent Runtime (`omega-runtime/`)** | Durable multi-step workflow progression (`omega serve`), `after_superstep` checkpoints in `omega_studio.*`, agent handoffs, `SubagentSupervisor` coordination. | Workspace RBAC, policy override decisions, Docker socket access (`/var/run/docker.sock`), GitHub `.pem` access, or running untrusted `mvn test` on host. |
| **Tirion Worker (`TirionSBX`)** | Bounded headless code editing (`tirion --prompt`) strictly inside `allowed_paths` for an approved `RemediationPlan`. | Direct host access, GitHub write tokens, widening `allowed_paths`, or declaring verification passed. |
| **SonarQube Authority** | External Quality Gate (`SONAR_QUALITY_GATE`) evaluation on `main` & target PRs + SonarQube issue query results. | Overriding deterministic `DIFF_POLICY` / `SECRET_SCAN` failures or relaxing gate thresholds. |
| **Sandbox Manager (`DockerSandboxAdapter`)** | Provisioning isolated Docker sandboxes, executing allowlisted offline commands, collecting redacted artifacts, guaranteed cleanup. | Workspace authorization decisions or long-lived secret storage. |
| **ARQ Worker (`apps/worker`)** | Fast intake job dispatch into Omega, orphaned container reaping (`reap_orphaned_sandboxes_job`), lightweight infra tasks. | Competing multi-step workflow state machine or synchronous host execution of repo code. |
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

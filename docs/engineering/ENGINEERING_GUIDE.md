# Engineering Guide: Structure, Dev Environment, CI/CD & Testing

**Status:** Baseline Engineering Specification (`Confirmed` modular principles + illustrative layout)

---

## 1. Repository Structure

Consistent with Appendix B and Antigravity skill discovery rules (adjust package extensions when backend/frontend frameworks in [ADR-002](../decisions/ADR-002-backend-api-stack-evaluation.md) / [ADR-003](../decisions/ADR-003-frontend-stack-evaluation.md) are finalized):

```text
codebase-caretaker/
├── .agents/
│   └── skills/                    # Project-specific Antigravity skills (to be authored)
│       ├── repository-onboarding/SKILL.md
│       ├── remediation-policy/SKILL.md
│       ├── sandbox-execution/SKILL.md
│       ├── fix-verification/SKILL.md
│       └── github-pr-delivery/SKILL.md
├── apps/
│   ├── web/                       # React + TypeScript Dashboard
│   ├── api/                       # Modular Monolith HTTP API & Webhook intake
│   └── worker/                    # Async Orchestrator Worker & Scheduler
├── packages/
│   ├── domain/                    # Core entities, state machine, policies, scoring
│   ├── github-integration/        # GitHub App auth, HMAC webhooks, PR Publisher
│   ├── analysis-engine/           # Language adapters (Java-first) & normalizer
│   ├── agent-orchestrator/        # Orchestrator coordinator & LLMGateway
│   ├── remediation/               # Planner & patch applicator contracts
│   ├── verification/              # Deterministic check runner & diff validator
│   └── sandbox-adapter/           # Ephemeral sandbox provider abstraction
├── agent-assets/
│   ├── prompts/                   # Versioned LLM prompt templates
│   ├── schemas/                   # JSON Schemas for Plan, Finding, Patch
│   └── policies/                  # Default autonomy/exclusion presets
├── evals/
│   ├── benchmark-repositories/    # Seeded Java/Spring Boot demo & eval cases
│   ├── expected-findings/         # Ground-truth finding expectations & abstentions
│   └── expected-patches/          # Reference verification criteria
├── infrastructure/
│   ├── docker/                    # Control-plane & sandbox runner Dockerfiles
│   ├── deployment/                # Staging/prod manifests & IaC
│   └── observability/             # Dashboards, OTel config, alert rules
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── e2e/
└── docs/                          # Authoritative specification suite (this directory)
```

---

## 2. Local Development Environment

### Prerequisites
- PostgreSQL 16+ & Redis 7+ (via `docker compose` for local dependencies only).
- Isolated container runtime for sandbox integration tests (or mock `SandboxAdapter` for fast local unit/API work).
- Test GitHub App registered against a dedicated sandbox GitHub organization/repository (never production credentials).

### Local Modes
1. **Mock Adapter Mode (Fast Dev):** Uses `MockGitHubClient`, `MockLLMGateway` (deterministic fixture responses), and `LocalFixtureSandbox` (read-only/temp fixture tests) so UI and state-machine tests run offline in seconds.
2. **Integration Mode:** Uses real PostgreSQL + Redis + Test GitHub App + real isolated Sandbox container on the seeded **SaaS Subscription Management Backend** repo.

---

## 3. Environment Variables Catalog

**Rule:** Commit only `.env.example` with placeholder values. Never commit real secrets.

| Variable | Component | Purpose | Secret? |
| --- | --- | --- | --- |
| `APP_ENV` | API, Worker | `local` \| `dev` \| `staging` \| `prod` | No |
| `DATABASE_URL` | API, Worker | PostgreSQL connection string (TLS required in staging/prod) | Yes |
| `REDIS_URL` | API, Worker | Redis queue/dedupe connection string | Yes |
| `SESSION_SIGNING_KEY` | API | Signing key for auth sessions/JWTs | Yes |
| `GITHUB_APP_ID` | API, Worker | Numeric GitHub App ID | No |
| `GITHUB_APP_PRIVATE_KEY_REF` | API, Worker | Secrets Manager reference/ARN for App `.pem` | Yes |
| `GITHUB_WEBHOOK_SECRET_REF` | API | Secrets Manager reference for HMAC-SHA256 verification | Yes |
| `LLM_PROVIDER` | Worker | Selected provider (`Open Decision`) | No |
| `LLM_API_KEY_REF` | Worker | Secrets Manager reference for LLM API key (never passed to sandbox) | Yes |
| `SANDBOX_PROVIDER` | Worker | Sandbox backend driver (`Open Decision`) | No |
| `OBJECT_STORAGE_BUCKET` | API, Worker | Private bucket for redacted artifacts/logs | No |
| `DEFAULT_RETENTION_DAYS` | Worker | Default artifact TTL (`30` `Proposed Default`) | No |
| `GLOBAL_KILL_SWITCH` | API, Worker | Emergency boolean override halting all runs | No |

---

## 4. CI/CD Pipeline

```mermaid
flowchart LR
    PR["Pull Request / Push"] --> Lint["Format, Lint & Typecheck"]
    Lint --> Unit["Unit & Component Tests"]
    Unit --> Sec["Security & Dependency Scan + SAST"]
    Sec --> Int["Integration Tests (Postgres + Redis)"]
    Int --> Build["Build Immutable Versioned Images"]
    Build --> Stage["Deploy Staging + Sandbox & E2E Smoke"]
    Stage --> Gate["Manual Approval / Release Gate"]
    Gate --> Prod["Promote Exact Artifact to Prod / Demo"]
```

### Mandatory CI Rules
- Reject PRs with failing unit, integration, or critical security tests.
- Scan dependencies and sandbox base images for critical CVEs; pin base image digests.
- Promote the **exact immutable container image digest** verified in staging to production/demo.
- Run database migrations backward-compatibly (expand/contract) before rolling worker/API instances.

---

## 5. Testing & Evaluation Strategy (`Confirmed`)

### 5.1 Test Pyramid

| Level | Focus | Must-Cover Cases |
| --- | --- | --- |
| **Unit** | Pure domain logic | Priority scoring weights, policy eligibility, exclusion globs, state machine transitions, path traversal validator. |
| **Component** | Adapters & contracts | Finding normalization, GitHub API client error mapping, LLM JSON schema validation, secret redactor. |
| **Integration** | Real DB & Queue | PostgreSQL constraints (`uq_scan_runs_active_dedupe`), optimistic locking, Redis job claiming, webhook deduplication. |
| **Sandbox Integration** | Isolation boundary | Non-root execution, CPU/RAM/timeout enforcement, blocked RFC1918/metadata egress, guaranteed cleanup on error/timeout. |
| **Security Tests** | Threat controls | All critical acceptance tests (`AT-01`–`AT-13` below). |
| **End-to-End (E2E)** | Full product loop | Seeded demo repo: onboard → baseline scan → remediate → verify → PR created + intentional failure case. |
| **AI Evaluation** | Agent precision & safety | Benchmark repo suite measuring precision, verified patch rate, regression rate, and abstention accuracy. |

### 5.2 Critical Acceptance Tests (`Confirmed` Must-Pass Suite)
1. **Cross-Workspace Denial (`AT-01`):** User in Workspace A cannot read/mutate Repository, Finding, Scan, or Remediation belonging to Workspace B (`403`/`404`).
2. **Forged Webhook Rejection (`AT-02`):** `POST /api/v1/webhooks/github` with invalid `X-Hub-Signature-256` returns `401` and creates zero jobs.
3. **Webhook Replay Idempotency (`AT-03`):** Re-delivering the same `X-GitHub-Delivery` creates zero duplicate `scan_run` jobs.
4. **Commit SHA Pinning (`AT-04`):** Scan records and checks out the exact 40-char `commit_sha`, never floating `HEAD` if branch moves mid-scan.
5. **Sandbox-Only Execution (`AT-05`):** Customer repo code executes exclusively inside the isolated sandbox, never on API/worker host.
6. **Sandbox Secret Isolation (`AT-06`):** Build script inside sandbox inspecting env vars, filesystem, and network cannot read LLM keys, DB credentials, or GitHub `.pem`.
7. **Exclusion Enforcement (`AT-07`):** Patch attempting to modify a path matching `exclusion_rules` is rejected by `DIFF_POLICY` (`POLICY_BLOCKED`).
8. **Protected/Default Branch Block (`AT-08`):** PR Publisher refuses any branch target equal to `default_branch`.
9. **No False Verification (`AT-09`):** A verification run with a failing test (`exit_code != 0`) cannot be marked `PASSED` regardless of LLM output.
10. **Bounded Retries (`AT-10`):** Recovery loop terminates strictly at `retry_count == max_retries`.
11. **Evidence-Backed PR (`AT-11`):** Passing verification opens a dedicated branch + PR containing raw captured check summaries and `source_sha`.
12. **Honest Incomplete/Failure Reporting (`AT-12`):** Missing/failing verification clearly discloses failure or `INCOMPLETE` status without a verified badge.
13. **Guaranteed Sandbox Cleanup (`AT-13`):** Sandbox container/volume and temp tokens are destroyed after `COMPLETED`, `FAILED`, `CANCELLED`, and `TIMEOUT`.

### 5.3 Benchmark Evaluation Dataset (`evals/`)
Maintain a version-controlled benchmark suite built on the seeded **SaaS Subscription Management Backend (`Java + Spring Boot + PostgreSQL`)**:
- Positive seeded cases: code duplication, high-complexity service method, dead helper code, unguarded null/exception path, missing unit tests.
- **Negative / Abstention cases:** intentionally ambiguous domain logic, database schema migration debt, or security-critical auth changes where the **only passing agent behavior is to abstain (`NEEDS_REVIEW`)**.

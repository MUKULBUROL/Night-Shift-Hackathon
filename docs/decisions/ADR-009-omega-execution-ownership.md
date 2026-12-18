# ADR-009: Omega Adoption and Durable Workflow Execution Ownership

- **Status:** Accepted (Approved by Product Owner 2026-12-18; PoC Verified)
- **Date:** 2026-12-18
- **Amends / Extends:** [ADR-001](ADR-001-modular-monolith-and-async-workers.md), [ADR-004](ADR-004-hybrid-deterministic-llm-orchestration.md)
- **Related Open Decisions:** `OD-05`, `OD-15`

## Context

The WeMakeDevs Night Shift Hackathon mandates that AI agents run on **Omega** (`future-agi/omega`), execute unattended for at least 6 hours with logs, and pass a live "pull-the-plug" crash-recovery test without repeating completed side effects.

Our verified M1–M5 baseline runs scans via FastAPI + ARQ (`apps/worker/main.py`) calling `execute_scan_run()` synchronously within an ARQ job, with no mid-run superstep checkpoints, no `worker_lease_expires_at` reclamation loop, and no implemented remediation/verification workflow in `packages/agent_orchestrator`, `packages/remediation`, or `packages/verification`.

Investigation of `future-agi/omega` establishes that Omega's agent runtime, workflow definitions (`defineWorkflow()`, `toolStep()`, `createOmega()`), `DurableRunController`, `defineTeam`, and `SubagentSupervisor` live in **TypeScript (Node.js >= 22.18.0)** (`@future-agi/omega`, `@future-agi/omega-core`, `@future-agi/omega-sdk`, `@future-agi/omega-memory`), while Python integrates over HTTP/SSE via the official zero-dependency `omega-client` PyPI package (`omega_client`, v1.5.0) against `omega serve`.

An isolated PoC (`/tmp/caretaker-omega-poc/POC_REPORT.md`) verified that **stock `omega serve`** (configured via `omega.studio.json`) supports `defineWorkflow()`, `toolStep()`, and `createOmega()`, persists workflow runs and superstep checkpoints natively in PostgreSQL via `--run-store-url`, and communicates cleanly with Python `omega-client==1.5.0` without requiring a custom HTTP/SSE wrapper.

## Options Considered

| Criterion | Option A: Omega Owns Long-Running Agent Workflows (FastAPI Control Plane + Omega Runtime) | Option B: ARQ Owns Workflow State Machine & Delegates Leaf Calls to Omega | Option C: Replace FastAPI + Python Control Plane with TypeScript Omega Server |
| --- | --- | --- | --- |
| **Competes with Second State Machine?** | No — Omega owns multi-step workflow transitions and checkpoints; PostgreSQL persists product entities & checkpoint snapshots. | Yes — ARQ/Python tracks one state machine while Omega tracks another, risking split-brain state on crash. | No, but throws away all verified M1–M5 code. |
| **Night Shift Compliance** | High — multi-agent teams (`Planner -> Solver -> Verifier`), `DurableRunWorker`, crash checkpoints, and CLI subagent supervision run natively on Omega. | Weak — Omega used only as a leaf LLM wrapper rather than the agent runtime. | High, but unnecessary rewrite. |
| **Migration Cost** | Moderate — add a Node 22.18+ Omega runtime service (`omega-runtime/`) and `omega-client` bridge in `packages/agent_orchestrator`. | Low initial, high long-term reconciliation debt. | Unacceptable — discards 66 type-checked Python files and 69 passing tests. |
| **Python / DB Integration** | Clean — FastAPI/PostgreSQL remain product source of truth; Omega `onEvent` / tool callbacks persist checkpoints and product state via internal API or PostgreSQL store. | Clean, but loses Omega's native superstep recovery. | Requires rewriting SQLAlchemy/Alembic/GitHub App/Docker adapters in TS. |

## Proposed Decision

Adopt **Option A**:
1. **FastAPI + PostgreSQL** remain the Control Plane API, RBAC/tenancy boundary, GitHub App integration, and product-level source of truth (`public.*`).
2. **Stock `omega serve` Runtime (Node.js >= 22.18.0)** owns all **long-running, multi-step durable agent workflows** (`defineWorkflow()`, `toolStep()`, `createOmega()`, `omega.studio.json`) with PostgreSQL run/checkpoint persistence enabled via `--run-store-url`.
3. **Python integration without a custom wrapper:** Python communicates with stock `omega serve` over HTTP/SSE via `omega-client==1.5.0` (`connect()`, `threads.create(graph_id=...)`, `runs.create(..., durability="sync", idempotency_key=...)`, `runs.get()`, `runs.checkpoints()`, `runs.continue_run()`, `runs.join()`, `runs.stream()`), without needing a custom Node HTTP/SSE wrapper in the tested configuration ([ADR-013](ADR-013-durable-workflow-state-and-postgresql.md)).

## Verified PoC Baseline & Runtime Requirements

Evidence source: `/tmp/caretaker-omega-poc/POC_REPORT.md` (status: **PASS**, isolated temp environment):
- **Verified Versions:** Node.js `v22.24.0` (isolated tarball; WSL global remains `v20.20.2`), Python `3.12.3`, `postgres:16-alpine`, `@future-agi/omega@1.5.0`, `@future-agi/omega-core@1.5.0`, `@future-agi/omega-sdk@1.5.0`, `omega-client==1.5.0`, `pg@^8.23.1`.
- **Verified Stock Entrypoints:** `omega serve --run-store-url postgresql://...?sslmode=disable` loaded `omega.studio.json` (`defineWorkflow`, `toolStep`, `createOmega`) and internally delegated to `app.runWorkflow` / `app.resumeWorkflow`.

## Consequences

- **Positive:** Preserves all verified M1–M5 Python infrastructure (FastAPI, PostgreSQL, GitHub App auth, `DockerSandboxAdapter`, Java static analyzers, `LLMGateway`) and eliminates the need to build/maintain a custom Node HTTP/SSE wrapper around Omega workflows.
- **Negative / Operational Limitations (Verified in PoC):**
  1. **Node.js `>= 22.18.0` required:** WSL currently runs `v20.20.2`, so dev/Docker requires Node `v22.24.0+` (isolated install or container runtime).
  2. **Explicit `sslmode` required:** `omega serve --run-store-url` requires `?sslmode=...` (e.g., `?sslmode=disable` for local containers).
  3. **No symlinked `node_modules`:** `omega serve` rejects symlinked `node_modules`, requiring real package directories in isolated deployments/containers.
  4. **Local Studio SQLite sidecar still created:** Even with `--run-store-url`, `omega serve` writes non-run Studio metadata to `.omega/serve/studio.sqlite`.
  5. **`/studio/v1/crons` unsupported with `--run-store-url`:** Cron scheduling through stock `/studio/v1/crons` is explicitly refused when PostgreSQL run storage is enabled (`OD-18`, [ADR-010](ADR-010-arq-and-omega-boundaries.md)).
  6. **~30s runtime lease expiry on `SIGKILL` + tool idempotency annotation:** Resuming after a crash waits for lease transition `running -> interrupted` and requires `annotations: { idempotent: true }` on tools that could be interrupted mid-flight ([ADR-014](ADR-014-crash-recovery-and-idempotency.md)).
  7. **Authenticated bridge still needed:** Omega workflow tools still require an authenticated internal bridge to Caretaker services (`SandboxAdapter`, `GitHubRepositoryProvider`, `public.*` DB).

## Open Questions

- Should Omega tools invoke `SandboxAdapter`, `GitHubRepositoryProvider`, and Caretaker product DB mutations via an authenticated Control-Plane internal callback API, and what DB role/isolation separates `omega_studio.*` from `public.*`? (Tracked in `OD-15`.)
- Who owns scheduled/nightly scan triggers now that `/studio/v1/crons` is unavailable with `--run-store-url`? (Tracked in `OD-18`.)

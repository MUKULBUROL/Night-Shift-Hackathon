# ADR-010: ARQ and Omega Responsibility Boundaries

- **Status:** Accepted (Approved by Product Owner 2026-12-18; OD-18 Choice A Adopted)
- **Date:** 2026-12-18
- **Amends / Extends:** [ADR-001](ADR-001-modular-monolith-and-async-workers.md), [ADR-009](ADR-009-omega-execution-ownership.md)
- **Related Open Decisions:** `OD-05`, `OD-15`, `OD-18`

## Context

Codebase Caretaker currently uses **ARQ + Redis** (`apps/worker/main.py`) for asynchronous background jobs (`noop_health_job`, `repository_reconnaissance_job`, `run_repository_scan_job`, `github_webhook_event_job`, `reap_orphaned_sandboxes_job`). Adopting Omega ([ADR-009](ADR-009-omega-execution-ownership.md)) introduces Omega's workflow execution (`omega serve` / `AgentWorkflowRunner`). Running two competing orchestration engines over the same `AgentRun` lifecycle would create race conditions, duplicate retries, and split-brain state.

An isolated PoC (`/tmp/caretaker-omega-poc/POC_REPORT.md`) also uncovered a critical boundary constraint in stock Omega (`@future-agi/omega@1.5.0`):
- **Stock `omega serve` refuses `/studio/v1/crons` when `--run-store-url` (PostgreSQL run store) is enabled** (`SERVE_CRONS_RUN_STORE_URL_REFUSAL = "crons are not yet supported with --run-store-url"`).
- Therefore, the earlier assumption that stock `omega serve` with PostgreSQL run storage can natively own scheduled cron triggers does **not** hold as currently configured; scheduled scan ownership remains an open decision (`OD-18`).

## Options Considered

1. **ARQ for Infrastructure Dispatch & Maintenance + Omega for Agent Workflows (Recommended):**
   - **ARQ + Redis Owns:** Non-blocking API/webhook intake buffering (`POST /api/v1/webhooks/github`, `POST /api/v1/repositories/{id}/scans`), idempotent dispatch/submission into Omega (`omega_client` `threads.create(graph_id=...)` + `runs.create(..., idempotency_key=...)` — noting `entryId` cannot be repeated in `runs.create` when `thread_id` is passed), periodic sandbox container reaping (`reap_orphaned_sandboxes_job`), and dead-letter/artifact cleanup.
   - **Omega Owns:** All multi-step agent workflow execution, `after_superstep` checkpoints in `omega_studio`, agent-to-agent handoffs, bounded repair loops, and Tirion CLI supervision.
   - *(Note: Nightly/scheduled scan triggering is separated into `OD-18` because `/studio/v1/crons` is unsupported with `--run-store-url`.)*
2. **Eliminate ARQ Completely (API calls Omega directly):**
   - Simpler process count, but couples webhook `202 Accepted` latency directly to Omega HTTP availability and loses Redis-backed sandbox reaper scheduling and existing verified M2 webhook dispatch tests.
3. **ARQ Executes Individual Workflow Steps Manually:**
   - Reinvents durable workflow orchestration in Python and fails Night Shift's requirement that agents run on Omega.

## Proposed Decision

Adopt **Option 1**: retain ARQ strictly as the lightweight **control-plane dispatch and infrastructure maintenance queue**, and prohibit ARQ from implementing multi-step agent orchestration state transitions. Once ARQ (or API) submits a run to Omega under a stable `idempotency_key`, **Omega owns workflow step progression and superstep checkpoints** until terminal completion. Crash recovery checks (`runs.get()`, `runs.continue_run()` after runtime lease expiry) and scheduled-scan ownership (`OD-18`) must follow the explicit open decisions before M6 implementation.

## Consequences

- **Positive:** Zero rewrite of verified M2 webhook intake (`test_at02_at03_webhooks.py`, `test_phase1_security_fixes.py`); clean separation between fast queue intake/reaping and multi-minute/multi-hour durable agent workflows; single workflow state authority.
- **Negative:** Requires clear correlation ID propagation (`request_id`, `workspace_id`, `agent_run_id`, `omega_thread_id`, `omega_run_id`) across API → ARQ → Omega → Sandbox, plus an explicit scheduling resolution (`OD-18`) because `/studio/v1/crons` cannot be used with `--run-store-url`.

## Open Questions (OPEN DECISIONS)

- **OD-18 — Scheduled Scan Orchestration Ownership under `--run-store-url` (Unresolved):** Because stock `omega serve --run-store-url` explicitly rejects `/studio/v1/crons`, scheduled/nightly scan triggering requires a Product Owner decision among these trade-offs:
  - *Choice A (ARQ Scheduler -> `omega serve` via `omega-client`):* ARQ cron evaluates `RepositorySettings.scan_schedule_cron` / epoch deduplication in PostgreSQL and dispatches durable runs via `omega-client` (`idempotency_key`). *Trade-off:* Uses proven M1–M5 Redis/ARQ + Postgres without custom Omega code, but requires careful epoch deduplication in Python/Postgres (`RepositorySettings.scan_schedule_cron` currently has no execution loop) and cleanly splits "trigger" (ARQ) from "workflow execution" (Omega).
  - *Choice B (Separate Node.js Scheduler Component using Omega `DurableRunDueTaskScheduler`):* Keep scheduling in Omega Node runtime alongside `omega serve`, bypassing `/studio/v1/crons`. *Trade-off:* Keeps scheduling in Node/Omega, but requires custom TypeScript scheduler wiring, verifying compatibility with `omega_studio` tables, and coordinating multi-process leases.
  - *Choice C (Custom Node.js Omega Host Service):* Replace stock `omega serve` with a custom Node.js service exposing workflow + cron endpoints. *Trade-off:* Full control over HTTP/cron/checkpoints, but forfeits the simplicity of stock `omega serve --run-store-url` verified in the PoC and adds significant custom runtime maintenance.
- Confirm whether `repository_reconnaissance_job` (fast single-step onboarding) stays an ARQ job or is wrapped as step 1 of an Omega onboarding/scan workflow.

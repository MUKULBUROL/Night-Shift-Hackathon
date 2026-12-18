# ADR-013: Durable Workflow State and PostgreSQL Ownership

- **Status:** Accepted (Approved by Product Owner 2026-12-18; PoC Verified)
- **Date:** 2026-12-18
- **Amends / Extends:** [ADR-006](ADR-006-postgresql-and-workspace-tenancy.md), [ADR-009](ADR-009-omega-execution-ownership.md)
- **Related Open Decisions:** `OD-05`, `OD-15`

## Context

Codebase Caretaker already defines a normalized PostgreSQL schema (`0001_initial_schema.py`, `public.*`) owning product entities (`Workspace`, `Repository`, `ScanRun`, `Finding`, `FindingOccurrence`, `AgentRun`, `Remediation`, `RemediationPlan`, `VerificationRun`, `VerificationCheck`, `PullRequestRecord`, `AuditEvent`, `UsageRecord`).

Earlier documentation assumed a custom `onEvent` saver (`workflow.checkpointed`) writing to a custom `omega_workflow_checkpoints` table alongside manual `AgentWorkflowRunner.resume()` calls. An isolated PoC (`/tmp/caretaker-omega-poc/POC_REPORT.md`) established that **stock `omega serve --run-store-url postgresql://...?sslmode=...`** natively manages PostgreSQL-backed workflow run storage and superstep checkpoints in its own **`omega_studio` PostgreSQL schema (44 tables)**, while still creating `.omega/serve/studio.sqlite` locally for non-run Studio metadata. Using separate local files alone without PostgreSQL run persistence would create split-brain state across restarts or multi-worker deployments and violate [DATABASE_SCHEMA.md §2](../database/DATABASE_SCHEMA.md).

## Options Considered

1. **Dual-Schema Single PostgreSQL Database (`public.*` Product State + `omega_studio.*` Omega State) (Recommended):**
   - **Application DB (`public.*`) owns** all Caretaker product entities (`Workspace`, `Repository`, `ScanRun`, `Finding`, `FindingOccurrence`, `AgentRun`, `Remediation`, `VerificationRun`, `PullRequestRecord`, `AuditEvent`, `UsageRecord`) and workspace RBAC/tenancy.
   - **Omega Studio Schema (`omega_studio.*`) owns** Omega workflow execution state (`studio_runs`, `studio_run_events`, `studio_threads`, `studio_runtime_leases`, `studio_idempotency`, `omega_workflow_runs`, etc.), persisted `after_superstep` checkpoints (`last_checkpoint_id`, `checkpoints_json`, `superstep`, `nextNodeIds`), and runtime lease state via stock `omega serve --run-store-url`.
   - Python correlates `agent_runs` (`omega_thread_id`, `omega_run_id`) with `omega_studio` via `omega-client` (`threads.create()`, `runs.create()`, `runs.get()`, `runs.checkpoints()`, `runs.continue_run()`), keeping direct SQL/service boundaries separate.
2. **Custom `omega_workflow_checkpoints` Table + Custom Node `onEvent` / `resume()` Wrapper:**
   - Avoids `omega_studio` schema coupling, but duplicates functionality already built into stock `omega serve --run-store-url` and requires maintaining a custom HTTP/SSE wrapper.
3. **Omega Local SQLite / JSON Files (`FileWorkflowRunStore` / `SqliteDurableRunStore`) Separate from PostgreSQL:**
   - Simpler for single-container demos, but creates two databases (`runs.sqlite` vs PostgreSQL) that can drift on crash and violates [DATABASE_SCHEMA.md §2](../database/DATABASE_SCHEMA.md) ("Persist all workflow state transitions in PostgreSQL").

## Proposed Decision

Adopt **Option 1** (pending Product Owner confirmation of schema ownership boundaries):
1. **Single PostgreSQL instance, separated schemas:** Caretaker product entities stay in `public.*`, while stock `omega serve --run-store-url` owns PostgreSQL-backed workflow runs and superstep checkpoints in **`omega_studio.*`** (with local `.omega/serve/studio.sqlite` treated strictly as ephemeral non-run Studio metadata and optional `runs/night-shift.log` mirrored for hackathon observability).
2. **Python client checkpoint inspection & continuation:** Python inspects checkpoints via `omega-client` (`runs.checkpoints(run_id)`) and resumes interrupted runs via `runs.continue_run(run_id)`, projecting workflow progress back into `AgentRun` and product tables rather than querying `omega_studio.*` tables mutably from application routes.
3. **Correlation & deduplication in M6 migration (`0002_*`):** Add `agent_runs.omega_thread_id` and `agent_runs.omega_run_id` plus a unique constraint on `finding_occurrences(finding_id, scan_run_id)` so resumed scans cannot insert duplicate occurrences.
4. **Strict access boundaries:** Omega must never write directly to Caretaker's workspace-scoped `public.*` tables bypassing `workspace_id` ownership checks (product mutations route through authenticated Control-Plane services/endpoints), and Caretaker must treat `omega_studio.*` as Omega-owned internal runtime state accessed via `omega-client` (or read-only observability if needed).

## Consequences

- **Positive:** Eliminates the need for a custom `CheckpointSaver` + custom Node HTTP/SSE wrapper in M6; reuses Omega's verified 44-table `omega_studio` PostgreSQL persistence (`studio_runs`, `studio_run_events`, `studio_threads`, `studio_runtime_leases`, `studio_idempotency`, `omega_workflow_runs`); preserves strict tenant/RBAC isolation in Caretaker's `public.*` tables.
- **Negative / Operational Notes:** Stock `omega serve` still writes non-run metadata to `.omega/serve/studio.sqlite`, requires explicit `sslmode=...` in `--run-store-url`, and disables `/studio/v1/crons` when `--run-store-url` is set ([ADR-010](ADR-010-arq-and-omega-boundaries.md)). Existing docs mentioning a custom `omega_workflow_checkpoints` table (`DATABASE_SCHEMA.md`, `LLD.md`, `OPERATIONS_AND_RUNBOOKS.md`) will need reconciliation if Option 1 is approved.

## Open Questions

- Define the exact database role/credential and access boundary between Caretaker (`public.*`) and `omega serve` (`omega_studio.*`) — e.g., dedicated PostgreSQL role restricted to `omega_studio` for `omega serve`, and read-only vs. `omega-client`-only access from Python — plus how `AgentRun` status synchronization is kept consistent when `omega_studio` holds the authoritative run/checkpoint state (tracked in `OD-15`).
- Confirm whether `omega_studio.*` replaces the previously drafted `omega_workflow_checkpoints` table in M6, or whether a summary mirror in `public.*` is still desired for UI/reporting queries.

# ADR-014: Pull-the-Plug Crash Recovery and Idempotency Boundaries

- **Status:** Accepted (Approved by Product Owner 2026-12-18; PoC Verified)
- **Date:** 2026-12-18
- **Amends / Extends:** [ADR-004](ADR-004-hybrid-deterministic-llm-orchestration.md), [ADR-013](ADR-013-durable-workflow-state-and-postgresql.md)
- **Related Open Decisions:** `OD-15`

## Context

Night Shift requires every submission to pass a live **pull-the-plug test** (and judges re-run it on finalists):
> *"Stop your program in the middle of a job, as if it crashed, then start it again. Your agents should carry on from their last saved step without redoing work they already finished."*

Inspecting `future-agi/omega`'s workflow implementation and verifying it in an isolated PoC (`/tmp/caretaker-omega-poc/POC_REPORT.md`) established concrete crash-recovery guarantees and constraints under stock `omega serve --run-store-url`:
- Omega persists `after_superstep` checkpoints in PostgreSQL (`omega_studio`) after each superstep completes.
- **Verified `SIGKILL` recovery timeline (PoC):** With a 3-step workflow (`step1` -> `step2` -> `step3`), `SIGKILL` terminated `omega serve` (`PID=32300`) while `step3` was in flight (`superstep=2`, `nextNodeIds=['step3']`, 3 checkpoints saved). After restarting `omega serve` (`PID=32499`), calling `continue_run()` **did not repeat `step1` or `step2`** and resumed directly into `step3`, finishing with `status=succeeded` and `checkpoint_count=6`.
- **Runtime lease expiry delay:** Immediately after restart, the crashed run remained in `status=running` in `omega_studio.studio_runs` while its prior runtime lease remained unexpired (`+0.05s` to `+20.36s` across 11 polls). Calling `continue_run()` during this window fails with HTTP `409 ConflictError`. Once the runtime lease expired (~22.41s post-restart / ~30s post-crash in the PoC), Omega automatically transitioned the run from `running` to `interrupted`, after which `continue_run()` succeeded.
- **At-least-once replay & interrupted tool rule:** Any superstep/tool in flight during `SIGKILL` can re-execute on resume (`at-least-once`, NOT `exactly-once`). Moreover, Omega fails resume on any durable tool step left in `started` state (`"Durable tool step ... is started; its external effect is indeterminate, so Omega will not execute it again."`) **unless** the tool explicitly sets `annotations: { idempotent: true }` and enforces an idempotent implementation.

Audit of our M5 codebase also identified two concrete idempotency gaps if a scan or remediation resumes mid-flight:
1. `packages/domain/scan_service.py` (`_persist_findings`) inserts `FindingOccurrence` rows without checking whether `(finding_id, scan_run_id)` already exists (risking duplicate occurrences on retry).
2. `ScanRun` has a partial unique index `uq_scan_runs_active_dedupe` on `(repository_id, commit_sha, scan_profile)` where `status NOT IN ('FAILED', 'CANCELLED')`, which blocks re-enqueuing an interrupted `ANALYZING` scan unless the recovery path resumes the existing `scan_run_id` / `agent_run_id` cleanly.

## Proposed Decision

Design every Omega workflow step with **one linear superstep per logical stage** (avoiding unrelated side effects in the same superstep), mark resumable durable tools with `annotations: { idempotent: true }`, and enforce **explicit idempotency keys / guards** at every external side-effect boundary:

| Superstep | Side Effect / Action | Idempotency & Crash-Safe Rule |
| --- | --- | --- |
| **1. Prepare & Checkout** | Provision Docker sandbox & clone pinned `commit_sha` | Declare `annotations: { idempotent: true }`; on resume after `SIGKILL`, `reap_orphaned_sandboxes` destroys any stale container labeled `caretaker.run_id=<agent_run_id>` before provisioning a fresh sandbox. |
| **2. Static Recon & Analysis** | Run SpotBugs/PMD/Checkstyle/JaCoCo + structural checks; optional LLM enrichment | Declare `annotations: { idempotent: true }`; purely read-only against target repo; output artifact keyed by `(scan_run_id, step)` or re-computed only if the superstep checkpoint was not saved. |
| **3. Persist Findings** | Upsert `Finding` & `FindingOccurrence` & `UsageRecord` | Declare `annotations: { idempotent: true }`; `Finding` already upserts on `(repository_id, fingerprint)`; add unique constraint on `finding_occurrences(finding_id, scan_run_id)` and an idempotent `UsageRecord` step key so replay after an interrupted superstep does not duplicate rows. |
| **4. Plan & Policy Gate** | Generate `RemediationPlan` & run `PolicyEvaluator` | Declare `annotations: { idempotent: true }`; keyed by `(remediation_id, plan_version)`; reuses persisted approved plan if already stored. |
| **5. Bounded Edit (Tirion)** | Run `tirion --prompt` inside isolated workspace & capture diff | Declare `annotations: { idempotent: true }` only with explicit clean-workspace policy; always starts from clean pinned `source_sha` + `git diff` artifact and saves `patch_hash` & redacted `patch_artifact_ref` at superstep completion. |
| **6. Deterministic Verification** | Run `DIFF_POLICY`..`BUILD` + `SONAR_QUALITY_GATE` | Declare `annotations: { idempotent: true }`; each verification attempt gets monotonic `attempt_number`; `VerificationRun` is immutable once written. |
| **7. GitHub Branch & PR Publish** | Push `caretaker/{id}-{slug}` & open PR | Declare `annotations: { idempotent: true }` only after application-level deduplication: check `pull_requests` (`remediation_id` UNIQUE) and GitHub open PRs for `head=owner:caretaker/{id}-{slug}` **before** creating a PR; use deterministic branch commit so re-run is idempotent. (Note: any external API call lacking an idempotency token requires an explicit policy decision before setting `annotations: { idempotent: true }`.) |
| **8. Morning Report** | Emit Night Shift summary & `runs/night-shift.log` | Keyed by `epoch_id` / `agent_run_id` so report is emitted once per run. |

On worker/Omega restart:
1. Recovery reconciler queries non-terminal `agent_runs` (`omega_run_id IS NOT NULL`) and checks status via `omega-client` (`runs.get(run_id)`).
2. Reaps any orphaned Docker containers for those runs (including stale containers left by `SIGKILL` — note `DockerSandboxAdapter._containers` is currently in-memory only, so label-based Docker reaping is required across restarts).
3. Accounts for Omega's **runtime lease expiry delay** (~30s post-crash / ~22.4s post-restart observed in the PoC): while the run reports `status=running` in `omega_studio.studio_runs`, `runs.continue_run(run_id)` returns `409 ConflictError` rather than silently succeeding; the reconciler backs off and polls rather than launching a duplicate `runs.create()` call.
4. Once `omega serve` automatically transitions the run from stale `running` to `interrupted`, the reconciler calls `runs.continue_run(run_id)` to resume from the latest `omega_studio` superstep checkpoint, skipping completed supersteps (`step1`/`step2` skipped in PoC) and re-running only the interrupted superstep (`step3` in PoC) under the tool idempotency policy above.

## Consequences

- **Positive:** Verified pull-the-plug recovery via stock `omega serve --run-store-url` + `runs.continue_run()` without repeating already-checkpointed supersteps; surfaces concrete lease-expiry timing (`409` backoff) and interrupted-tool `annotations: { idempotent: true }` requirements before M6 implementation; fixes latent M5 `FindingOccurrence` and `UsageRecord` duplication risks.
- **Negative:** Requires discipline to keep supersteps small (one side effect per superstep), explicit `annotations: { idempotent: true }` + application-level idempotency policies on every external-effect tool, and lease-expiry-aware recovery delays (~30s) in worker reconciliation.

---
name: omega-durable-workflows
description: Design and verify crash-safe Omega agent workflows, PostgreSQL checkpointing, epoch-deduplicated scheduling, human-approval handoffs, and pull-the-plug recovery for Codebase Caretaker without creating competing workflow state machines.
---

# Omega Durable Workflows & Recovery

## Authority & Non-Negotiable Rules
- **Single Workflow Authority:** Omega (`AgentWorkflowRunner` / `DurableRunWorker` in Node.js `>= 22.18.0`) owns multi-step durable agent state progression; Python connects via `omega-client` with explicit `idempotency_key`. Never build a parallel Python state machine (`ADR-009`, `ADR-010`).
- **PostgreSQL Checkpoint Truth:** Stock `omega serve --run-store-url` persists `after_superstep` checkpoints synchronously into PostgreSQL schema `omega_studio.*` (`ADR-013`). Correlate `agent_runs.omega_thread_id` / `agent_runs.omega_run_id` and never rely solely on in-memory checkpoints or local `.omega/` files.
- **At-Least-Once In-Flight Guarantee:** An in-flight superstep killed by `SIGKILL` re-runs upon `runs.continue_run(...)`. Keep **at most one side-effect stage per superstep**, declare `annotations: { idempotent: true }` on resumable workflow tools, and enforce deterministic idempotency keys on every external write (`FindingOccurrence`, `UsageRecord`, `RemediationPlan`, `PullRequestRecord`) (`ADR-014`).
- **Approval & Kill-Switch Boundaries:** High-risk routes must pause via `requireApproval` / HITL interrupts (`NEEDS_REVIEW`), and workspace/global kill switches must cancel active Omega runs (`runs.cancel`).

## Procedure
1. **Model Linear Supersteps:** Separate `prepare_and_analyze`, `persist_findings`, `plan_and_policy_gate`, `tirion_remediate`, `deterministic_verify`, `sonarqube_gate`, `publish_pr`, and `morning_report` into distinct supersteps.
2. **Enforce Idempotency Keys:** Pass stable keys (`scan:<scan_run_id>`, `remediation:<id>:attempt:<n>`, `<scheduleId>::<taskId>::<epochId>`) so retries/restarts never duplicate findings, charges, or PRs.
3. **Wrap CLI Workers Safely:** Supervise `tirion --in-process --ephemeral --shell-sandbox external --access-profile caretaker --prompt-permission-mode fail-on-ask --deny-tool shell --format result-json` via `SubagentSupervisor` → Control-Plane `DockerSandboxAdapter` bridge (`inheritEnv: false`, zero Docker socket in Omega runtime, never `LocalSandbox`) (`ADR-011`, `ADR-015`).
4. **Startup Crash Recovery:** On restart, reap orphaned `caretaker.managed=true` Docker containers, wait out Omega's runtime lease expiry (~30s, backing off on `409 ConflictError` while `status == "running"`), and call `omega-client` `runs.continue_run(omega_run_id)` once Omega transitions `running -> interrupted`.
5. **Log Night-Shift Runs:** Emit timestamped step transitions (`runs/night-shift.log`) without secrets for `>= 6h` unattended auditability.

## Verification Step
Run an automated pull-the-plug test (`AT-14`): interrupt an active workflow mid-step with `SIGKILL`, restart the runtime, and assert `completedNodeIds` are skipped cleanly and 0 duplicate database or GitHub records exist.

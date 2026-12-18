# Deployment, Observability, Cost Controls & Operational Runbooks

**Status:** Post-M5 Reconciled Operations Specification (`Confirmed` isolation & observability principles; `PROPOSED` Omega, Tirion & SonarQube runtime ops)

---

## 1. Deployment Architecture

```mermaid
flowchart TB
    Users["Users / Browser"] --> CDN["Edge TLS / Reverse Proxy"]
    GH["GitHub Webhooks"] --> CDN
    CDN --> Web["Web App Container"]
    CDN --> API["API Deployment (Modular Monolith)"]
    API --> PG[("PostgreSQL (Managed + PITR)")]
    API --> Redis[("Redis Queue / Cache")]
    Worker["ARQ Worker (Dispatch & Reaper)"] --> PG
    Worker --> Redis
    API & Worker -->|"omega-client (Bearer)"| Omega["Omega Runtime (Node >=22.18)"]
    Omega --> PG
    Omega --> Sonar["SonarQube Cloud & MCP"]
    Omega -->|"SubagentSupervisor"| TirionSBX["Tirion Container (LLM-Only Proxy)"]
    Worker --> Obj[("Private Object Storage (TTL)")]
    Worker --> Secrets["Secrets Manager / KMS"]
    Worker -->|"Isolated Provisioning API"| SBXPool["DockerSandboxAdapter (--network=none)"]
```

### Deployment Rules (`Confirmed`)
- Separate **Sandbox Execution Plane** (`DockerSandboxAdapter` `--network=none` and isolated Tirion code-gen container) from **Control Plane (API + ARQ + Omega Runtime)** at host and network levels.
- Ensure **Node.js `>= 22.18.0`** is installed for Omega (`omega serve`) and disable Tirion telemetry/trace uploads (`[telemetry] enabled = false`, `[traces] uploads_enabled = false`) in runtime containers.
- Maintain timestamped Night Shift logs in `runs/night-shift.log` (gitignored or sanitized of secrets) for `>= 6h` unattended soak verification and Morning Report generation.
- Keep deployment simple for MVP (single-region managed PaaS/containers; no Kubernetes/Kafka overhead unless scale requires it).

### Environments Matrix

| Environment | Purpose | Controls |
| --- | --- | --- |
| **Local** | Developer iteration | Mock adapters or local test sandbox; zero production secrets. |
| **Development** | Shared integration | Dedicated test GitHub App, seeded demo repo, isolated dev sandbox. |
| **Staging** | Release candidate & E2E | Production-like IAM, network egress policies, synthetic test repos only. |
| **Production / Demo** | Customer & judged demo | Secrets Manager, strict quotas, automated backups, active alerting, cleanup reaper. |

---

## 2. Observability & Monitoring (`Confirmed`)

### 2.1 Structured Logging Standard
Every log line (JSON) across API, Worker, and Sandbox Adapter must include:
- `timestamp` (UTC ISO-8601), `level`, `service`, `event_name`
- Correlation IDs: `request_id`, `workspace_id`, `repository_id`, `scan_id`, `agent_run_id`, `remediation_id`
- **Redaction Gate:** Never emit GitHub installation tokens, `.pem` keys, LLM API keys, session cookies, or full source file dumps in logs.

### 2.2 Core Metrics & Alerts

| Signal | Metrics Tracked | Alert Condition (`Proposed Default`) |
| --- | --- | --- |
| **Queue & Worker Health** | Queue depth, job wait latency, active lease count, stuck runs | Job queued > 10 min or active run lease expired > 2x |
| **Sandbox Lifecycle** | Provision latency, active sandboxes, orphan reaper count, cleanup failures | **Any** `sandbox.cleanup` failure or live sandbox exceeding TTL (`> 30 min`) |
| **Verification & PRs** | Check pass/fail rates, `VERIFICATION_INCOMPLETE` count, PR publish errors | PR publication failure rate > 5% or GitHub 5xx spike |
| **LLM Gateway** | Token usage (`in`/`out`), latency p95, schema validation error rate, cost/run | Hourly workspace spend > threshold or schema failure rate > 15% |
| **Security Events** | Invalid webhook signatures, `POLICY_BLOCKED`, `SECRET_DETECTED`, `403` bursts | Any `SECRET_DETECTED` in diff, repeated `401` webhook flood, or cross-tenant error spike |

### 2.3 Distributed Tracing
Propagate OpenTelemetry trace context (`traceparent`) from `API Request / Webhook` → `Redis Job Envelope` → `Worker Orchestrator` → `Sandbox Command` / `LLMGateway` → `GitHub PR Call`.

---

## 3. Backup, Recovery & Cost Controls

### 3.1 Backup & Disaster Recovery (`Proposed Default` Targets)
- **PostgreSQL:** Automated daily snapshots + continuous WAL archiving (Point-in-Time Recovery) enabling `RPO <= 15 minutes` and `RTO <= 2 hours`. Test restore in staging prior to production launch.
- **Redis:** Treated as transient queue/cache; PostgreSQL remains the source of truth for `scan_runs` and `agent_runs` so orphaned jobs can be re-enqueued from DB state on Redis loss.
- **Object Storage:** Private bucket with versioning disabled/lifecycle expiry matching `repository_settings.retention_days`; never stores irreplaceable state.

### 3.2 Cost Controls & Operational Quotas (`Proposed Default` Starting Bounds)
Exact numeric budgets must be calibrated against the seeded Java demo repository during Milestone M2/M4 ([OPEN_DECISIONS.md](../decisions/OPEN_DECISIONS.md)):

| Control | Starting Bound (`Proposed Default`) | Enforcement Point |
| --- | --- | --- |
| Max concurrent runs per workspace | `2` (or `1` per repository) | API + Orchestrator queue claim |
| Max scan wall-clock timeout | `15 minutes` | Sandbox Manager |
| Max remediation wall-clock timeout | `15 minutes` | Sandbox Manager |
| Max changed files / diff lines per PR | `3 files` / `150 lines` (configurable down) | Policy Engine + `DIFF_POLICY` |
| Max bounded recovery retries | `2` | Orchestrator state machine |
| Per-run LLM token cap | `100,000 total tokens` | `LLMGateway` |
| Workspace daily run quota | `20 scans` / `10 remediations` | API + Scheduler |

---

## 4. Operational Runbooks

### Runbook A: Stuck Agent Run / Orphaned Sandbox
1. **Detect:** Alert fires for expired `worker_lease_expires_at` or sandbox age > TTL.
2. **Mitigate:** Verify worker heartbeat logs; run reaper command to terminate container/VM via `sandbox_id` and mark `sandbox.destroyed_at`.
3. **Recover:** Transition stuck `agent_run` to `FAILED` (`SANDBOX_TIMEOUT` / `WORKER_LOST`) and emit `audit_event`.

### Runbook B: Sandbox Cleanup Failure (`High Priority`)
1. **Detect:** `sandbox.cleanup` job exhausts retries or orphan count > 0.
2. **Mitigate:** Inspect Sandbox Provider dashboard/CLI for leaked containers/volumes; force-terminate instances and revoke associated GitHub installation tokens if still within TTL.
3. **Verify:** Confirm 0 running sandboxes for closed runs; inspect root cause before re-enabling worker queue.

### Runbook C: Runaway LLM Cost or Unexpected Autonomous Behavior
1. **Contain:** Activate workspace or global **Kill Switch** (`POST /api/v1/workspaces/{id}/kill-switch` or `GLOBAL_KILL_SWITCH=true`).
2. **Audit:** Query `usage_records` and `agent_runs` by `workspace_id` and `prompt_version` to isolate looping triggers or noisy webhook storms.
3. **Resume:** Lower workspace quotas or switch affected repo to `ANALYZE_ONLY` before lifting kill switch.

### Runbook E: Pull-the-Plug / Omega Runtime Restart Recovery (`PROPOSED` M6)
1. **Interrupt:** Process stops mid-workflow (`SIGKILL` / host restart).
2. **Startup Cleanup:** ARQ/startup hook runs `reap_orphaned_sandboxes_job` to remove any stale `caretaker.managed=true` containers left by the dead process.
3. **Resume:** Control-Plane reconciler polls `omega-client` (`runs.get(omega_run_id)`), waits out Omega's ~30s runtime lease expiry (`409 ConflictError` backoff until `status == "interrupted"` in `omega_studio.studio_runs`), and calls `runs.continue_run(omega_run_id)` so completed supersteps are skipped cleanly.
4. **Verify Idempotency:** Confirm completed analysis/findings/PR supersteps did not repeat and `runs/night-shift.log` + `audit_events` reflect continuous correlation IDs.

### Runbook D: Suspected Secret Exposure or GitHub Token Compromise
1. **Contain:** Activate Kill Switch; suspend affected `github_installation`; rotate GitHub App Private Key / Webhook Secret / LLM API Keys in Secrets Manager immediately.
2. **Audit & Purge:** Identify affected `agent_run_id` / `output_ref`; purge affected Object Storage logs and close/clean any impacted branch/PR.
3. **Notify & Review:** Notify impacted workspace Admin with scope and timestamps; add regression test to `tests/security/`.

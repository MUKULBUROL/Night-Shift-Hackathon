# Database Design, Schema & Retention Specification

**Engine:** PostgreSQL (`Confirmed` direction)  
**Primary Keys:** `UUID` (`gen_random_uuid()` / UUIDv4 or UUIDv7)  
**Timestamps:** `TIMESTAMPTZ` (UTC always)  
**Tenancy Model:** Single-tenant MVP deployment with mandatory `workspace_id` scoping for multi-tenant readiness ([ADR-006](../decisions/ADR-006-postgresql-and-workspace-tenancy.md)).

---

## 1. Entity Relationship Diagram

```mermaid
erDiagram
    workspaces ||--o{ memberships : "has"
    users ||--o{ memberships : "belongs to"
    workspaces ||--o{ github_installations : "connects"
    github_installations ||--o{ repositories : "authorizes"
    workspaces ||--o{ repositories : "owns"
    repositories ||--|| repository_settings : "configured by"
    workspaces ||--o{ autonomy_policies : "defines"
    repositories ||--o{ autonomy_policies : "overrides"
    repositories ||--o{ exclusion_rules : "excludes"
    repositories ||--o{ scan_runs : "runs"
    repositories ||--o{ findings : "tracks"
    scan_runs ||--o{ finding_occurrences : "observes"
    findings ||--o{ finding_occurrences : "appears in"
    repositories ||--o{ agent_runs : "executes"
    scan_runs ||--o{ agent_runs : "triggers"
    agent_runs ||--o{ remediations : "produces"
    findings ||--o{ remediations : "addressed by"
    remediations ||--o{ remediation_plans : "planned by"
    remediations ||--o{ verification_runs : "validated by"
    verification_runs ||--o{ verification_checks : "contains"
    remediations ||--o| pull_requests : "publishes"
    workspaces ||--o{ audit_events : "audits"
    workspaces ||--o{ usage_records : "meters"
    repositories ||--o{ webhook_deliveries : "optional link"
```

---

## 2. Database Principles (`Confirmed`)

1. Every customer-owned table includes `workspace_id` directly or enforces ownership through a strict `workspace_id`-scoped parent FK join.
2. Persist all workflow state transitions (`scan_runs`, `agent_runs`, `remediations`, `verification_runs`) in PostgreSQL—never rely on in-memory worker state.
3. Store large redacted tool outputs, coverage XMLs, and patch bundles in Private Object Storage referenced by `output_ref` / `artifact_ref` URI, not bloated `TEXT`/`BYTEA` columns.
4. **Never** store GitHub App private keys, installation access tokens, OAuth secrets, or LLM API keys as plaintext values in PostgreSQL.
5. Include optimistic concurrency `version` (`INTEGER NOT NULL DEFAULT 1`) on `repository_settings`, `autonomy_policies`, and `agent_runs`.

---

## 3. Core Tables & Data Dictionary

### 3.1 Identity & Workspace Tables

| Table | Key Columns (Type & Constraints) | Purpose & Notes |
| --- | --- | --- |
| `users` | `id` UUID PK, `email` CITEXT UNIQUE NOT NULL, `display_name` TEXT NOT NULL, `password_hash` TEXT NULL, `auth_provider` TEXT NOT NULL, `created_at` TIMESTAMPTZ NOT NULL | Platform user identity. |
| `workspaces` | `id` UUID PK, `name` TEXT NOT NULL, `slug` TEXT UNIQUE NOT NULL, `plan` TEXT NOT NULL DEFAULT `'mvp'`, `llm_consent_granted` BOOLEAN NOT NULL DEFAULT false, `llm_consent_at` TIMESTAMPTZ NULL, `kill_switch_active` BOOLEAN NOT NULL DEFAULT false, `created_at` TIMESTAMPTZ NOT NULL | Tenant boundary. |
| `memberships` | `id` UUID PK, `workspace_id` UUID FK→`workspaces(id)` ON DELETE CASCADE, `user_id` UUID FK→`users(id)` ON DELETE CASCADE, `role` TEXT NOT NULL (`ADMIN` \| `MEMBER` \| `VIEWER`), `created_at` TIMESTAMPTZ NOT NULL | `UNIQUE (workspace_id, user_id)`. |

### 3.2 GitHub & Repository Configuration Tables

| Table | Key Columns (Type & Constraints) | Purpose & Notes |
| --- | --- | --- |
| `github_installations` | `id` UUID PK, `workspace_id` UUID FK→`workspaces(id)`, `installation_id` BIGINT UNIQUE NOT NULL, `account_login` TEXT NOT NULL, `account_type` TEXT NOT NULL, `status` TEXT NOT NULL (`ACTIVE` \| `SUSPENDED` \| `REVOKED`), `granted_permissions` JSONB NOT NULL, `created_at`, `updated_at` | Tracks GitHub App installations; tokens are minted ephemerally, never stored here. |
| `webhook_deliveries` | `delivery_id` TEXT PK, `event_type` TEXT NOT NULL, `installation_id` BIGINT NULL, `repository_id` UUID NULL, `payload_hash` TEXT NOT NULL, `received_at` TIMESTAMPTZ NOT NULL, `status` TEXT NOT NULL (`PROCESSED` \| `IGNORED` \| `REJECTED`) | Prevents duplicate webhook processing (`UNIQUE` PK on GitHub's `X-GitHub-Delivery`). |
| `repositories` | `id` UUID PK, `workspace_id` UUID FK→`workspaces(id)`, `installation_id` UUID FK→`github_installations(id)`, `github_repo_id` BIGINT NOT NULL, `owner` TEXT NOT NULL, `name` TEXT NOT NULL, `default_branch` TEXT NOT NULL, `primary_language` TEXT NULL, `selected` BOOLEAN NOT NULL DEFAULT false, `onboarding_completed` BOOLEAN NOT NULL DEFAULT false, `created_at`, `updated_at` | `UNIQUE (github_repo_id)` in GitHub namespace. Only `selected = true` repos run workflows. |
| `repository_settings` | `repository_id` UUID PK FK→`repositories(id)` ON DELETE CASCADE, `scan_schedule_cron` TEXT NULL, `pr_trigger_enabled` BOOLEAN NOT NULL DEFAULT false, `manual_trigger_enabled` BOOLEAN NOT NULL DEFAULT true, `language_config` JSONB NOT NULL DEFAULT `'{}'`, `sonar_project_key` TEXT NULL *(M6/M7 proposed)*, `retention_days` INTEGER NOT NULL DEFAULT 30, `version` INTEGER NOT NULL DEFAULT 1, `updated_at` TIMESTAMPTZ NOT NULL | 1:1 repo settings with optimistic locking `version`. |
| `autonomy_policies` | `id` UUID PK, `workspace_id` UUID FK→`workspaces(id)`, `repository_id` UUID NULL FK→`repositories(id)`, `mode` TEXT NOT NULL (`ANALYZE_ONLY` \| `MANUAL_APPROVAL` \| `AUTO_LOW_RISK`), `allowed_categories` TEXT[] NOT NULL, `max_files_per_pr` INTEGER NOT NULL DEFAULT 3, `max_diff_lines` INTEGER NOT NULL DEFAULT 150, `max_retries` INTEGER NOT NULL DEFAULT 2, `max_concurrent_runs` INTEGER NOT NULL DEFAULT 1, `version` INTEGER NOT NULL DEFAULT 1, `created_at`, `updated_at` | Workspace default when `repository_id IS NULL`; repo override when set. |
| `exclusion_rules` | `id` UUID PK, `workspace_id` UUID NOT NULL, `repository_id` UUID FK→`repositories(id)` ON DELETE CASCADE, `rule_type` TEXT NOT NULL (`PATH_GLOB` \| `RULE_ID`), `pattern` TEXT NOT NULL, `reason` TEXT NULL, `enabled` BOOLEAN NOT NULL DEFAULT true, `created_at` TIMESTAMPTZ NOT NULL | Paths/rules excluded from analysis edits or remediation. |

### 3.3 Scans, Findings & Occurrences

| Table | Key Columns (Type & Constraints) | Purpose & Notes |
| --- | --- | --- |
| `scan_runs` | `id` UUID PK, `workspace_id` UUID NOT NULL, `repository_id` UUID FK→`repositories(id)`, `commit_sha` CHAR(40) NOT NULL, `base_commit_sha` CHAR(40) NULL, `pr_number` INTEGER NULL, `scan_profile` TEXT NOT NULL DEFAULT `'java_mvp_v1'`, `exclusion_hash` CHAR(64) NOT NULL, `trigger_type` TEXT NOT NULL (`MANUAL` \| `SCHEDULED` \| `PR_WEBHOOK`), `status` TEXT NOT NULL, `health_summary` JSONB NULL, `artifact_ref` TEXT NULL, `error_code` TEXT NULL, `error_message` TEXT NULL, `started_at`, `finished_at`, `created_at` | Deduplicates active/completed scans via partial unique index on `(repository_id, commit_sha, scan_profile)` where status not `FAILED`/`CANCELLED`. |
| `findings` | `id` UUID PK, `workspace_id` UUID NOT NULL, `repository_id` UUID FK→`repositories(id)`, `fingerprint` CHAR(64) NOT NULL, `rule_id` TEXT NOT NULL, `category` TEXT NOT NULL (`CODE_QUALITY` \| `RELIABILITY` \| `TESTING`), `title` TEXT NOT NULL, `description` TEXT NOT NULL, `file_path` TEXT NOT NULL, `start_line` INTEGER NULL, `end_line` INTEGER NULL, `severity` TEXT NOT NULL (`INFO` \| `LOW` \| `MEDIUM` \| `HIGH` \| `CRITICAL`), `confidence` NUMERIC(4,3) NOT NULL, `confidence_bucket` TEXT NOT NULL (`HIGH` \| `MEDIUM` \| `LOW`), `priority_score` NUMERIC(5,2) NOT NULL, `score_breakdown` JSONB NOT NULL, `risk_tier` TEXT NOT NULL (`LOW` \| `MEDIUM` \| `HIGH`), `eligibility` TEXT NOT NULL (`ELIGIBLE` \| `NEEDS_REVIEW` \| `POLICY_BLOCKED` \| `EXCLUDED`), `status` TEXT NOT NULL (`OPEN` \| `ACCEPTED` \| `EXCLUDED` \| `FIXED` \| `FALSE_POSITIVE`), `first_seen_at`, `last_seen_at`, `updated_at` | `UNIQUE (repository_id, fingerprint)` for deduplication across scans. |
| `finding_occurrences` | `id` UUID PK, `finding_id` UUID FK→`findings(id)` ON DELETE CASCADE, `scan_run_id` UUID FK→`scan_runs(id)` ON DELETE CASCADE, `file_path` TEXT NOT NULL, `start_line` INTEGER NULL, `end_line` INTEGER NULL, `evidence_json` JSONB NOT NULL, `created_at` TIMESTAMPTZ NOT NULL | Links findings to specific scan runs and raw redacted evidence. *Proposed M6 migration:* add `UNIQUE (finding_id, scan_run_id)` for crash-resume idempotency ([ADR-014](../decisions/ADR-014-crash-recovery-and-idempotency.md)). |

### 3.4 Agent Orchestration, Remediation, Verification & PRs

| Table | Key Columns (Type & Constraints) | Purpose & Notes |
| --- | --- | --- |
| `agent_runs` | `id` UUID PK, `workspace_id` UUID NOT NULL, `repository_id` UUID FK→`repositories(id)`, `scan_run_id` UUID NULL FK→`scan_runs(id)`, `status` TEXT NOT NULL, `current_step_label` TEXT NULL, `policy_snapshot` JSONB NOT NULL, `sandbox_id` TEXT NULL, `worker_id` TEXT NULL, `worker_lease_expires_at` TIMESTAMPTZ NULL, `omega_thread_id` TEXT NULL, `omega_run_id` TEXT NULL *(M6 proposed)*, `error_code` TEXT NULL, `error_message` TEXT NULL, `version` INTEGER NOT NULL DEFAULT 1, `started_at`, `finished_at`, `created_at`, `updated_at` | Tracks orchestrator state machine (`QUEUED`..`COMPLETED`) and correlates with Omega's `omega_studio.*` schema ([ADR-013](../decisions/ADR-013-durable-workflow-state-and-postgresql.md)). |
| `omega_studio.*` *(Omega-Managed Schema — Proposed M6)* | 44 tables created & owned by stock `omega serve --run-store-url` (`studio_runs`, `studio_run_events`, `studio_threads`, `studio_runtime_leases`, `studio_idempotency`, `omega_workflow_runs`, etc.) | Persists Omega `after_superstep` checkpoints (`last_checkpoint_id`, `checkpoints_json`) in the same PostgreSQL instance under an isolated `omega_studio` schema/role, accessed via `omega-client` ([ADR-013](../decisions/ADR-013-durable-workflow-state-and-postgresql.md)). |
| `remediations` | `id` UUID PK, `workspace_id` UUID NOT NULL, `agent_run_id` UUID FK→`agent_runs(id)`, `repository_id` UUID FK→`repositories(id)`, `finding_id` UUID FK→`findings(id)`, `source_sha` CHAR(40) NOT NULL, `branch_name` TEXT NULL, `patch_hash` CHAR(64) NULL, `patch_artifact_ref` TEXT NULL, `status` TEXT NOT NULL, `retry_count` INTEGER NOT NULL DEFAULT 0, `max_retries` INTEGER NOT NULL DEFAULT 2, `created_at`, `updated_at` | Tracks bounded fix attempts for a finding. |
| `remediation_plans` | `id` UUID PK, `remediation_id` UUID FK→`remediations(id)` ON DELETE CASCADE, `plan_version` INTEGER NOT NULL, `plan_json` JSONB NOT NULL, `policy_approved` BOOLEAN NOT NULL, `created_at` TIMESTAMPTZ NOT NULL | Immutable versioned plan contract per attempt. |
| `verification_runs` | `id` UUID PK, `remediation_id` UUID FK→`remediations(id)` ON DELETE CASCADE, `attempt_number` INTEGER NOT NULL, `status` TEXT NOT NULL (`RUNNING` \| `PASSED` \| `FAILED` \| `INCOMPLETE`), `summary_json` JSONB NOT NULL, `started_at`, `finished_at` | Aggregates deterministic validation for one patch attempt. |
| `verification_checks` | `id` UUID PK, `verification_run_id` UUID FK→`verification_runs(id)` ON DELETE CASCADE, `check_type` TEXT NOT NULL, `command_label` TEXT NOT NULL, `status` TEXT NOT NULL (`PASSED` \| `FAILED` \| `SKIPPED_BUDGET` \| `UNAVAILABLE`), `exit_code` INTEGER NULL, `duration_ms` INTEGER NOT NULL, `output_ref` TEXT NULL, `created_at` TIMESTAMPTZ NOT NULL | Raw deterministic tool evidence (`DIFF_POLICY`, `SECRET_SCAN`, `STATIC_ANALYSIS`, `TARGETED_TESTS`, `SUITE_TESTS`, `BUILD`, `COVERAGE`, `PLAN_DRIFT`, plus `PROPOSED` `SONAR_QUALITY_GATE`). |
| `pull_requests` | `id` UUID PK, `workspace_id` UUID NOT NULL, `repository_id` UUID FK→`repositories(id)`, `remediation_id` UUID UNIQUE FK→`remediations(id)`, `github_pr_number` INTEGER NOT NULL, `url` TEXT NOT NULL, `branch_name` TEXT NOT NULL, `base_branch` TEXT NOT NULL, `base_sha` CHAR(40) NOT NULL, `head_sha` CHAR(40) NOT NULL, `state` TEXT NOT NULL (`OPEN` \| `MERGED` \| `CLOSED`), `merged_at` TIMESTAMPTZ NULL, `closed_at` TIMESTAMPTZ NULL, `created_at`, `updated_at` | `UNIQUE (repository_id, github_pr_number)`. |

### 3.5 Audit & Usage Metering

| Table | Key Columns (Type & Constraints) | Purpose & Notes |
| --- | --- | --- |
| `audit_events` | `id` UUID PK, `workspace_id` UUID NOT NULL, `actor_type` TEXT NOT NULL (`USER` \| `AGENT` \| `SYSTEM` \| `WEBHOOK`), `actor_id` TEXT NOT NULL, `action` TEXT NOT NULL, `target_type` TEXT NOT NULL, `target_id` TEXT NOT NULL, `request_id` TEXT NULL, `metadata` JSONB NOT NULL DEFAULT `'{}'`, `created_at` TIMESTAMPTZ NOT NULL DEFAULT now() | Append-oriented audit trail; no cascading delete from child resource removals. |
| `usage_records` | `id` UUID PK, `workspace_id` UUID NOT NULL, `repository_id` UUID NULL, `agent_run_id` UUID NULL, `idempotency_key` TEXT NULL UNIQUE *(M6 proposed)*, `metric_type` TEXT NOT NULL (`LLM_INPUT_TOKENS` \| `LLM_OUTPUT_TOKENS` \| `SANDBOX_SECONDS`), `provider` TEXT NULL, `model` TEXT NULL, `quantity` BIGINT NOT NULL, `estimated_cost_usd` NUMERIC(10,6) NULL, `created_at` TIMESTAMPTZ NOT NULL | Powers cost controls, workspace budgets, and crash-safe metering across `LLMGateway`, Omega, and Tirion ([ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md)). |

---

## 4. Critical Indexes & Constraints

```sql
-- Tenant & Repository Lookup
CREATE INDEX idx_repositories_workspace ON repositories (workspace_id, selected);
CREATE UNIQUE INDEX uq_repositories_github_id ON repositories (github_repo_id);

-- Scan Deduplication & History
CREATE INDEX idx_scan_runs_repo_created ON scan_runs (repository_id, created_at DESC);
CREATE UNIQUE INDEX uq_scan_runs_active_dedupe
    ON scan_runs (repository_id, commit_sha, scan_profile)
    WHERE status NOT IN ('FAILED', 'CANCELLED');

-- Findings Prioritization & Filtering
CREATE UNIQUE INDEX uq_findings_repo_fingerprint ON findings (repository_id, fingerprint);
CREATE INDEX idx_findings_repo_rank
    ON findings (repository_id, status, category, priority_score DESC);

-- Queue Polling & Lease Recovery
CREATE INDEX idx_agent_runs_status_lease
    ON agent_runs (status, worker_lease_expires_at)
    WHERE status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED');

-- Audit & Usage Reporting
CREATE INDEX idx_audit_events_workspace_time ON audit_events (workspace_id, created_at DESC);
CREATE INDEX idx_usage_records_workspace_time ON usage_records (workspace_id, created_at DESC);
```

---

## 5. Data Retention, Deletion & Multi-Tenancy Readiness

- **Ephemeral Source Checkouts (`Confirmed`):** Source files are checked out inside the sandbox only and destroyed unconditionally upon terminal state or TTL expiration (`<= 30 minutes` `Proposed Default`).
- **Configurable Retention Windows:** Redacted logs, verification outputs, and bounded patch artifacts in Object Storage follow `repository_settings.retention_days` (`Proposed Default: 30 days` for artifacts/logs; `Open Decision` for commercial SLA tiers).
- **Workspace / Repository Deletion:**
  1. Cancel active runs and destroy active sandboxes.
  2. Delete `repositories` / `findings` / `remediations` and trigger object-storage prefix purge.
  3. Record a final redacted `audit_event` (`workspace.deleted` or `repository.deleted`) retained for compliance (`Proposed Default: 90–365 days`, without retaining customer source snippets).
- **Multi-Tenant Defense in Depth:** Every service/repository method takes `workspace_id` explicitly from the authenticated context (never trusted from request body alone). PostgreSQL Row-Level Security (`RLS`) is recommended as Phase-2 defense in depth once query patterns stabilize ([ADR-006](../decisions/ADR-006-postgresql-and-workspace-tenancy.md)).

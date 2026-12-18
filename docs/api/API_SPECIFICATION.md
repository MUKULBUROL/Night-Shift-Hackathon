# REST API & Webhook Specification (`/api/v1`)

**Status:** Reconciled API Specification (`M1`–`M5` endpoints implemented & tested; `M8`–`M9` endpoints explicitly marked `[Planned]`)  
**Content Type:** `application/json; charset=utf-8`  
**Versioning:** URI path prefix `/api/v1`

---

## 1. Authentication, Authorization & Standard Headers

### 1.1 Authentication
- **Dashboard / User API:** HTTP-only `Secure`, `SameSite=Lax` session cookie or `Authorization: Bearer <token>` issued by `identity` module.
- **GitHub Webhook Endpoint (`POST /api/v1/webhooks/github`):** Unauthenticated by user session; authenticated strictly via `X-Hub-Signature-256` HMAC-SHA256 verification against the raw request body using the configured GitHub App webhook secret.

### 1.2 Workspace RBAC Matrix (`Server-Side Enforced`)

| Role | View Repos, Findings, Runs, PRs | Trigger Manual Scan / Triage Findings | Request Remediation / Update Policy & Exclusions | Manage Members, GitHub App, Kill Switch, Delete Workspace |
| --- | --- | --- | --- | --- |
| `VIEWER` | Yes | No | No | No |
| `MEMBER` | Yes | Yes | Only if `workspace` allows (default: Yes for findings/remediation, No for policy) | No |
| `ADMIN` (Founder/CTO) | Yes | Yes | Yes | Yes |

### 1.3 Standard Headers & Idempotency
- **Correlation:** Clients may send `X-Request-Id`; server echoes or generates a UUID `X-Request-Id` on every response and propagates it into logs and jobs.
- **Idempotency (`POST` mutations):** `POST /api/v1/repositories/{id}/scans` currently implements server-side semantic deduplication on `(repository_id, commit_sha, scan_profile)`; HTTP `Idempotency-Key` header enforcement on scan and remediation `POST` mutations is `[Planned M8]`.
- **Optimistic Locking:** `PATCH` on settings/policies requires `version` in the body; stale updates return `409 CONFLICT`.

### 1.4 Pagination & Error Envelope

**Paginated List Envelope:**
```json
{
  "data": [],
  "pagination": {
    "cursor": "eyJpZCI6Ij..." ,
    "next_cursor": null,
    "limit": 25,
    "total_estimate": 42
  },
  "request_id": "req_01JFB9X8K2M..."
}
```

**Canonical Error Envelope:**
```json
{
  "error": {
    "code": "POLICY_BLOCKED",
    "message": "Target finding is in an excluded path and cannot be remediated automatically.",
    "retryable": false,
    "details": {
      "finding_id": "7b9f8c2a-4d1e-4b72-9c3a-112233445566",
      "matched_rule": "src/main/resources/db/migration/**"
    }
  },
  "request_id": "req_01JFB9X8K2M..."
}
```

---

## 2. Endpoint Catalog

| Method & Path | Role | Purpose |
| --- | --- | --- |
| `GET /api/v1/health` | Public | Liveness/readiness health check (no sensitive metadata). |
| `POST /api/v1/auth/session` / `GET /api/v1/auth/session` / `DELETE /api/v1/auth/session` | Public / Auth | Sign in / inspect current session / sign out. |
| `GET /api/v1/workspaces/{workspaceId}` | `VIEWER+` | Workspace overview & active limits. |
| `POST /api/v1/workspaces/{workspaceId}/kill-switch` | `ADMIN` | Emergency pause of new & active jobs. |
| `GET /api/v1/github/installations/state` | `ADMIN` | Generate signed short-lived GitHub App installation state token. |
| `POST /api/v1/github/installations/callback` | `ADMIN` | Complete GitHub App installation callback & state verification. |
| `GET /api/v1/github/installations/{installationUuid}/repositories` | `ADMIN` | List repositories authorized on a workspace GitHub App installation. |
| `GET /api/v1/repositories` | `VIEWER+` | List authorized/onboarded repositories for current workspace. |
| `POST /api/v1/repositories` | `ADMIN` | Explicitly select & register a repository (`FR-02`). |
| `GET /api/v1/repositories/{id}` | `VIEWER+` | Inspect connected repository metadata, default branch, and head commit. |
| `GET /api/v1/repositories/{id}/tree` | `VIEWER+` | List non-secret, non-binary repository paths at a pinned commit SHA. |
| `GET /api/v1/repositories/{id}/files` | `VIEWER+` | Safely read one repository file via permitted GitHub APIs (`?path=...&commit_sha=...`). |
| `GET /api/v1/repositories/{id}/settings` | `VIEWER+` | Read repository settings, autonomy policy, and exclusions. |
| `PATCH /api/v1/repositories/{id}/settings` | `ADMIN` | Update schedule, triggers, exclusions, retention, autonomy policy. |
| `POST /api/v1/repositories/{id}/profile` | `MEMBER+` | Run read-only repository reconnaissance and persist `RepoProfile` (`FR-03`, `FR-04`). |
| `GET /api/v1/repositories/{id}/profile` | `VIEWER+` | Read persisted `RepoProfile` metadata (`repository_settings.language_config`). |
| `GET /api/v1/repositories/{id}/scans` | `VIEWER+` | List workspace-scoped scan runs for a connected repository. |
| `POST /api/v1/repositories/{id}/scans` | `MEMBER+` | Start a manual baseline/on-demand scan (`FR-17`). |
| `GET /api/v1/scans/{id}` | `VIEWER+` | Get scan status, `commit_sha`, and health summary. `[Implemented M5]` |
| `GET /api/v1/scans/{id}/findings` | `VIEWER+` | List deterministically ordered findings for a scan run. `[Implemented M5]` |
| `GET /api/v1/repositories/{id}/findings` | `VIEWER+` | Filter/sort findings by category, severity, status. `[Implemented M5]` |
| `GET /api/v1/findings/{id}` | `VIEWER+` | Get finding detail, priority breakdown, occurrences, evidence. `[Planned M8]` |
| `PATCH /api/v1/findings/{id}` | `MEMBER+` | Update finding status (`EXCLUDED`, `FALSE_POSITIVE`, `ACCEPTED`, `OPEN`). `[Planned M8]` |
| `POST /api/v1/findings/{id}/remediations` | `ADMIN` / `MEMBER` | Request remediation for an eligible finding (`FR-10`–`FR-15`). `[Planned M8]` |
| `GET /api/v1/remediations/{id}` | `VIEWER+` | Get remediation plan, verification checks (incl. `SONAR_QUALITY_GATE`), and PR record. `[Planned M8]` |
| `POST /api/v1/agent-runs/{id}/cancel` | `MEMBER+` | Cancel an active run (including Omega `runs.cancel`) and destroy its sandbox. `[Planned M8]` |
| `POST /api/v1/agent-runs/{id}/approve` | `ADMIN` | Resolve pending Omega HITL approval interrupt (`NEEDS_REVIEW`). `[Planned M8 — Proposed]` |
| `POST /api/v1/webhooks/github` | HMAC | Receive & deduplicate GitHub webhook events (`FR-18`). `[Implemented M3/M5]` |
| `GET /api/v1/audit-events` | `ADMIN` | Query workspace audit trail (`FR-20`). `[Implemented M2]` |

---

## 3. Detailed Contract Examples

### 3.1 `POST /api/v1/repositories` (Select Repository)
**Request:**
```json
{
  "installation_id": "884a1c10-2e3b-4c5d-9e11-223344556677",
  "github_repo_id": 918273645,
  "confirm_llm_data_consent": true
}
```
**Response (`201 Created`):**
```json
{
  "data": {
    "id": "2c19a7e4-1122-4433-8899-aabbccddeeff",
    "workspace_id": "11111111-2222-3333-4444-555555555555",
    "owner": "acme-saas",
    "name": "subscription-billing-backend",
    "default_branch": "main",
    "selected": true,
    "onboarding_completed": false
  },
  "request_id": "req_01JFB9X9A1"
}
```

### 3.2 `PATCH /api/v1/repositories/{id}/settings` (Configure Autonomy & Exclusions)
**Request:**
```json
{
  "version": 1,
  "pr_trigger_enabled": true,
  "scan_schedule_cron": "0 3 * * 1",
  "retention_days": 30,
  "autonomy_policy": {
    "mode": "AUTO_LOW_RISK",
    "allowed_categories": ["CODE_QUALITY", "RELIABILITY", "TESTING"],
    "max_files_per_pr": 3,
    "max_diff_lines": 150,
    "max_retries": 2
  },
  "exclusion_rules": [
    { "rule_type": "PATH_GLOB", "pattern": "src/main/resources/db/migration/**", "reason": "Database migrations require manual review" }
  ]
}
```
**Response (`200 OK`):** Returns updated settings with `"version": 2` and `"onboarding_completed": true`.

### 3.3 `POST /api/v1/repositories/{id}/profile` & `GET /api/v1/repositories/{id}/profile`
**Request (`POST`, optional body):**
```json
{
  "commit_sha": null,
  "branch": "main",
  "force_refresh": false,
  "apply_recommended_exclusions": false
}
```
**Response (`200 OK`):**
```json
{
  "data": {
    "repository_id": "2c19a7e4-1122-4433-8899-aabbccddeeff",
    "scan_run_id": "9a8b7c6d-1234-4321-abcd-998877665544",
    "commit_sha": "7237fa2088a63cdafd213f219d65cecc1db15e87",
    "scan_profile": "repo_onboarding_v1",
    "detected_at": "2026-12-17T14:00:00+00:00",
    "profile": {
      "commit_sha": "7237fa2088a63cdafd213f219d65cecc1db15e87",
      "default_branch": "main",
      "primary_language": "Java",
      "frameworks": ["Spring Boot", "Spring Web", "Spring Data JPA", "Spring Security", "Spring Validation", "Flyway"],
      "build_system": "maven",
      "jdk_version": "21",
      "directory_structure": ["src/main/java/com/acme/saas", "src/main/resources/db/migration"],
      "entry_points": ["src/main/java/com/acme/saas/SubscriptionApplication.java"],
      "entry_point_details": [
        { "kind": "@SpringBootApplication", "symbol": "com.acme.saas.SubscriptionApplication", "file_path": "src/main/java/com/acme/saas/SubscriptionApplication.java" }
      ],
      "dependency_manifests": ["pom.xml"],
      "build_commands": ["mvn test-compile", "mvn -B package -DskipTests"],
      "test_commands": ["mvn test"],
      "lint_configs": [],
      "ci_configs": [],
      "coverage_tool": "jacoco-maven-plugin:0.8.12",
      "test_frameworks": ["H2", "JUnit 5", "Mockito", "Spring Boot Test", "Spring Security Test"],
      "package_roots": ["com.acme.saas"],
      "file_counts": { "total_inspectable_files": 42, "java_main_files": 35, "java_test_files": 2, "java_files_inspected": 37, "inspection_truncated": 0, "sql_migration_files": 1 },
      "recommended_exclusions": ["target/**", "**/generated/**", "**/generated-sources/**", "src/main/resources/db/migration/**", "pom.xml", "src/main/java/com/acme/saas/security/SecurityConfig.java"]
    }
  },
  "request_id": "req_01JFB9X9P2"
}
```
*If the repository lacks a supported Java Maven/Gradle manifest, returns `422 Unprocessable Entity` with error code `REPOSITORY_UNSUPPORTED` and records a `FAILED` onboarding `scan_runs` entry.*

### 3.4 `GET /api/v1/repositories/{id}/scans` & `GET /api/v1/scans/{id}`
**Response (`200 OK` from `GET /api/v1/scans/{id}`):**
```json
{
  "data": {
    "id": "9a8b7c6d-1234-4321-abcd-998877665544",
    "workspace_id": "11111111-2222-3333-4444-555555555555",
    "repository_id": "2c19a7e4-1122-4433-8899-aabbccddeeff",
    "commit_sha": "7237fa2088a63cdafd213f219d65cecc1db15e87",
    "base_commit_sha": null,
    "pr_number": null,
    "scan_profile": "repo_onboarding_v1",
    "exclusion_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "trigger_type": "MANUAL",
    "status": "COMPLETED",
    "health_summary": { "kind": "repo_onboarding", "supported": true, "primary_language": "Java", "build_system": "maven" },
    "artifact_ref": null,
    "error_code": null,
    "error_message": null,
    "started_at": "2026-12-17T14:00:00+00:00",
    "finished_at": "2026-12-17T14:00:00+00:00",
    "created_at": "2026-12-17T14:00:00+00:00"
  },
  "request_id": "req_01JFB9Y1Z0"
}
```

### 3.5 `POST /api/v1/repositories/{id}/scans` (Start Manual Scan) `[Implemented & Tested]`
**Request:**
```json
{
  "commit_sha": null,
  "branch": "main",
  "scan_profile": "java_mvp_v1",
  "force_refresh": false
}
```
**Response (`202 Accepted`):**
```json
{
  "data": {
    "scan_id": "9a8b7c6d-1234-4321-abcd-998877665544",
    "agent_run_id": "5f4e3d2c-1234-4321-abcd-112233445566",
    "commit_sha": "a1b2c3d4e5f6789012345678901234567890abcd",
    "trigger_type": "MANUAL",
    "status": "QUEUED"
  },
  "request_id": "req_01JFB9Y1Z9"
}
```
*If Redis/ARQ is unavailable, rolls back the queued records and returns `503 SERVICE_UNAVAILABLE`.*

### 3.5b `GET /api/v1/scans/{scan_id}` & `GET /api/v1/scans/{scan_id}/findings` `[Implemented & Tested]`
- `GET /api/v1/scans/{scan_id}` returns `ScanDetailResponse` with `status` (`QUEUED`, `ANALYZING`, `PRIORITIZING`, `COMPLETED`, `PARTIAL`, `FAILED`, `CANCELLED`), timestamps, `summary_counts`, `analyzer_statuses`, `coverage_summary`, `enrichment_summary`, and redacted error metadata.
- `GET /api/v1/scans/{scan_id}/findings?severity=&category=&priority_band=&min_priority=&status=&limit=25&offset=0` returns deterministically ordered `FindingItem` records (`priority_score DESC, file_path ASC, id ASC`) separating `analyzer_evidence` from optional `llm_enrichment`.

### 3.6 `GET /api/v1/repositories/{id}/findings?severity=&category=&status=&limit=25&offset=0` `[Implemented & Tested]`
**Response (`200 OK`):**
```json
{
  "data": [
    {
      "id": "7b9f8c2a-4d1e-4b72-9c3a-112233445566",
      "fingerprint": "3f9a...",
      "rule_id": "JAVA_STRUCT:UNGUARDED_NULL_DEREF",
      "canonical_rule_id": "CANON:NULL_DEREFERENCE",
      "category": "RELIABILITY",
      "title": "Potential NullPointerException dereferencing paymentMethodId",
      "file_path": "src/main/java/com/acme/sub/service/SubscriptionService.java",
      "start_line": 142,
      "end_line": 142,
      "severity": "HIGH",
      "confidence": 0.84,
      "confidence_bucket": "HIGH",
      "priority_score": 84.5,
      "priority_band": "P1_HIGH",
      "score_breakdown": {
        "formula": "100 * (w_I*I + w_C*C + w_S*S + w_R*R + w_E*E) / sum_w",
        "weights": { "impact": 0.3, "confidence": 0.25, "scope": 0.15, "remediation_tractability": 0.15, "evidence_quality": 0.15 },
        "factors": { "impact": 0.9, "confidence": 0.84, "scope": 1.0, "remediation_tractability": 0.65, "evidence_quality": 1.0 }
      },
      "risk_tier": "MEDIUM",
      "eligibility": "ELIGIBLE",
      "status": "OPEN",
      "detection_source": "java_structural",
      "also_detected_by": [],
      "analyzer_evidence": {},
      "llm_enrichment": null
    }
  ],
  "pagination": { "cursor": null, "next_cursor": null, "limit": 25, "total_estimate": 1 },
  "request_id": "req_01JFB9Y4M3"
}
```

### 3.7 `POST /api/v1/findings/{id}/remediations` `[Planned M8]`
**Request:**
```json
{
  "source_commit_sha": "a1b2c3d4e5f6789012345678901234567890abcd"
}
```
**Response (`202 Accepted`):**
```json
{
  "data": {
    "remediation_id": "3d2c1b0a-9999-4444-8888-777766665555",
    "agent_run_id": "6f5e4d3c-9999-4444-8888-111122223333",
    "status": "QUEUED"
  },
  "request_id": "req_01JFB9Y8K0"
}
```
*If finding is `POLICY_BLOCKED` or `EXCLUDED`, returns `422 Unprocessable Entity` with error code `POLICY_BLOCKED`.*

### 3.8 `GET /api/v1/remediations/{id}` `[Planned M8]`
**Response (`200 OK`):**
```json
{
  "data": {
    "id": "3d2c1b0a-9999-4444-8888-777766665555",
    "status": "COMPLETED",
    "source_sha": "a1b2c3d4e5f6789012345678901234567890abcd",
    "branch_name": "caretaker/7b9f8c2a-null-guard-payment-method",
    "retry_count": 0,
    "plan": {
      "intended_behavior": "Add explicit null guard and JUnit 5 regression test.",
      "allowed_paths": [
        "src/main/java/com/acme/sub/service/SubscriptionService.java",
        "src/test/java/com/acme/sub/service/SubscriptionServiceTest.java"
      ]
    },
    "verification": {
      "status": "PASSED",
      "checks": [
        { "check_type": "DIFF_POLICY", "command_label": "diff-scope-check", "status": "PASSED", "exit_code": 0, "duration_ms": 42 },
        { "check_type": "SECRET_SCAN", "command_label": "diff-secret-scan", "status": "PASSED", "exit_code": 0, "duration_ms": 85 },
        { "check_type": "TARGETED_TESTS", "command_label": "mvn test -Dtest=SubscriptionServiceTest", "status": "PASSED", "exit_code": 0, "duration_ms": 4820 },
        { "check_type": "BUILD", "command_label": "mvn test-compile", "status": "PASSED", "exit_code": 0, "duration_ms": 6120 }
      ]
    },
    "pull_request": {
      "github_pr_number": 42,
      "url": "https://github.com/acme-saas/subscription-billing-backend/pull/42",
      "state": "OPEN"
    }
  },
  "request_id": "req_01JFB9Z2P1"
}
```

### 3.9 `POST /api/v1/webhooks/github`
- **Required Headers:** `X-GitHub-Event`, `X-GitHub-Delivery`, `X-Hub-Signature-256`.
- **Responses:**
  - `202 Accepted` (`{"status": "enqueued", "delivery_id": "..."}`) for valid events on selected repositories.
  - `200 OK` (`{"status": "duplicate"}` or `{"status": "ignored_unselected_repo"}`) for replayed delivery IDs or unselected repos.
  - `401 Unauthorized` (`{"error": {"code": "INVALID_WEBHOOK_SIGNATURE"}}`) when HMAC verification fails.

# REST API & Webhook Specification (`/api/v1`)

**Status:** Implementation-Ready Contract Specification  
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
- **Idempotency (`POST` mutations):** `POST /api/v1/repositories/{id}/scans` and `POST /api/v1/findings/{id}/remediations` accept an optional `Idempotency-Key` header (plus server-side semantic deduplication on `commit_sha`/`finding_id`).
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
| `POST /api/v1/auth/session` / `DELETE /api/v1/auth/session` | Public / Auth | Sign in / sign out. |
| `GET /api/v1/workspaces/{workspaceId}` | `VIEWER+` | Workspace overview & active limits. |
| `POST /api/v1/workspaces/{workspaceId}/kill-switch` | `ADMIN` | Emergency pause of new & active jobs. |
| `POST /api/v1/github/installations/callback` | `ADMIN` | Complete GitHub App installation callback & state verification. |
| `GET /api/v1/repositories` | `VIEWER+` | List authorized/onboarded repositories for current workspace. |
| `POST /api/v1/repositories` | `ADMIN` | Explicitly select & register a repository (`FR-02`). |
| `GET /api/v1/repositories/{id}/settings` | `VIEWER+` | Read repository settings, autonomy policy, and exclusions. |
| `PATCH /api/v1/repositories/{id}/settings` | `ADMIN` | Update schedule, triggers, exclusions, retention, autonomy policy. |
| `POST /api/v1/repositories/{id}/scans` | `MEMBER+` | Start a manual baseline/on-demand scan (`FR-17`). |
| `GET /api/v1/scans/{id}` | `VIEWER+` | Get scan status, `commit_sha`, and health summary. |
| `GET /api/v1/repositories/{id}/findings` | `VIEWER+` | Filter/sort findings by category, severity, eligibility, status. |
| `GET /api/v1/findings/{id}` | `VIEWER+` | Get finding detail, priority breakdown, occurrences, evidence. |
| `PATCH /api/v1/findings/{id}` | `MEMBER+` | Update finding status (`EXCLUDED`, `FALSE_POSITIVE`, `ACCEPTED`, `OPEN`). |
| `POST /api/v1/findings/{id}/remediations` | `ADMIN` / `MEMBER` | Request remediation for an eligible finding (`FR-10`–`FR-15`). |
| `GET /api/v1/remediations/{id}` | `VIEWER+` | Get remediation plan, verification checks, and PR record. |
| `POST /api/v1/agent-runs/{id}/cancel` | `MEMBER+` | Cancel an active run and destroy its sandbox. |
| `POST /api/v1/webhooks/github` | HMAC | Receive & deduplicate GitHub webhook events (`FR-18`). |
| `GET /api/v1/audit-events` | `ADMIN` | Query workspace audit trail (`FR-20`). |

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

### 3.3 `POST /api/v1/repositories/{id}/scans` (Start Manual Scan)
**Request:**
```json
{
  "branch": "main",
  "scan_profile": "java_mvp_v1"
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

### 3.4 `GET /api/v1/repositories/{id}/findings?category=RELIABILITY&status=OPEN`
**Response (`200 OK`):**
```json
{
  "data": [
    {
      "id": "7b9f8c2a-4d1e-4b72-9c3a-112233445566",
      "rule_id": "JAVA_NULL_DEREF_SERVICE",
      "category": "RELIABILITY",
      "title": "Possible NullPointerException when paymentMethod is absent",
      "file_path": "src/main/java/com/acme/sub/service/SubscriptionService.java",
      "start_line": 142,
      "end_line": 149,
      "severity": "HIGH",
      "confidence_bucket": "HIGH",
      "priority_score": 84.5,
      "score_breakdown": {
        "impact": 0.85,
        "confidence": 0.90,
        "scope": 0.60,
        "risk_reduction": 0.90,
        "effort_reversibility": 0.95
      },
      "risk_tier": "LOW",
      "eligibility": "ELIGIBLE",
      "status": "OPEN"
    }
  ],
  "pagination": { "cursor": null, "next_cursor": null, "limit": 25, "total_estimate": 1 },
  "request_id": "req_01JFB9Y4M3"
}
```

### 3.5 `POST /api/v1/findings/{id}/remediations`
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

### 3.6 `GET /api/v1/remediations/{id}`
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

### 3.7 `POST /api/v1/webhooks/github`
- **Required Headers:** `X-GitHub-Event`, `X-GitHub-Delivery`, `X-Hub-Signature-256`.
- **Responses:**
  - `202 Accepted` (`{"status": "enqueued", "delivery_id": "..."}`) for valid events on selected repositories.
  - `200 OK` (`{"status": "duplicate"}` or `{"status": "ignored_unselected_repo"}`) for replayed delivery IDs or unselected repos.
  - `401 Unauthorized` (`{"error": {"code": "INVALID_WEBHOOK_SIGNATURE"}}`) when HMAC verification fails.

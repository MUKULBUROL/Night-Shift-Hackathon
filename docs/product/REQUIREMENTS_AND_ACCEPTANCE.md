# Functional Requirements, Non-Functional Requirements, Acceptance Criteria & Edge Cases

**Status:** Reconciled Requirements (`FR-01`–`FR-20` baseline + `FR-21`–`FR-24` Post-M5 Night Shift & Durable Execution requirements)

---

## 1. Functional Requirements & Acceptance Criteria

### FR-01: GitHub App Connection (`Must`)
- **Description:** User can install/connect the Codebase Caretaker GitHub App and view authorized repositories in their workspace.
- **Acceptance Criteria:**
  - *Given* an authenticated workspace Admin, *when* they complete the GitHub App installation callback, *then* a `github_installation` record is stored scoped to that `workspace_id`, and only repositories granted to that installation appear in the repository picker.
  - *Given* a tampered or invalid installation callback state/nonce, *when* received by the API, *then* the request is rejected with `403`/`400` and logged as a security `audit_event`.

### FR-02: Explicit Repository Selection (`Must`)
- **Description:** Only explicitly selected repositories are onboarded into Codebase Caretaker by default.
- **Acceptance Criteria:**
  - *Given* an installation authorized for 5 GitHub repositories, *when* the user selects 1 repository during onboarding, *then* only that 1 repository becomes `selected = true` and eligible for scans or webhook processing; events for unselected repos are ignored cleanly.

### FR-03: Guided Onboarding (`Must`)
- **Description:** User reviews and confirms autonomy boundaries, exclusions, and execution limits before the first scan runs.
- **Acceptance Criteria:**
  - *Given* a newly selected repository, *when* `autonomy_policy` has not been confirmed, *then* automated scans and remediations remain disabled until the user completes onboarding step 4 and starts or schedules the baseline scan.

### FR-04: Baseline Repository Scan (`Must`)
- **Description:** Scan runs against an immutable, recorded `commit_sha` inside an isolated sandbox and reports lifecycle status.
- **Acceptance Criteria:**
  - *Given* a manual, scheduled, or PR scan request, *when* queued, *then* Caretaker resolves and persists the exact 40-char `commit_sha`, checks out that exact SHA in an ephemeral sandbox, and updates `scan_run.status` through terminal completion.

### FR-05: Code Quality Diagnosis (`Must`)
- **Description:** Supported analyzers and LLM contextual inspection produce actionable, file/line-grounded findings for duplication, complexity, dead code, and poor local structure.
- **Acceptance Criteria:**
  - *Given* a supported Java/Spring Boot repository, *when* analyzed, *then* each `CODE_QUALITY` finding includes `rule_id`, `file_path`, `start_line`/`end_line` (when line-scoped), `evidence` JSON, and a human-readable rationale.

### FR-06: Reliability Diagnosis (`Must`)
- **Description:** System detects potential runtime defects, fragile control flow, and exception-handling gaps with confidence and rationale; uncertain findings are never auto-fixed.
- **Acceptance Criteria:**
  - *Given* a `RELIABILITY` finding below the configured confidence threshold, *when* evaluated by Policy Engine, *then* it is surfaced in the dashboard as ineligible for autonomous remediation (`NEEDS_REVIEW` / manual only).

### FR-07: Testing Diagnosis (`Must`)
- **Description:** System identifies missing/weak test coverage and fragile test patterns, recording coverage baseline where build tooling supports it.
- **Acceptance Criteria:**
  - *Given* a Java repository with JaCoCo or Maven/Gradle test reporting, *when* scanned, *then* `TESTING` findings cite the uncovered class/method and baseline coverage metrics are recorded (or marked `unavailable` if no coverage plugin is configured).

### FR-08: Hybrid Prioritization (`Must`)
- **Description:** Findings are ranked transparently using severity, impact, confidence, scope, and effort/reversibility, with user override capability.
- **Acceptance Criteria:**
  - *Given* a list of open findings, *when* rendered in API/UI, *then* each finding exposes its `priority_score` and factor breakdown rather than an opaque black-box label.

### FR-09: User Controls & Exclusions (`Must`)
- **Description:** Authorized workspace members can exclude file paths/globs, disable specific rules, adjust finding status, and configure autonomy modes.
- **Acceptance Criteria:**
  - *Given* an active exclusion rule `src/main/java/**/generated/**`, *when* a scan or remediation runs, *then* excluded paths are excluded from remediation edits and never modified.

### FR-10: Remediation Planning (`Must`)
- **Description:** Before any code edit occurs, Planning component produces a structured `remediation_plan` defining scope, intent, allowed files, and validation commands.
- **Acceptance Criteria:**
  - *Given* an eligible finding, *when* planning completes, *then* a versioned `remediation_plan` JSON document is persisted and validated against schema and `autonomy_policy` before entering `EDITING`.

### FR-11: Isolated Execution (`Must`)
- **Description:** All untrusted repository checkout, analysis, patching, and build/test commands execute exclusively inside an ephemeral isolated sandbox.
- **Acceptance Criteria:**
  - *Given* any scan or remediation job, *when* executing repository commands, *then* no repository code runs in the API/worker host process, no platform secrets exist in sandbox env vars, and the sandbox is destroyed on completion, failure, cancellation, or timeout.

### FR-12: Autonomous Code Changes on Dedicated Branch (`Must`)
- **Description:** Eligible fixes are applied inside allowed paths on a dedicated feature branch, never on the repository's default or protected branch.
- **Acceptance Criteria:**
  - *Given* a verified remediation, *when* publishing, *then* commits are pushed to `caretaker/...` and any attempt to target `default_branch` is deterministically blocked by Policy Engine and PR Publisher (`POLICY_BLOCKED`).

### FR-13: Deterministic Verification (`Must`)
- **Description:** Build, static analysis, targeted/budgeted tests, and diff policy checks execute deterministically and retain raw outputs/exit codes.
- **Acceptance Criteria:**
  - *Given* a verification run where `mvn test` exits with code `1`, *when* evaluated, *then* `verification_run.status` is `FAILED` regardless of any LLM statement, and PR publication is blocked.

### FR-14: Bounded Recovery (`Must`)
- **Description:** Code-related verification failures trigger bounded repair retries (`Proposed Default: max 2`); deterministic policy/permission failures are never retried as code errors.
- **Acceptance Criteria:**
  - *Given* a `remediation` with `retry_count == max_retries`, *when* verification fails again, *then* the run transitions to `FAILED` (or `NEEDS_REVIEW`), preserves failure artifacts, and does not loop.

### FR-15: Pull Request Creation (`Must`)
- **Description:** Verified remediations open a GitHub Pull Request containing summary, rationale, changed files, exact verification evidence, source commit SHA, and known risks/limitations.
- **Acceptance Criteria:**
  - *Given* a `PASS` verification run and allowed policy, *when* PR Publisher runs, *then* a `pull_requests` record is created with `github_pr_number`, `url`, `base_sha`, `head_sha`, and the PR body accurately reflects captured `verification_checks`.

### FR-16: Web Dashboard (`Must`)
- **Description:** Users can inspect repository health metrics, trends, findings, live agent run timelines, remediation verification evidence, and PR links.
- **Acceptance Criteria:**
  - *Given* an authenticated workspace user, *when* viewing a repository dashboard, *then* UI separates `Detected`, `Planned`, `Changed`, `Verified`, and `Merged` states clearly.

### FR-17: Manual Scan (`Must`)
- **Description:** Authorized user can trigger an on-demand scan within workspace quotas/concurrency limits.
- **Acceptance Criteria:**
  - *Given* an active scan already running for the same `(repository_id, commit_sha, scan_profile)`, *when* triggered again, *then* the API returns the existing active run or idempotency conflict cleanly rather than spawning duplicate sandboxes.

### FR-18: PR-Triggered Scan (`Should`)
- **Description:** GitHub `pull_request` webhook (`opened`, `synchronize`) enqueues a scoped analysis of the PR head commit.
- **Acceptance Criteria:**
  - *Given* a valid HMAC-signed GitHub webhook with `X-GitHub-Delivery`, *when* received twice, *then* the second delivery is deduplicated (`200 OK` / `duplicate: true`) and creates zero duplicate jobs.

### FR-19: Scheduled Scan (`Should`)
- **Description:** Configured schedule enqueues periodic baseline scans on the repository default branch if new commits exist (or per force-scan policy).
- **Acceptance Criteria:**
  - *Given* a repository with schedule enabled and new commits since last completed scan, *when* scheduler ticks, *then* a `scan_run` with `trigger_type = SCHEDULED` is enqueued.

### FR-20: Audit Trail (`Must`)
- **Description:** Security-relevant user and agent actions (auth, settings/policy changes, scan requests, remediations, PR pushes, kill switch, deletions) are logged in `audit_events`.
- **Acceptance Criteria:**
  - *Given* an autonomy policy update or PR publication, *when* completed, *then* an append-oriented `audit_event` with `workspace_id`, `actor_type`, `actor_id`, `action`, `target_type`, `target_id`, and UTC `created_at` is persisted.

### FR-21: Durable Checkpoint Recovery & Pull-the-Plug Idempotency (`Must` — Proposed M6)
- **Description:** Multi-step Omega agent workflows persist `after_superstep` checkpoints in PostgreSQL so process termination (`SIGKILL`) and restart resume cleanly without repeating finished side effects ([ADR-013](../decisions/ADR-013-durable-workflow-state-and-postgresql.md), [ADR-014](../decisions/ADR-014-crash-recovery-and-idempotency.md)).
- **Acceptance Criteria:**
  - *Given* an active workflow killed mid-step after completing analysis and finding persistence, *when* the service restarts, *then* orphaned sandboxes are reaped, the workflow resumes from the latest PostgreSQL checkpoint, finished supersteps do not re-execute, and zero duplicate findings or PRs are created.

### FR-22: Unattended Night-Shift Execution & Morning Report (`Must` — Proposed M10)
- **Description:** Omega scheduled/durable workers execute continuously unattended (`>= 6 hours`) within workspace quotas, emitting timestamped logs (`runs/night-shift.log`) and a structured Morning Report summarizing completed scans, fixes, failures, and PRs awaiting human approval.
- **Acceptance Criteria:**
  - *Given* an active schedule over a `>= 6 hour` unattended window, *when* ticks fire, *then* epoch deduplication prevents duplicate epoch runs, failures are recorded honestly, and a Morning Report is generated without auto-merging any PR.

### FR-23: SonarQube Quality Gate & Issue Integration (`Must` — Proposed M6/M7)
- **Description:** Caretaker's own repository `main` branch and PRs pass SonarQube Cloud's unweakened Quality Gate, and Omega agents consume SonarQube issues and enforce `SONAR_QUALITY_GATE` prior to PR delivery readiness ([ADR-012](../decisions/ADR-012-sonarqube-quality-gate-authority.md)).
- **Acceptance Criteria:**
  - *Given* a failed SonarQube Quality Gate (`ERROR`), *when* evaluated by Verification/Release Gate, *then* delivery readiness is blocked (`VERIFICATION_FAILED` / `NEEDS_REVIEW`) without altering or weakening gate conditions.

### FR-24: Supervised Tirion Bounded Coding Execution (`Must` — Proposed M7)
- **Description:** Omega supervises headless `tirion --prompt ... --format result-json` inside an isolated workspace container strictly within `RemediationPlan.allowed_paths` and change caps ([ADR-011](../decisions/ADR-011-tirion-supervised-coding-worker.md), [ADR-015](../decisions/ADR-015-sandbox-isolation-for-agent-execution.md)).
- **Acceptance Criteria:**
  - *Given* an approved `RemediationPlan`, *when* Tirion completes or times out (`143`), *then* `DIFF_POLICY` validates 100% of touched paths before `--network=none` verification runs; zero Control-Plane secrets are exposed to Tirion.

---

## 2. Non-Functional Requirements

| Area | Requirement | Measurable Target (`Proposed Default` unless marked `Confirmed`) |
| --- | --- | --- |
| **Security** | Least privilege, encrypted secrets, isolated execution, server-side workspace authorization, auditability (`Confirmed`). | 0 cross-workspace reads/writes; 0 host-secret exposures in sandbox tests; 100% webhook HMAC verification. |
| **Reliability** | Idempotent webhook/job handling, bounded retries, explicit terminal states, crash recovery, and `>= 6h` unattended stability (`Confirmed` + Night Shift). | 100% duplicate webhook delivery suppression; pull-the-plug `SIGKILL` resume without repeating completed supersteps; `>= 6h` continuous run with readable timestamped logs. |
| **Performance** | Asynchronous long-running execution; responsive API and dashboard (`Confirmed`). | Control-plane read APIs p95 < 300 ms; job enqueue < 500 ms; UI polls/streams run progress within 5 s. |
| **Maintainability** | Modular monolith boundaries, explicit schemas, structured logs, versioned APIs (`/api/v1`). | Clean module dependency graph; OpenAPI schema generated/tested in CI. |
| **Extensibility** | Language & analyzer adapters pluggable without rewriting core orchestrator (`Confirmed`). | Adding a second language adapter requires implementing `AnalyzerAdapter` + sandbox image profile only. |
| **Privacy & Retention** | Minimal retention by default; ephemeral source checkouts (`Confirmed`). | Sandbox destroyed immediately on terminal state / TTL (<= 30 min max TTL); 0 raw source files in PostgreSQL by default. |
| **Observability** | End-to-end correlation across API, queue, worker, sandbox, and GitHub (`Confirmed`). | 100% logs/traces carry `request_id`, `workspace_id`, `repository_id`, and `scan_id`/`agent_run_id`. |

---

## 3. Error States and Edge Cases

| Scenario / Edge Case | Expected System Behavior | User-Facing State & Recovery |
| --- | --- | --- |
| **Empty or non-Java repository** | Language detector finds no supported Java/Maven/Gradle build manifest. | Scan ends with `REPOSITORY_UNSUPPORTED` (or partial metadata scan); clear guidance showing supported stacks; no remediation attempted. |
| **Large repository / monorepo exceeding timeout or file cap** | Enforce max file count and wall-clock scan budget; do not OOM worker/sandbox. | Partial or `ANALYSIS_TIMEOUT` result with explicit note on skipped paths; advise configuring `exclusion_rules` or module root. |
| **Repository has no test suite or failing baseline tests** | Record baseline test status honestly (`no_tests_detected` or `baseline_tests_failing`). | Do not fabricate passing verification; remediation blocked or restricted to safe non-test-verified policy (`NEEDS_REVIEW`) unless baseline tests pass. |
| **Flaky test during verification** | Verification fails non-deterministically; bounded recovery runs within max retries. | If unresolved within retry budget, stop safely (`FAILED` / `NEEDS_REVIEW`), retain raw test logs, never mark `VERIFIED`. |
| **Base branch advances while remediation runs (stale SHA / merge conflict)** | PR Publisher detects conflict or stale base during push/PR creation. | Do not force-push over other branches; mark `PR_PUBLICATION_FAILED` or `NEEDS_REVIEW` and allow user to re-run against new `HEAD`. |
| **GitHub App uninstalled or permissions revoked mid-run** | GitHub client catches `401`/`403`; classifies as `GITHUB_PERMISSION_DENIED`. | Halt job cleanly (no retry storm), clean up sandbox, mark repository connection `DEGRADED`/`REVOKED`, show reconnect prompt. |
| **GitHub / LLM API rate limit hit** | Respect `Retry-After` / reset headers with bounded jittered backoff. | Job remains in queued/backoff state up to deadline; transitions to `RATE_LIMITED` failure if budget exceeded. |
| **Patch touches excluded or prohibited path** | Diff Policy Validator rejects patch immediately prior to verification/publication. | Transition to `POLICY_BLOCKED` (`NEEDS_REVIEW`), discard patch from branch push, log security/policy `audit_event`. |
| **Secret detected in generated diff or test output** | Secret scanner blocks PR publication and redacts log artifact before storage. | Transition to `POLICY_BLOCKED` / `FAILED`, log `audit_event`, never push secret to GitHub. |
| **User cancels active run or triggers Kill Switch** | Orchestrator marks run `CANCELLED`, sends termination signal to sandbox, triggers `sandbox.cleanup`. | UI immediately shows `CANCELLING` → `CANCELLED`; sandbox verified destroyed. |

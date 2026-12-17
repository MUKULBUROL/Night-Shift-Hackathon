# Low-Level Design (LLD): Codebase Caretaker

**Status:** Baseline Implementation Specification (`Confirmed` workflow states & contracts; `Proposed Default` numeric parameters explicitly labeled)

---

## 1. Modular Monolith Package Structure

Regardless of final backend language ([ADR-002](../decisions/ADR-002-backend-api-stack-evaluation.md)), the application core enforces strict domain module boundaries:

| Module | Core Entities / Services | Public Module Interface (Internal Contract) |
| --- | --- | --- |
| `identity` | `User`, `Session`, `Workspace`, `Membership`, `AuthService` | `authorizeWorkspace(userId, workspaceId, requiredRole)` |
| `github` | `GitHubInstallation`, `RepositoryConnection`, `WebhookDelivery`, `GitHubClient` | `mintScopedToken(installationId, repoIds, permissions)`, `verifyWebhook(...)`, `createBranchAndPR(...)` |
| `repository` | `Repository`, `RepositorySettings`, `ScanProfile`, `RepositoryService` | `getRepoWithPolicy(workspaceId, repoId)` |
| `scan` | `ScanRun`, `ScanArtifact`, `ScanCoordinator` | `enqueueScan(repoId, commitSha, triggerType, profile)` |
| `analysis` | `AnalyzerAdapter`, `JavaAnalyzerAdapter`, `FindingNormalizer` | `runAnalysis(sandboxId, repoMetadata, profile)` → `NormalizedFinding[]` |
| `findings` | `Finding`, `FindingOccurrence`, `PriorityScore`, `FindingService` | `upsertAndScoreFindings(scanRunId, normalizedFindings, policy)` |
| `policy` | `AutonomyPolicy`, `ExclusionRule`, `ChangeBoundary`, `PolicyEvaluator` | `evaluateEligibility(finding, policy)`, `validatePlan(plan, policy)`, `validateDiff(diff, plan, exclusions)` |
| `agent` | `AgentRun`, `Plan`, `OrchestratorService`, `LLMGateway` | `executeAgentRun(agentRunId)` |
| `sandbox` | `Sandbox`, `SandboxCommand`, `SandboxArtifact`, `SandboxManager` | `provision(limits)`, `exec(sandboxId, allowlistedCmd)`, `readFiles(sandboxId, paths)`, `applyPatch(sandboxId, patch)`, `destroy(sandboxId)` |
| `verification` | `VerificationRun`, `CheckResult`, `VerificationRunner` | `runVerification(sandboxId, plan, repoBuildMeta)` → `VerificationRun` |
| `remediation` | `Remediation`, `RemediationPlan`, `Patch`, `Branch` | `planAndPatch(context, policy)` |
| `pull_request` | `PullRequestRecord`, `PublicationAttempt`, `PRPublisher` | `publishVerifiedRemediation(remediationId)` |
| `audit` | `AuditEvent`, `UsageRecord`, `AuditService` | `recordEvent(workspaceId, actor, action, target, metadata)` |

---

## 2. Orchestration State Machine (`Confirmed`)

Every `agent_run` (and coordinated `scan_run` / `remediation` workflow) follows an explicit persisted state machine. No state transition is held solely in memory.

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> PREPARING: Worker claims job
    QUEUED --> CANCELLED: User cancel / Kill switch

    PREPARING --> CHECKING_OUT: Sandbox provisioned
    PREPARING --> FAILED: Sandbox provision exhausted

    CHECKING_OUT --> ANALYZING: Pinned SHA checked out
    CHECKING_OUT --> FAILED: GitHub auth / checkout error

    ANALYZING --> PRIORITIZING: Findings normalized
    ANALYZING --> FAILED: Unsupported repo / fatal timeout

    PRIORITIZING --> PLANNING: Eligible finding selected
    PRIORITIZING --> COMPLETED: Scan-only or 0 eligible items
    PRIORITIZING --> FAILED: Policy lookup error

    PLANNING --> EDITING: Plan passes policy gate
    PLANNING --> NEEDS_REVIEW: High risk / policy blocked / low confidence
    PLANNING --> FAILED: Invalid plan after schema retries

    EDITING --> VERIFYING: Patch applied in sandbox
    EDITING --> FAILED: Patch apply / scope error

    VERIFYING --> PUBLISHING: All required checks PASS
    VERIFYING --> RECOVERING: Check failed & retries remaining
    VERIFYING --> NEEDS_REVIEW: Incomplete checks / ambiguity
    VERIFYING --> FAILED: Verification failed & retries exhausted

    RECOVERING --> EDITING: Bounded repair patch generated
    RECOVERING --> NEEDS_REVIEW: Repair requires scope expansion
    RECOVERING --> FAILED: Recovery error / budget exceeded

    PUBLISHING --> COMPLETED: Branch pushed & PR opened
    PUBLISHING --> FAILED: PR publish failed (patch preserved)

    NEEDS_REVIEW --> QUEUED: Human approves / resumes
    NEEDS_REVIEW --> CANCELLED: Human dismisses

    COMPLETED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
```

### Crash Recovery & Invariants
- **Persisted Transition Log:** Every state transition atomically updates `agent_runs.status`, `updated_at`, and appends a step timestamp/summary before dispatching the next step.
- **Worker Restart:** A lease/heartbeat (`worker_lease_expires_at`) lets a replacement worker reclaim orphaned in-flight jobs. If a sandbox was lost mid-run, the worker cleanly tears down any stale sandbox ID and restarts from `PREPARING` (if idempotent/within attempt cap) or marks `FAILED` with `SANDBOX_LOST`.
- **Immutable Terminal States:** `COMPLETED`, `FAILED`, and `CANCELLED` are immutable. Re-running creates a new `agent_run` / `remediation` linked to the prior attempt.
- **Guaranteed Cleanup:** Transitioning to `COMPLETED`, `FAILED`, `CANCELLED`, or `NEEDS_REVIEW` always enqueues/executes `sandbox.cleanup` synchronously or via high-priority cleanup job.

---

## 3. Event-Driven Job & Idempotency Contracts

| Job / Event Name | Trigger | Idempotency Key | Worker Action |
| --- | --- | --- | --- |
| `repository.scan.requested` | Manual UI/API or Schedule tick | `repo_id + commit_sha + scan_profile` | Creates/reuses non-failed `scan_run`, provisions sandbox, runs analysis pipeline. |
| `github.pull_request.opened_or_synchronized` | GitHub webhook (`pull_request`) | `github_delivery_id` | Deduplicates delivery, verifies repo is `selected`, enqueues scoped `scan_run` on PR `head.sha`. |
| `repository.scan.completed` | Analysis completes | `scan_id` | Updates health metrics; if autonomous remediation enabled, enqueues eligible top finding(s). |
| `remediation.requested` | Policy engine or manual user click | `finding_id + source_commit_sha + policy_version` | Creates `agent_run` + `remediation`, runs Planning → Editing → Verification. |
| `remediation.verify` | Patch applied in sandbox | `remediation_id + patch_version` | Runs full deterministic `VerificationRunner` pipeline. |
| `github.pull_request.publish` | Verification passed & policy allows | `remediation_id + patch_hash` | Mints short-lived write token, pushes `caretaker/...` branch, creates PR once. |
| `sandbox.cleanup` | Terminal transition or TTL expiry | `sandbox_id` | Destroys container/VM, deletes temp credentials, marks `sandbox.destroyed_at`. |

---

## 4. Transparent Prioritization Model

Codebase Caretaker computes a deterministic weighted `priority_score` in `[0.0, 100.0]` (`Proposed Default` weights; tunable via benchmark evaluation):

$$\text{PriorityScore} = 100 \times (0.30 \cdot I + 0.25 \cdot C + 0.15 \cdot S + 0.15 \cdot R + 0.15 \cdot E)$$

| Factor | Symbol | Weight (`Proposed Default`) | Normalization Rule (`0.0` to `1.0`) |
| --- | --- | --- | --- |
| **Impact / Severity** | $I$ | `30%` | `INFO=0.10`, `LOW=0.30`, `MEDIUM=0.60`, `HIGH=0.85`, `CRITICAL=1.00` |
| **Confidence** | $C$ | `25%` | Deterministic rule support + contextual verification (`0.0`–`1.0`) |
| **Scope / Frequency** | $S$ | `15%` | Normalized blast radius / occurrences across hot modules (capped at `1.0`) |
| **Risk Reduction** | $R$ | `15%` | Expected defect/maintenance reduction (`RELIABILITY` / missing critical tests weighted higher) |
| **Effort / Reversibility** | $E$ | `15%` | Inverse of estimated change surface: small, localized, reversible fixes score closer to `1.0` |

**Hard Policy Override:** High-risk architectural changes, protected paths, or security/secret findings are **excluded from autonomous remediation regardless of `priority_score`**.

---

## 5. Remediation Plan JSON Contract (`remediation_plans.plan_json`)

Every remediation must produce and validate this contract before `EDITING` begins:

```json
{
  "plan_version": "1.0",
  "finding_ids": ["7b9f8c2a-4d1e-4b72-9c3a-112233445566"],
  "source_commit_sha": "a1b2c3d4e5f6789012345678901234567890abcd",
  "policy_version": 3,
  "risk_tier": "LOW",
  "problem_statement": "SubscriptionService.cancelSubscription() dereferences nullable paymentMethod without guard.",
  "intended_behavior": "Add explicit null/empty guard throwing DomainValidationException and add unit test covering missing paymentMethod.",
  "allowed_paths": [
    "src/main/java/com/acme/sub/service/SubscriptionService.java",
    "src/test/java/com/acme/sub/service/SubscriptionServiceTest.java"
  ],
  "prohibited_paths": [
    "src/main/resources/db/migration/**",
    "pom.xml"
  ],
  "edit_steps": [
    "Guard nullable paymentMethod before calling getProviderId().",
    "Add JUnit 5 test cancelSubscription_throwsWhenPaymentMethodMissing()."
  ],
  "expected_side_effects": "Throws DomainValidationException instead of NullPointerException on invalid input.",
  "required_checks": ["DIFF_POLICY", "SECRET_SCAN", "STATIC_ANALYSIS", "TARGETED_TESTS", "BUILD"],
  "bounds": {
    "max_changed_files": 2,
    "max_diff_lines": 120,
    "max_execution_seconds": 300,
    "max_recovery_retries": 2
  },
  "stop_conditions": [
    "Requires editing files outside allowed_paths",
    "Requires database schema or dependency changes",
    "Existing baseline tests fail unrelated to target class"
  ]
}
```

---

## 6. Verification Pipeline & Bounded Recovery

### 6.1 Deterministic Verification Steps (Executed in Order)
1. **Patch Format & Scope Check (`DIFF_POLICY`):** Confirm valid unified diff, `changed_files <= max_changed_files`, `diff_lines <= max_diff_lines`, and **100%** of modified paths match `allowed_paths` and zero match `exclusion_rules` / `prohibited_paths`.
2. **Secret & Binary Scan (`SECRET_SCAN`):** Scan diff and newly created files for API keys, private keys, JWTs, passwords, `.class`/`.jar` binaries, or unexpected untracked artifacts.
3. **Formatter / Linter / Static Analysis (`STATIC_ANALYSIS`):** Run configured Java tools (e.g., Checkstyle / SpotBugs / PMD) on modified files/modules.
4. **Targeted Tests (`TARGETED_TESTS`):** Run unit/slice tests for affected package/classes (e.g., `mvn test -Dtest=SubscriptionServiceTest`).
5. **Budgeted Suite (`SUITE_TESTS`):** Run full test suite when within `max_execution_seconds` budget; if skipped due to budget, record explicitly as `SKIPPED_BUDGET` (never `PASS`).
6. **Build / Compile (`BUILD`):** Run full compilation/package check without skipping tests (`mvn test-compile` / `mvn verify`).
7. **Coverage Delta (`COVERAGE`):** Capture JaCoCo delta if configured; record `UNAVAILABLE` if repository lacks coverage plugin.
8. **Plan-vs-Diff Drift Check (`PLAN_DRIFT`):** Verify diff matches `intended_behavior` with no extraneous edits.
9. **Evidence Persistence:** Persist `verification_checks` row with `command_label`, `exit_code`, `duration_ms`, and redacted `output_ref`.

> **Invariant (`Confirmed`):** Only exit code `0` from the actual deterministic tool marks a check `PASSED`. If required tests cannot run, `verification_run.status` is `INCOMPLETE`, blocking autonomous verified PR publication.

### 6.2 Bounded Recovery Rules
- **Transient Infra Failures** (network blip, sandbox startup timeout): Exponential backoff up to `Proposed Default: 2` infra retries.
- **Code/Test Verification Failures:** Up to `max_recovery_retries` (`Proposed Default: 2`) repair iterations (`VERIFYING` → `RECOVERING` → `EDITING` → `VERIFYING`).
- **Never Retry as Code Failures:** `GITHUB_PERMISSION_DENIED`, `POLICY_BLOCKED`, `SECRET_DETECTED`, or `SCOPE_EXPANSION_REQUIRED`.
- **No Scope Widening:** Recovery cannot alter `allowed_paths` or relax `autonomy_policy`.

---

## 7. Canonical Error Model

| Error Code | Category | Retryable? | System Handling |
| --- | --- | --- | --- |
| `GITHUB_PERMISSION_DENIED` | Auth / GitHub | No | Stop run immediately; mark repo permissions degraded; show missing scope in UI. |
| `REPOSITORY_UNSUPPORTED` | Analysis | No | Complete with unsupported/partial status; explain supported Java/Spring Boot scope. |
| `ANALYSIS_TIMEOUT` | Execution | Limited | Destroy sandbox; preserve partial info if any; retry once if transient or stop. |
| `SANDBOX_PROVISION_FAILED` | Infra | Yes (bounded) | Retry with exponential backoff; alert ops if sustained. |
| `POLICY_BLOCKED` | Safety / Policy | No | Stop before edit/publish; transition to `NEEDS_REVIEW` or `FAILED`; log `audit_event`. |
| `VERIFICATION_FAILED` | Quality Gate | Bounded repair | Enter `RECOVERING` up to `max_recovery_retries`; otherwise stop & retain logs. |
| `VERIFICATION_INCOMPLETE` | Quality Gate | No | Block verified PR label; transition to `NEEDS_REVIEW` with missing check reason. |
| `PR_PUBLICATION_FAILED` | GitHub Delivery | Safe idempotent retry | Retain verified patch artifact; retry idempotent API call or report conflict. |
| `RATE_LIMITED` | External API | Yes (respect reset) | Backoff until `Retry-After` / reset timestamp; do not tight-loop. |
| `BUDGET_EXCEEDED` | Cost / Abuse | No | Halt active run cleanly; notify workspace admin; log `audit_event`. |

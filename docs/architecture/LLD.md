# Low-Level Design (LLD): Codebase Caretaker

**Status:** Post-M5 Reconciled Specification (M1–M5 Python modules implemented; Omega durable workflow orchestration, `remediation`, `verification`, and `PRPublisher` `PROPOSED` for `M6`–`M8` per [ADR-009](../decisions/ADR-009-omega-execution-ownership.md)–[ADR-014](../decisions/ADR-014-crash-recovery-and-idempotency.md))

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
| `agent` | `AgentRun`, `LLMGateway`, `OmegaWorkflowClient` (`M5` `LLMGateway` implemented; Omega bridge `M6`) | `enrich_findings_with_budget(...)`, `submitWorkflow(agentRunId)` |
| `sandbox` | `Sandbox`, `SandboxCommand`, `SandboxArtifact`, `SandboxManager` | `provision(limits)`, `exec(sandboxId, allowlistedCmd)`, `readFiles(sandboxId, paths)`, `applyPatch(sandboxId, patch)`, `destroy(sandboxId)` |
| `verification` | `VerificationRun`, `CheckResult`, `VerificationRunner` (`M7` planned; currently stub) | `runVerification(sandboxId, plan, repoBuildMeta)` → `VerificationRun` (including `SONAR_QUALITY_GATE`) |
| `remediation` | `Remediation`, `RemediationPlan`, `TirionWorkerAdapter` (`M7` planned; currently stub) | `planAndPatch(context, policy)` |
| `pull_request` | `PullRequestRecord`, `PRPublisher` (`M8` planned) | `publishVerifiedRemediation(remediationId)` |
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

### Crash Recovery & Idempotency Invariants (`PROPOSED` M6 — [ADR-013](../decisions/ADR-013-durable-workflow-state-and-postgresql.md), [ADR-014](../decisions/ADR-014-crash-recovery-and-idempotency.md))
- **Single Workflow Engine Authority:** Multi-step state progression is owned by **stock `omega serve --run-store-url`** rather than an independent Python state machine. Omega persists `after_superstep` checkpoints directly in PostgreSQL (`omega_studio.*`), while Caretaker correlates `agent_runs` (`omega_thread_id`, `omega_run_id`, `status`, `current_step_label`). *(Note: `scan_runs.status` may also hold `"PARTIAL"` when non-fatal analyzer/enrichment degradation occurs while `agent_runs.status` completes as `COMPLETED`.)*
- **At-Least-Once In-Flight Replay Semantics:** Because Omega re-runs the superstep that was in flight when `SIGKILL` occurred (and requires `annotations: { idempotent: true }` on resumable tools), each superstep holds at most **one logical side-effect stage**, and every external write (`FindingOccurrence` upsert on `(finding_id, scan_run_id)`, `UsageRecord` on `idempotency_key`, `RemediationPlan`, `PullRequestRecord`) MUST enforce deterministic idempotency keys.
- **Worker & Sandbox Restart:** On restart, startup reconciliation reaps orphaned Docker containers labeled `caretaker.managed=true`, waits out Omega's runtime lease expiry (~30s, backing off on `409 ConflictError` while `status == "running"`), and calls `omega-client` `runs.continue_run(omega_run_id)` once Omega transitions `running -> interrupted`.
- **Immutable Terminal States:** `COMPLETED`, `FAILED`, and `CANCELLED` are immutable. Re-running creates a new `agent_run` / `remediation` linked to the prior attempt.
- **Guaranteed Cleanup:** Transitioning to `COMPLETED`, `FAILED`, `CANCELLED`, or `NEEDS_REVIEW` always executes `sandbox.destroy` unconditionally (`AT-13`).

---

## 3. Event-Driven Job & Idempotency Contracts

| Job / Event Name | Trigger | Idempotency Key | Worker / Omega Action |
| --- | --- | --- | --- |
| `repository.scan.requested` | Manual UI/API or Omega Schedule tick | `repo_id + commit_sha + scan_profile` (plus `Idempotency-Key` planned `M8`) | Creates/reuses non-failed `scan_run`, submits Omega workflow (`idempotency_key`), provisions `--network=none` sandbox, runs analysis pipeline. |
| `github.pull_request.opened_or_synchronized` | GitHub webhook (`pull_request`) | `github_delivery_id` | Deduplicates delivery in `webhook_deliveries`, verifies repo is `selected`, dispatches ARQ → Omega scan on PR `head.sha`. |
| `repository.scan.completed` | Analysis completes | `scan_id` | Updates `health_summary`; if autonomous remediation enabled, submits eligible top finding(s) to Omega remediation workflow. |
| `remediation.requested` | Policy engine or manual user click | `finding_id + source_commit_sha + policy_version` | Creates `agent_run` + `remediation`, runs Omega Planner → Policy Gate → Supervised Tirion Edit → Verification → SonarQube Gate. |
| `remediation.verify` | Patch applied in sandbox | `remediation_id + patch_hash + attempt_number` | Runs deterministic `VerificationRunner` (`DIFF_POLICY`..`BUILD`) + `SONAR_QUALITY_GATE`. |
| `github.pull_request.publish` | Verification & SonarQube Gate passed | `remediation_id + patch_hash` | Checks existing `pull_requests` & GitHub `head` PR, mints short-lived write token, pushes `caretaker/...` branch, opens PR once. |
| `sandbox.cleanup` | Terminal transition, crash recovery, or TTL expiry | `sandbox_id` | Destroys container/VM, deletes temp credentials, marks `sandbox.destroyed_at`. |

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

Every remediation must produce and validate this contract (`RemediationPlanContract` in `packages/domain/schemas.py`, `extra="forbid"`) before `EDITING` begins:

```json
{
  "plan_version": "1.0",
  "finding_ids": ["7b9f8c2a-4d1e-4b72-9c3a-112233445566"],
  "source_commit_sha": "a1b2c3d4e5f6789012345678901234567890abcd",
  "policy_version": 3,
  "risk_tier": "LOW",
  "problem_statement": "SubscriptionService.cancelSubscription() dereferences nullable paymentMethod without guard.",
  "root_cause_hypothesis": "paymentMethodId is nullable for invoice-only subscriptions, but cancelSubscription() invokes getProviderId() unconditionally.",
  "intended_behavior": "Add explicit null/empty guard throwing DomainValidationException and add unit test covering missing paymentMethod.",
  "allowed_paths": [
    "src/main/java/com/acme/sub/service/SubscriptionService.java",
    "src/test/java/com/acme/sub/service/SubscriptionServiceTest.java"
  ],
  "prohibited_paths": [
    "src/main/resources/db/migration/**",
    "pom.xml",
    "sonar-project.properties"
  ],
  "edit_steps": [
    "Guard nullable paymentMethod before calling getProviderId().",
    "Add JUnit 5 test cancelSubscription_throwsWhenPaymentMethodMissing()."
  ],
  "expected_side_effects": "Throws DomainValidationException instead of NullPointerException on invalid input.",
  "required_checks": ["DIFF_POLICY", "SECRET_SCAN", "STATIC_ANALYSIS", "TARGETED_TESTS", "BUILD"],
  "verification_commands": [
    "mvn test -Dtest=SubscriptionServiceTest",
    "mvn test-compile"
  ],
  "rollback_considerations": "Single-branch change confined to SubscriptionService and its unit test; revert via git revert or closing the PR.",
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
9. **SonarQube Quality Gate (`SONAR_QUALITY_GATE`, `PROPOSED` M7):** When the target repository has SonarQube configured (`sonar_project_key` / SonarQube Cloud integration), verify branch/PR quality gate status (`get_project_quality_gate_status`) returns `OK`/`PASSED` without altering gate rules ([ADR-012](../decisions/ADR-012-sonarqube-quality-gate-authority.md)). If the customer repository has no SonarQube project configured, record `UNAVAILABLE` honestly (never `PASSED`) and disclose offline verification scope.
10. **Evidence Persistence:** Persist `verification_checks` row with `command_label`, `exit_code`, `duration_ms`, and redacted `output_ref`.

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

---
name: github-pr-delivery
description: Publish a verified Codebase Caretaker remediation to a dedicated non-default branch and open an evidence-backed GitHub Pull Request. Never push to default/protected branches and never auto-merge.
---

# GitHub PR Delivery

## Authority & Non-Negotiable Rules
- **Pre-condition Gate:** Only run when `verification_run.status == PASSED`, `SONAR_QUALITY_GATE` (when required) is `PASSED`, and `PolicyEvaluator` confirms eligibility.
- **Branch Safety:** Hard-block any target branch equal to `repository.default_branch` or matching protected branch rules. Always use a dedicated branch: `caretaker/<finding-short-id>-<slug>`.
- **No Auto-Merge:** Never invoke GitHub merge APIs or enable auto-merge in the MVP, and never promote/mark a PR ready when SonarQube Quality Gate fails. Human review and merge remain mandatory.
- **Scoped Write Token:** Mint a short-lived GitHub App installation token scoped strictly to the single `github_repo_id` with `contents:write` and `pull_requests:write`. Only `PRPublisher` holds write tokens (never Tirion or `--network=none` sandboxes).

## Procedure
1. **Pre-Flight Re-Check:** Verify `repository.selected == true`, `verification_run.status == PASSED`, `SONAR_QUALITY_GATE == PASSED` (where configured), `branch_name != default_branch`, `SECRET_SCAN == PASSED`, and no existing open PR in `pull_requests` for `(remediation_id)` (idempotency guard).
2. **Idempotent Branch Push:** Push verified commit(s) cleanly to `caretaker/<finding-short-id>-<slug>` without `--force` over unrelated branches.
3. **Construct Evidence-Backed PR Body:** Include:
   - Problem statement and `finding_id` / `rule_id`
   - Exact `source_commit_sha` and risk tier (`LOW` or `MEDIUM` with explicit disclosure)
   - Changed files and concise rationale (noting bounded Tirion execution where used)
   - Exact deterministic verification table (`command_label`, `exit_code`, `duration_ms`, `SONAR_QUALITY_GATE` status, any `SKIPPED_BUDGET` / `UNAVAILABLE` notes)
   - Known limitations and rollback instructions (`git revert` / close PR)
4. **Open PR & Persist Records:** Create PR via GitHub API, persist `pull_requests` row (`github_pr_number`, `url`, `base_sha`, `head_sha`), emit `audit_event` (`pull_request.published`), and revoke/discard ephemeral token.

## Failure Handling
If branch push or PR creation fails (e.g., stale base SHA or rate limit), retain the verified patch artifact, classify as `PR_PUBLICATION_FAILED` or `RATE_LIMITED`, and never silently fall back to pushing to `default_branch`.

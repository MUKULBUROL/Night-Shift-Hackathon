---
name: fix-verification
description: Deterministically verify a proposed remediation patch inside the isolated sandbox and capture machine-readable check evidence. Use after applying any patch and before any GitHub branch push or PR publication.
---

# Fix Verification Pipeline

## Authority & Non-Negotiable Rules
- **LLM statements are never verification evidence.** Only captured tool execution with `exit_code == 0` marks a check `PASSED`.
- If required tests cannot execute or do not exist, mark `verification_run.status` as `INCOMPLETE` (never `PASSED`).
- Bounded recovery (`RECOVERING`) may attempt at most `max_recovery_retries` (`2` default) and must **never** widen `allowed_paths` or skip checks.

## Mandatory Sequential Checks
1. **`DIFF_POLICY`:** Parse unified diff; verify `changed_files <= max_changed_files`, `diff_lines <= max_diff_lines`, 100% of changed paths are inside `plan.allowed_paths`, and 0 match `exclusion_rules`.
2. **`SECRET_SCAN`:** Scan diff and new files for tokens, keys, passwords, `.class`/`.jar` binaries, or unexpected untracked files.
3. **`STATIC_ANALYSIS`:** Run repository-configured linter/static checks (e.g., SpotBugs / PMD / Checkstyle) on modified modules.
4. **`TARGETED_TESTS`:** Run unit/slice tests covering modified classes (using validated class/method selectors only).
5. **`SUITE_TESTS`:** Run full test suite if within execution budget; otherwise record `SKIPPED_BUDGET` explicitly.
6. **`BUILD`:** Run full compile/package check (`mvn test-compile` / `mvn verify` without `-DskipTests`).
7. **`COVERAGE`:** Capture JaCoCo delta if configured; record `UNAVAILABLE` if unsupported.
8. **`PLAN_DRIFT`:** Confirm diff implements `plan.intended_behavior` with no extraneous edits.

## Output Contract
Persist one `verification_run` and individual `verification_checks` (`check_type`, `command_label`, `status`, `exit_code`, `duration_ms`, redacted `output_ref`). Block `PUBLISHING` unless all required checks report `PASSED`.

---
name: remediation-policy
description: Enforce Codebase Caretaker autonomy boundaries, risk tiers, exclusion rules, and escalation gates before any code edit or remediation plan is executed. Use whenever evaluating a finding or validating a remediation plan.
---

# Remediation Policy Gate

## Authority & Non-Negotiable Rules
- Policy enforcement is **deterministic** (`PolicyEvaluator` + `DIFF_POLICY`) and overrides any LLM, Omega agent, or Tirion suggestion.
- Never allow Omega Planner or Tirion (`tirion --prompt`) to widen `allowed_paths`, relax `exclusion_rules`, disable `SONAR_QUALITY_GATE`, or modify `default_branch` / protected branches.
- Never auto-remediate `HIGH` risk, security-sensitive, secret-related, database migration, `sonar-project.properties`, or build-dependency changes in the MVP.

## Risk Tier Classification
| Tier | Criteria | MVP Behavior |
| --- | --- | --- |
| `LOW` | Localized `CODE_QUALITY` cleanup, missing unit tests, or bounded `RELIABILITY` null/exception guard within `<= max_files_per_pr` and `<= max_diff_lines` with high confidence. | Eligible if category is enabled in `autonomy_policy`. |
| `MEDIUM` | Bounded multi-file refactor or exception normalization within policy limits and verifiable by tests. | Eligible only if policy permits + verified + explicitly disclosed in PR. |
| `HIGH` | Architectural changes, schema/migrations (`db/migration/**`), auth/crypto/security code, `pom.xml`/`build.gradle`, `.github/workflows/**`, or exceeding file/diff caps. | **Blocked from auto-edit** → escalate to `NEEDS_REVIEW`. |

## Mandatory Escalation (`NEEDS_REVIEW`) Triggers
Stop immediately and transition to `NEEDS_REVIEW` if any apply:
1. Finding falls in `HIGH` risk or matches `exclusion_rules` / `prohibited_paths`.
2. Confidence is below policy threshold (`< 0.70` default for `RELIABILITY`).
3. Baseline tests already fail on `source_commit_sha`.
4. Required fix exceeds `max_files_per_pr` or `max_diff_lines` or requires scope expansion during recovery.

## Planning → Tirion Execution → Approval Boundary
- **Omega Planner:** Proposes `RemediationPlan` JSON (`allowed_paths`, `prohibited_paths`, `intended_behavior`, `bounds`).
- **Deterministic Gate:** `PolicyEvaluator` validates plan before Tirion is invoked; `HIGH` risk or policy-blocked routes emit Omega HITL approval interrupts (`requireApproval` / `NEEDS_REVIEW`).
- **Tirion Worker (`Solver`):** Runs bounded inside an isolated code-gen container; post-edit `DIFF_POLICY` rejects any diff outside `allowed_paths` before offline verification begins.

## Verification Step
Validate every `RemediationPlan` against `autonomy_policy`, `exclusion_rules`, and `bounds` before transitioning from `PLANNING` to `EDITING`, and re-validate the final diff against `allowed_paths` and `prohibited_paths` prior to `VERIFYING` and `PUBLISHING`.

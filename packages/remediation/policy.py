"""Deterministic remediation policy evaluator and diff scope enforcement (M7-02 / AT-07)."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

from packages.domain.enums import (
    AutonomyMode,
    FindingCategory,
    FindingEligibility,
    FindingStatus,
    RiskTier,
)
from packages.domain.errors import PolicyBlockedError
from packages.domain.schemas import AutonomyPolicyInput, RemediationPlanContract
from packages.github_integration.safety import is_blocked_file_path, validate_repo_relative_path
from packages.sandbox_adapter.allowlist import (
    parse_unified_diff_paths,
    validate_diff_against_allowed_paths,
)

MANDATORY_PROHIBITED_GLOBS: tuple[str, ...] = (
    "src/main/resources/db/migration/**",
    "db/migration/**",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "settings.gradle.kts",
    "sonar-project.properties",
    ".github/**",
    ".env*",
    "secrets/**",
)


def matches_any_glob(path: str, patterns: list[str] | tuple[str, ...]) -> str | None:
    """Return the first matching glob pattern for a repository-relative path, else None."""
    normalized = path.replace("\\", "/").lstrip("/")
    for pattern in patterns:
        pat = pattern.strip().replace("\\", "/").lstrip("/")
        if not pat:
            continue
        if fnmatch.fnmatch(normalized, pat):
            return pattern
        # Support `dir/**` matching nested paths in Python fnmatch reliably
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if normalized == prefix or normalized.startswith(f"{prefix}/"):
                return pattern
    return None


def count_diff_lines(diff_text: str) -> int:
    """Count added and removed content lines in a unified diff (excluding file headers)."""
    count = 0
    for line in diff_text.splitlines():
        if line.startswith(("+++ ", "--- ", "diff --git ", "@@ ")):
            continue
        if line.startswith("+") or line.startswith("-"):
            count += 1
    return count


@dataclass(frozen=True)
class PolicyDecision:
    """Deterministic eligibility/approval outcome for a finding or remediation plan."""

    allowed: bool
    requires_hitl_approval: bool
    eligibility: FindingEligibility
    reason: str
    matched_rules: list[str] = field(default_factory=list)


class PolicyEvaluator:
    """Deterministic security and autonomy policy gate overriding LLM/Tirion outputs."""

    @staticmethod
    def evaluate_finding(
        *,
        file_path: str,
        rule_id: str,
        category: str,
        risk_tier: str,
        confidence: float,
        status: str,
        policy: AutonomyPolicyInput,
        exclusion_globs: list[str],
        excluded_rule_ids: list[str] | None = None,
    ) -> PolicyDecision:
        """Determine whether a finding is auto-eligible, needs HITL review, or is policy-blocked."""
        if status in {
            FindingStatus.EXCLUDED.value,
            FindingStatus.FALSE_POSITIVE.value,
            FindingStatus.FIXED.value,
        }:
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=False,
                eligibility=FindingEligibility.EXCLUDED,
                reason=f"Finding is in terminal/suppressed status '{status}'.",
            )

        if excluded_rule_ids and rule_id in set(excluded_rule_ids):
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=False,
                eligibility=FindingEligibility.EXCLUDED,
                reason=f"Rule '{rule_id}' matches repository exclusion rule.",
                matched_rules=[rule_id],
            )

        safe_path = validate_repo_relative_path(file_path)
        if is_blocked_file_path(safe_path):
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=False,
                eligibility=FindingEligibility.POLICY_BLOCKED,
                reason="Finding targets a blocked secret or binary path.",
                matched_rules=[safe_path],
            )

        prohibited_match = matches_any_glob(safe_path, MANDATORY_PROHIBITED_GLOBS)
        if prohibited_match:
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=False,
                eligibility=FindingEligibility.POLICY_BLOCKED,
                reason=f"Path '{safe_path}' matches mandatory protected glob '{prohibited_match}'.",
                matched_rules=[prohibited_match],
            )

        excl_match = matches_any_glob(safe_path, exclusion_globs)
        if excl_match:
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=False,
                eligibility=FindingEligibility.EXCLUDED,
                reason=f"Path '{safe_path}' matches repository exclusion '{excl_match}'.",
                matched_rules=[excl_match],
            )

        if policy.mode == AutonomyMode.ANALYZE_ONLY:
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=True,
                eligibility=FindingEligibility.NEEDS_REVIEW,
                reason="Repository autonomy mode is ANALYZE_ONLY.",
            )

        allowed_cats = {c.value for c in policy.allowed_categories}
        if category not in allowed_cats:
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=True,
                eligibility=FindingEligibility.NEEDS_REVIEW,
                reason=(
                    f"Category '{category}' is not enabled in "
                    "autonomy_policy.allowed_categories."
                ),
            )

        if risk_tier == RiskTier.HIGH.value:
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=True,
                eligibility=FindingEligibility.NEEDS_REVIEW,
                reason="HIGH risk findings require explicit human review (AT-07).",
            )

        if category == FindingCategory.RELIABILITY.value and confidence < 0.70:
            return PolicyDecision(
                allowed=False,
                requires_hitl_approval=True,
                eligibility=FindingEligibility.NEEDS_REVIEW,
                reason=f"RELIABILITY confidence {confidence:.2f} is below 0.70 threshold.",
            )

        if policy.mode == AutonomyMode.MANUAL_APPROVAL:
            return PolicyDecision(
                allowed=True,
                requires_hitl_approval=True,
                eligibility=FindingEligibility.NEEDS_REVIEW,
                reason="Repository autonomy mode requires manual approval before editing.",
            )

        return PolicyDecision(
            allowed=True,
            requires_hitl_approval=False,
            eligibility=FindingEligibility.ELIGIBLE,
            reason="Eligible for bounded autonomous remediation.",
        )

    @staticmethod
    def validate_plan(
        plan: RemediationPlanContract,
        *,
        finding_file_path: str,
        policy: AutonomyPolicyInput,
        exclusion_globs: list[str],
    ) -> RemediationPlanContract:
        """Validate RemediationPlanContract deterministically against bounds and exclusions."""
        if plan.risk_tier == RiskTier.HIGH:
            raise PolicyBlockedError(
                "RemediationPlan risk_tier HIGH cannot be auto-remediated.",
                details={"risk_tier": plan.risk_tier.value},
            )

        if len(plan.allowed_paths) > policy.max_files_per_pr:
            raise PolicyBlockedError(
                "RemediationPlan allowed_paths exceeds policy max_files_per_pr.",
                details={
                    "allowed_count": len(plan.allowed_paths),
                    "max_files_per_pr": policy.max_files_per_pr,
                },
            )

        if plan.bounds.max_changed_files > policy.max_files_per_pr:
            raise PolicyBlockedError(
                "RemediationPlan bounds.max_changed_files exceeds policy limit.",
                details={"max_changed_files": plan.bounds.max_changed_files},
            )

        if plan.bounds.max_diff_lines > policy.max_diff_lines:
            raise PolicyBlockedError(
                "RemediationPlan bounds.max_diff_lines exceeds policy limit.",
                details={"max_diff_lines": plan.bounds.max_diff_lines},
            )

        if plan.bounds.max_recovery_retries > policy.max_retries:
            raise PolicyBlockedError(
                "RemediationPlan bounds.max_recovery_retries exceeds policy limit.",
                details={"max_recovery_retries": plan.bounds.max_recovery_retries},
            )

        normalized_finding_path = validate_repo_relative_path(finding_file_path)
        normalized_allowed: list[str] = []
        for raw_path in plan.allowed_paths:
            safe_path = validate_repo_relative_path(raw_path)
            if is_blocked_file_path(safe_path):
                raise PolicyBlockedError(
                    f"RemediationPlan targets blocked file '{safe_path}'.",
                    details={"path": safe_path},
                )
            prohibited = matches_any_glob(safe_path, MANDATORY_PROHIBITED_GLOBS)
            if prohibited:
                raise PolicyBlockedError(
                    f"RemediationPlan path '{safe_path}' matches prohibited glob '{prohibited}'.",
                    details={"path": safe_path, "matched_rule": prohibited},
                )
            excl = matches_any_glob(safe_path, exclusion_globs)
            if excl:
                raise PolicyBlockedError(
                    f"RemediationPlan path '{safe_path}' matches exclusion rule '{excl}'.",
                    details={"path": safe_path, "matched_rule": excl},
                )
            normalized_allowed.append(safe_path)

        if normalized_finding_path not in normalized_allowed:
            raise PolicyBlockedError(
                "RemediationPlan allowed_paths must include the finding's source file_path.",
                details={"finding_file_path": normalized_finding_path},
            )

        return plan

    @staticmethod
    def validate_diff(
        diff_text: str,
        *,
        plan: RemediationPlanContract,
        exclusion_globs: list[str],
    ) -> list[str]:
        """Validate unified diff paths and line/file counts against RemediationPlan & exclusions."""
        touched = validate_diff_against_allowed_paths(diff_text, plan.allowed_paths)
        all_paths = parse_unified_diff_paths(diff_text)

        for path in all_paths:
            prohibited = matches_any_glob(path, MANDATORY_PROHIBITED_GLOBS) or matches_any_glob(
                path, plan.prohibited_paths
            )
            if prohibited:
                raise PolicyBlockedError(
                    f"Patch modifies prohibited path '{path}'.",
                    details={"path": path, "matched_rule": prohibited},
                )
            excl = matches_any_glob(path, exclusion_globs)
            if excl:
                raise PolicyBlockedError(
                    f"Patch modifies excluded path '{path}'.",
                    details={"path": path, "matched_rule": excl},
                )

        if len(touched) > plan.bounds.max_changed_files:
            raise PolicyBlockedError(
                "Patch exceeds max_changed_files bound.",
                details={
                    "changed_files": len(touched),
                    "max_changed_files": plan.bounds.max_changed_files,
                },
            )

        lines = count_diff_lines(diff_text)
        if lines > plan.bounds.max_diff_lines:
            raise PolicyBlockedError(
                "Patch exceeds max_diff_lines bound.",
                details={"diff_lines": lines, "max_diff_lines": plan.bounds.max_diff_lines},
            )
        return touched

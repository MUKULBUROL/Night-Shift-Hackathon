"""RemediationPlan generation using LLMGateway(task_type='PLAN') with strict contract validation."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from packages.agent_orchestrator.scrubber import sanitize_untrusted_value
from packages.domain.config import Settings
from packages.domain.enums import RiskTier, VerificationCheckType
from packages.domain.interfaces import LLMGateway
from packages.domain.schemas import (
    AutonomyPolicyInput,
    RemediationPlanBounds,
    RemediationPlanContract,
)
from packages.remediation.policy import MANDATORY_PROHIBITED_GLOBS

logger = logging.getLogger(__name__)
_PLAN_SCHEMA: dict[str, Any] = RemediationPlanContract.model_json_schema()


def _infer_test_path(source_file_path: str) -> str | None:
    if source_file_path.startswith("src/main/java/") and source_file_path.endswith(".java"):
        rel = source_file_path[len("src/main/java/") : -len(".java")]
        return f"src/test/java/{rel}Test.java"
    return None


def _infer_test_command(source_file_path: str, build_system: str = "maven") -> list[str]:
    cls_name = Path(source_file_path).stem
    if build_system == "gradle":
        return [f"gradle test --tests *{cls_name}Test", "gradle testClasses"]
    return [f"mvn test -Dtest={cls_name}Test", "mvn test-compile"]


async def generate_remediation_plan(
    *,
    finding_id: str,
    rule_id: str,
    title: str,
    description: str,
    file_path: str,
    risk_tier: str,
    source_commit_sha: str,
    policy_version: int,
    policy: AutonomyPolicyInput,
    exclusion_globs: list[str],
    llm_gateway: LLMGateway | None,
    llm_consent_granted: bool,
    settings: Settings,
    build_system: str = "maven",
    available_test_files: list[str] | None = None,
) -> RemediationPlanContract:
    """Produce a validated RemediationPlanContract using LLMGateway or deterministic fallback."""
    allowed_paths = [file_path]
    inferred_test = _infer_test_path(file_path)
    if (
        inferred_test
        and policy.max_files_per_pr >= 2
        and (available_test_files is None or inferred_test in available_test_files)
    ):
        allowed_paths.append(inferred_test)

    prohibited = sorted(set(MANDATORY_PROHIBITED_GLOBS) | set(exclusion_globs))
    default_commands = _infer_test_command(file_path, build_system=build_system)
    required_checks = [
        VerificationCheckType.DIFF_POLICY,
        VerificationCheckType.SECRET_SCAN,
        VerificationCheckType.STATIC_ANALYSIS,
        VerificationCheckType.TARGETED_TESTS,
        VerificationCheckType.BUILD,
    ]

    if llm_gateway is not None and llm_consent_granted:
        context = sanitize_untrusted_value(
            {
                "finding_id": finding_id,
                "rule_id": rule_id,
                "title": title,
                "description": description,
                "file_path": file_path,
                "risk_tier": risk_tier,
                "source_commit_sha": source_commit_sha,
                "allowed_paths_hint": allowed_paths,
                "prohibited_paths": prohibited,
                "bounds": {
                    "max_changed_files": min(policy.max_files_per_pr, 3),
                    "max_diff_lines": min(policy.max_diff_lines, 150),
                    "max_execution_seconds": 300,
                    "max_recovery_retries": min(policy.max_retries, 2),
                },
            }
        )
        try:
            res = await llm_gateway.generate_structured(
                task_type="PLAN",
                prompt_version="plan_v1",
                system_instructions=(
                    "You are the Codebase Caretaker Planner. Output a strict JSON RemediationPlan "
                    "confined strictly to allowed_paths_hint and never touching prohibited_paths."
                ),
                untrusted_context=context,
                output_json_schema=_PLAN_SCHEMA,
                max_input_tokens=settings.llm_max_input_tokens,
                max_output_tokens=settings.llm_max_output_tokens,
                temperature=0.0,
            )
            return RemediationPlanContract.model_validate(res.parsed_json)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Planner LLM output failed validation; falling back to deterministic plan: %s",
                type(exc).__name__,
            )

    return RemediationPlanContract(
        plan_version="1.0",
        finding_ids=[finding_id],
        source_commit_sha=source_commit_sha,
        policy_version=max(1, policy_version),
        risk_tier=RiskTier(risk_tier),
        problem_statement=title[:2000],
        root_cause_hypothesis=(description or title)[:2000],
        intended_behavior=f"Remediate {rule_id} cleanly within {file_path} without side effects.",
        allowed_paths=allowed_paths,
        prohibited_paths=prohibited,
        edit_steps=[
            f"Inspect {file_path} around the reported {rule_id} location.",
            "Apply minimal, reversible remediation within allowed_paths.",
            "Add or update unit tests verifying the fix.",
        ],
        expected_side_effects="Localized behavioral fix with no schema or dependency changes.",
        required_checks=required_checks,
        verification_commands=default_commands,
        rollback_considerations="Revert single feature branch or close PR without merging.",
        bounds=RemediationPlanBounds(
            max_changed_files=min(len(allowed_paths), policy.max_files_per_pr),
            max_diff_lines=min(120, policy.max_diff_lines),
            max_execution_seconds=300,
            max_recovery_retries=min(policy.max_retries, 2),
        ),
        stop_conditions=[
            "Requires editing files outside allowed_paths",
            "Requires database migration or dependency edits",
            "Baseline tests fail unrelated to target class",
        ],
    )

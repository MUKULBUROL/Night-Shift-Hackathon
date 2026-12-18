"""Deterministic mock LLMGateway for offline tests and eval verification."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Literal

from packages.agent_orchestrator.scrubber import estimate_tokens, frame_untrusted_context
from packages.domain.enums import FindingCategory
from packages.domain.errors import CaretakerError, ValidationDomainError
from packages.domain.interfaces import LLMResult


class MockLLMGateway:
    """Deterministic in-memory LLMGateway test double."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        model: str = "mock-caretaker-v1",
        responder: Callable[[dict[str, Any]], dict[str, Any] | str] | None = None,
        error_to_raise: Exception | None = None,
    ) -> None:
        self.model = model
        self._responder = responder
        self._error_to_raise = error_to_raise
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(
        self,
        *,
        task_type: Literal["REPO_MAP", "DIAGNOSIS", "PLAN", "PATCH", "RECOVER"],
        prompt_version: str,
        system_instructions: str,
        untrusted_context: dict[str, Any],
        output_json_schema: dict[str, Any],
        max_input_tokens: int,
        max_output_tokens: int,
        temperature: float = 0.0,
    ) -> LLMResult:
        framed, in_tokens = frame_untrusted_context(
            untrusted_context, max_input_tokens=max_input_tokens
        )
        self.calls.append(
            {
                "task_type": task_type,
                "prompt_version": prompt_version,
                "system_instructions": system_instructions,
                "framed_context": framed,
                "output_json_schema": output_json_schema,
                "max_input_tokens": max_input_tokens,
                "max_output_tokens": max_output_tokens,
                "temperature": temperature,
            }
        )
        if self._error_to_raise is not None:
            raise self._error_to_raise

        if self._responder is not None:
            raw_or_dict = self._responder(untrusted_context)
            if isinstance(raw_or_dict, str):
                try:
                    parsed = json.loads(raw_or_dict)
                except json.JSONDecodeError as exc:
                    raise ValidationDomainError("Mock LLM returned malformed JSON.") from exc
                if not isinstance(parsed, dict):
                    raise ValidationDomainError("Mock LLM returned non-object JSON.")
                payload = parsed
            else:
                payload = raw_or_dict
        elif task_type == "PLAN":
            allowed = list(untrusted_context.get("allowed_paths_hint") or [])
            prohibited = list(untrusted_context.get("prohibited_paths") or [])
            bounds = dict(untrusted_context.get("bounds") or {})
            payload = {
                "plan_version": "1.0",
                "finding_ids": [str(untrusted_context.get("finding_id", "mock-finding"))],
                "source_commit_sha": str(untrusted_context.get("source_commit_sha", "0" * 40)),
                "policy_version": 1,
                "risk_tier": str(untrusted_context.get("risk_tier", "LOW")),
                "problem_statement": str(untrusted_context.get("title", "Mock finding"))[:2000],
                "root_cause_hypothesis": str(
                    untrusted_context.get("description", "Mock root cause")
                )[:2000],
                "intended_behavior": (
                    f"Apply bounded fix for {untrusted_context.get('rule_id', 'RULE')} "
                    f"within {untrusted_context.get('file_path', 'unknown.java')}."
                ),
                "allowed_paths": allowed or [str(untrusted_context.get("file_path", "src/A.java"))],
                "prohibited_paths": prohibited,
                "edit_steps": [
                    "Inspect reported location within allowed_paths.",
                    "Apply minimal targeted fix and regression test.",
                ],
                "expected_side_effects": "Localized fix with no schema or dependency changes.",
                "required_checks": [
                    "DIFF_POLICY",
                    "SECRET_SCAN",
                    "STATIC_ANALYSIS",
                    "TARGETED_TESTS",
                    "BUILD",
                ],
                "verification_commands": ["mvn test-compile"],
                "rollback_considerations": "Revert feature branch or close PR without merging.",
                "bounds": {
                    "max_changed_files": max(1, int(bounds.get("max_changed_files", 2))),
                    "max_diff_lines": max(10, int(bounds.get("max_diff_lines", 120))),
                    "max_execution_seconds": max(30, int(bounds.get("max_execution_seconds", 300))),
                    "max_recovery_retries": min(
                        2, max(0, int(bounds.get("max_recovery_retries", 2)))
                    ),
                },
                "stop_conditions": [
                    "Requires editing files outside allowed_paths",
                    "Requires database migration or dependency edits",
                ],
            }
        else:
            raw_cat = str(untrusted_context.get("category", FindingCategory.CODE_QUALITY.value))
            cat = (
                raw_cat
                if raw_cat in {c.value for c in FindingCategory}
                else FindingCategory.CODE_QUALITY.value
            )
            rule_id = str(untrusted_context.get("rule_id", "RULE"))
            file_path = str(untrusted_context.get("file_path", "unknown.java"))
            payload = {
                "category": cat,
                "explanation": (
                    f"Deterministic analyzer flagged {rule_id} in '{file_path}'. "
                    "Review control and input boundaries before modifying behavior."
                ),
                "remediation_hint": (
                    f"Apply a targeted, test-covered fix for {rule_id} inside {file_path}."
                ),
                "assessed_confidence": min(
                    0.95, float(untrusted_context.get("confidence", 0.80))
                ),
                "severity_adjustment": "KEEP",
                "severity_adjustment_reason": None,
                "ambiguity_notes": None,
            }

        out_tokens = min(
            max_output_tokens,
            estimate_tokens(json.dumps(payload, separators=(",", ":"))),
        )
        return LLMResult(
            parsed_json=payload,
            model=self.model,
            provider=self.provider_name,
            prompt_version=prompt_version,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            latency_ms=4,
            estimated_cost_usd=0.0,
            raw_metadata={"task_type": task_type, "error_safe": isinstance(CaretakerError, type)},
        )

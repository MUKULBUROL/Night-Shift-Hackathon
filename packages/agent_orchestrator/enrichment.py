"""Budget-bounded LLM enrichment orchestration that never drops deterministic findings."""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from packages.agent_orchestrator.validation import parse_and_validate_enrichment
from packages.domain.config import Settings
from packages.domain.enums import Severity
from packages.domain.errors import CaretakerError
from packages.domain.interfaces import LLMGateway
from packages.domain.schemas import NormalizedFinding

logger = logging.getLogger(__name__)

_ASSETS_DIR = Path(__file__).resolve().parents[2] / "agent-assets"
_DEFAULT_PROMPT_VERSION = "diagnosis_enrichment_v1"

_SEVERITY_ORDER: dict[Severity, int] = {
    Severity.CRITICAL: 4,
    Severity.HIGH: 3,
    Severity.MEDIUM: 2,
    Severity.LOW: 1,
    Severity.INFO: 0,
}


@lru_cache(maxsize=4)
def load_enrichment_prompt_and_schema() -> tuple[str, dict[str, Any]]:
    prompt_path = _ASSETS_DIR / "prompts" / "diagnosis_enrichment_v1.md"
    schema_path = _ASSETS_DIR / "schemas" / "finding_enrichment_v1.schema.json"
    system_prompt = prompt_path.read_text(encoding="utf-8").strip()
    json_schema = json.loads(schema_path.read_text(encoding="utf-8"))
    return system_prompt, json_schema


class EnrichmentSummary(BaseModel):
    """Execution telemetry and budget accounting for LLM finding enrichment."""

    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "COMPLETED",
        "PARTIAL",
        "SKIPPED_BUDGET",
        "SKIPPED_NO_CONSENT",
        "SKIPPED_UNAVAILABLE",
        "SKIPPED_EMPTY",
    ]
    provider: str
    model: str
    prompt_version: str = _DEFAULT_PROMPT_VERSION
    requests_attempted: int = 0
    requests_succeeded: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    error_messages: list[str] = Field(default_factory=list)


async def enrich_findings_with_budget(
    findings: list[NormalizedFinding],
    *,
    llm_gateway: LLMGateway | None,
    settings: Settings,
    llm_consent_granted: bool,
) -> tuple[list[NormalizedFinding], EnrichmentSummary]:
    """Optionally enrich deterministic findings under strict budget & untrusted-data rules.

    Never discards or mutates deterministic analyzer evidence; LLM unavailability or
    budget exhaustion cleanly preserves deterministic findings with accurate status.
    """
    if not findings:
        return [], EnrichmentSummary(
            status="SKIPPED_EMPTY",
            provider=settings.llm_provider,
            model=settings.gemini_model,
        )

    if not llm_consent_granted:
        return list(findings), EnrichmentSummary(
            status="SKIPPED_NO_CONSENT",
            provider=settings.llm_provider,
            model=settings.gemini_model,
        )

    if llm_gateway is None or (
        settings.llm_provider == "gemini"
        and getattr(llm_gateway, "provider_name", "") == "gemini"
        and not settings.gemini_api_key.get_secret_value()
    ):
        return list(findings), EnrichmentSummary(
            status="SKIPPED_UNAVAILABLE",
            provider=settings.llm_provider,
            model=settings.gemini_model,
        )

    max_requests = settings.llm_max_requests_per_scan
    max_tokens_per_scan = settings.llm_max_tokens_per_scan
    if max_requests <= 0 or max_tokens_per_scan <= 0:
        return list(findings), EnrichmentSummary(
            status="SKIPPED_BUDGET",
            provider=getattr(llm_gateway, "provider_name", settings.llm_provider),
            model=getattr(llm_gateway, "model", settings.gemini_model),
        )

    system_prompt, output_schema = load_enrichment_prompt_and_schema()

    # Order indices highest severity first, lower confidence first for highest enrichment ROI
    indexed_order = sorted(
        range(len(findings)),
        key=lambda i: (-_SEVERITY_ORDER[findings[i].severity], findings[i].confidence, i),
    )

    updated = list(findings)
    requests_attempted = 0
    requests_succeeded = 0
    total_in = 0
    total_out = 0
    total_cost = 0.0
    budget_exhausted = False
    errors: list[str] = []

    for idx in indexed_order:
        if requests_attempted >= max_requests or (total_in + total_out) >= max_tokens_per_scan:
            budget_exhausted = True
            break

        finding = updated[idx]
        requests_attempted += 1
        context = {
            "rule_id": finding.rule_id,
            "canonical_rule_id": finding.canonical_rule_id,
            "category": finding.category.value,
            "severity": finding.severity.value,
            "confidence": finding.confidence,
            "title": finding.title,
            "description": finding.description,
            "file_path": finding.file_path,
            "start_line": finding.start_line,
            "end_line": finding.end_line,
            "detection_source": finding.detection_source,
            "analyzer_evidence": finding.evidence.get("analyzer_evidence", finding.evidence),
        }

        try:
            result = await llm_gateway.generate_structured(
                task_type="DIAGNOSIS",
                prompt_version=_DEFAULT_PROMPT_VERSION,
                system_instructions=system_prompt,
                untrusted_context=context,
                output_json_schema=output_schema,
                max_input_tokens=settings.llm_max_input_tokens,
                max_output_tokens=settings.llm_max_output_tokens,
                temperature=0.0,
            )
            validated = parse_and_validate_enrichment(result.parsed_json)
        except CaretakerError as exc:
            errors.append(f"{finding.rule_id}: {exc.code.value}")
            continue

        requests_succeeded += 1
        total_in += result.input_tokens
        total_out += result.output_tokens
        total_cost += result.estimated_cost_usd

        # Attach LLM enrichment cleanly without modifying deterministic analyzer_evidence/rule/loc
        new_evidence = dict(finding.evidence)
        new_evidence["llm_enrichment"] = {
            "source": "llm",
            "provider": result.provider,
            "model": result.model,
            "prompt_version": result.prompt_version,
            "suggested_category": validated.category.value,
            "explanation": validated.explanation,
            "remediation_hint": validated.remediation_hint,
            "assessed_confidence": validated.assessed_confidence,
            "severity_adjustment": validated.severity_adjustment,
            "severity_adjustment_reason": validated.severity_adjustment_reason,
            "ambiguity_notes": validated.ambiguity_notes,
        }
        updated[idx] = finding.model_copy(
            update={
                "evidence": new_evidence,
                "recommended_remediation": validated.remediation_hint,
            }
        )

    if requests_succeeded == 0 and errors:
        status: Literal[
            "COMPLETED",
            "PARTIAL",
            "SKIPPED_BUDGET",
            "SKIPPED_NO_CONSENT",
            "SKIPPED_UNAVAILABLE",
            "SKIPPED_EMPTY",
        ] = "SKIPPED_UNAVAILABLE"
    elif budget_exhausted and requests_succeeded < len(findings):
        status = "SKIPPED_BUDGET"
    elif errors or requests_succeeded < requests_attempted:
        status = "PARTIAL"
    else:
        status = "COMPLETED"

    return updated, EnrichmentSummary(
        status=status,
        provider=getattr(llm_gateway, "provider_name", settings.llm_provider),
        model=getattr(llm_gateway, "model", settings.gemini_model),
        prompt_version=_DEFAULT_PROMPT_VERSION,
        requests_attempted=requests_attempted,
        requests_succeeded=requests_succeeded,
        input_tokens=total_in,
        output_tokens=total_out,
        estimated_cost_usd=round(total_cost, 6),
        error_messages=errors[:10],
    )

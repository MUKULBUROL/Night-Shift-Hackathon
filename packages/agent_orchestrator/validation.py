"""Strict structured JSON schema validation for LLM enrichment outputs."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from packages.domain.enums import FindingCategory
from packages.domain.errors import ValidationDomainError

MAX_LLM_RESPONSE_BYTES = 32_768
_SUSPICIOUS_PATH_RE = re.compile(r"(?:\.\./|/etc/|/proc/|/var/|\.env\b|id_rsa)", re.IGNORECASE)


class FindingEnrichmentOutput(BaseModel):
    """Strict validated schema returned by an LLMGateway for DIAGNOSIS enrichment."""

    model_config = ConfigDict(extra="forbid")

    category: FindingCategory
    explanation: str = Field(min_length=10, max_length=1200)
    remediation_hint: str = Field(min_length=10, max_length=1000)
    assessed_confidence: float = Field(ge=0.0, le=1.0)
    severity_adjustment: Literal["KEEP", "RAISE", "LOWER"] = "KEEP"
    severity_adjustment_reason: str | None = Field(default=None, max_length=400)
    ambiguity_notes: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_reason_and_safety(self) -> FindingEnrichmentOutput:
        if self.severity_adjustment != "KEEP" and (
            not self.severity_adjustment_reason or len(self.severity_adjustment_reason.strip()) < 5
        ):
            raise ValueError(
                "severity_adjustment_reason is required when adjusting deterministic severity."
            )
        combined = f"{self.explanation} {self.remediation_hint}"
        if _SUSPICIOUS_PATH_RE.search(combined):
            raise ValueError("LLM output referenced prohibited path outside repository scope.")
        return self


def parse_and_validate_enrichment(raw_output: str | dict[str, Any]) -> FindingEnrichmentOutput:
    """Validate untrusted LLM JSON response strictly without allowing arbitrary extras."""
    if isinstance(raw_output, str):
        encoded = raw_output.encode("utf-8", errors="replace")
        if len(encoded) > MAX_LLM_RESPONSE_BYTES:
            raise ValidationDomainError(
                "LLM response exceeds maximum allowed response size.",
                details={"bytes": len(encoded), "max_bytes": MAX_LLM_RESPONSE_BYTES},
            )
        cleaned = raw_output.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`").removeprefix("json").strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ValidationDomainError(
                "LLM output is not valid JSON.",
                details={"reason": str(exc)},
            ) from exc
    elif isinstance(raw_output, dict):
        parsed = raw_output
    else:
        raise ValidationDomainError("LLM output must be JSON string or object.")

    if not isinstance(parsed, dict):
        raise ValidationDomainError("LLM output JSON root must be an object.")

    try:
        return FindingEnrichmentOutput.model_validate(parsed)
    except (ValidationError, ValueError) as exc:
        raise ValidationDomainError(
            "LLM structured output failed schema validation.",
            details={"reason": str(exc)[:300]},
        ) from exc

"""Deterministic, explainable finding priority scoring and eligibility classification.

Priority Formula (LLD §4):
    PriorityScore = 100 * (w_I * I + w_C * C + w_S * S + w_R * R + w_E * E) / sum(weights)

Default weights: I=0.30, C=0.25, S=0.15, R=0.15, E=0.15.
All factors reside strictly in [0.0, 1.0], producing deterministic scores in [0.00, 100.00].
Severity and priority score remain separate concepts; LLM enrichment never alters weights.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.domain.enums import (
    AutonomyMode,
    FindingCategory,
    FindingEligibility,
    RiskTier,
    Severity,
)
from packages.domain.schemas import AutonomyPolicyInput, NormalizedFinding

_IMPACT_BASE: dict[Severity, float] = {
    Severity.INFO: 0.10,
    Severity.LOW: 0.30,
    Severity.MEDIUM: 0.60,
    Severity.HIGH: 0.85,
    Severity.CRITICAL: 1.00,
}

_SECURITY_RULE_MARKERS = ("SQL", "XXE", "CRYPTO", "SECURITY", "AUTH", "TOKEN", "NULL_DEREF")
_CRITICAL_PROD_PATH_HINTS = ("security", "token", "billing", "payment", "subscription", "auth")
_PROTECTED_PATH_HINTS = (
    "db/migration/",
    "securityconfig",
    "pom.xml",
    "build.gradle",
    ".github/",
)


class PriorityBand(StrEnum):
    P0 = "P0_CRITICAL"
    P1 = "P1_HIGH"
    P2 = "P2_MEDIUM"
    P3 = "P3_LOW"


class PriorityWeights(BaseModel):
    """Configurable normalized weights for deterministic priority scoring."""

    model_config = ConfigDict(extra="forbid")

    impact: float = Field(default=0.30, ge=0.0, le=1.0)
    confidence: float = Field(default=0.25, ge=0.0, le=1.0)
    scope: float = Field(default=0.15, ge=0.0, le=1.0)
    remediation_tractability: float = Field(default=0.15, ge=0.0, le=1.0)
    evidence_quality: float = Field(default=0.15, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_non_zero_total(self) -> PriorityWeights:
        total = (
            self.impact
            + self.confidence
            + self.scope
            + self.remediation_tractability
            + self.evidence_quality
        )
        if total <= 0.0:
            raise ValueError("Sum of priority weights must be greater than 0.")
        return self


class PriorityScoreResult(BaseModel):
    """Deterministic priority score, band, eligibility, and transparent breakdown."""

    model_config = ConfigDict(extra="forbid")

    priority_score: float = Field(ge=0.0, le=100.0)
    priority_band: PriorityBand
    eligibility: FindingEligibility
    score_breakdown: dict[str, Any]


def map_score_to_band(score: float) -> PriorityBand:
    """Map numeric score in [0, 100] to canonical P0-P3 priority band."""
    if score >= 85.0:
        return PriorityBand.P0
    if score >= 70.0:
        return PriorityBand.P1
    if score >= 45.0:
        return PriorityBand.P2
    return PriorityBand.P3


def _compute_impact(finding: NormalizedFinding) -> float:
    base = _IMPACT_BASE[finding.severity]
    upper_rule = finding.rule_id.upper()
    if finding.category == FindingCategory.RELIABILITY and any(
        m in upper_rule for m in _SECURITY_RULE_MARKERS
    ):
        return min(1.0, round(base + 0.05, 4))
    return base


def _compute_confidence(finding: NormalizedFinding) -> float:
    base = max(0.0, min(1.0, float(finding.confidence)))
    if finding.also_detected_by:
        base = min(1.0, base + 0.05)
    return round(base, 4)


def _compute_scope(file_path: str) -> tuple[float, str]:
    lower = file_path.lower()
    if "src/test/" in lower or "/test/" in lower or lower.endswith("test.java"):
        return 0.30, "test_code"
    if "src/main/" in lower:
        if any(hint in lower for hint in _CRITICAL_PROD_PATH_HINTS):
            return 1.00, "critical_production_path"
        return 0.80, "production_code"
    return 0.55, "config_or_build_artifact"


def _compute_remediation_tractability(
    finding: NormalizedFinding,
    policy: AutonomyPolicyInput | None,
) -> float:
    base_by_tier = {
        RiskTier.LOW: 0.90,
        RiskTier.MEDIUM: 0.65,
        RiskTier.HIGH: 0.35,
    }
    score = base_by_tier[finding.risk_tier]
    if policy is not None and finding.category not in policy.allowed_categories:
        score = round(score * 0.40, 4)
    return score


def _compute_evidence_quality(finding: NormalizedFinding) -> tuple[float, str]:
    analyzer_ev = finding.evidence.get("analyzer_evidence", finding.evidence)
    has_rich_ev = isinstance(analyzer_ev, dict) and len(analyzer_ev) >= 2
    if finding.start_line is not None and has_rich_ev:
        return 1.00, "anchored_line_with_structured_evidence"
    if finding.start_line is not None or has_rich_ev:
        return 0.65, "partial_location_or_evidence"
    return 0.30, "unanchored_sparse_evidence"


def determine_eligibility(
    finding: NormalizedFinding,
    policy: AutonomyPolicyInput | None,
) -> FindingEligibility:
    """Determine remediation eligibility without overriding human security guardrails."""
    lower_path = finding.file_path.lower()
    if any(marker in lower_path for marker in _PROTECTED_PATH_HINTS):
        return FindingEligibility.NEEDS_REVIEW
    if policy is None:
        return (
            FindingEligibility.NEEDS_REVIEW
            if finding.risk_tier == RiskTier.HIGH
            else FindingEligibility.ELIGIBLE
        )
    if finding.category not in policy.allowed_categories:
        return FindingEligibility.EXCLUDED
    if policy.mode == AutonomyMode.ANALYZE_ONLY:
        return FindingEligibility.NEEDS_REVIEW
    if finding.risk_tier == RiskTier.HIGH:
        return FindingEligibility.NEEDS_REVIEW
    if policy.mode == AutonomyMode.MANUAL_APPROVAL and finding.risk_tier == RiskTier.MEDIUM:
        return FindingEligibility.NEEDS_REVIEW
    return FindingEligibility.ELIGIBLE


def score_finding_priority(
    finding: NormalizedFinding,
    *,
    weights: PriorityWeights | None = None,
    autonomy_policy: AutonomyPolicyInput | None = None,
) -> PriorityScoreResult:
    """Compute a deterministic, reproducible, explainable priority score for one finding."""
    cfg = weights or PriorityWeights()
    total_w = (
        cfg.impact
        + cfg.confidence
        + cfg.scope
        + cfg.remediation_tractability
        + cfg.evidence_quality
    )

    f_impact = _compute_impact(finding)
    f_conf = _compute_confidence(finding)
    f_scope, scope_label = _compute_scope(finding.file_path)
    f_remed = _compute_remediation_tractability(finding, autonomy_policy)
    f_evidence, ev_label = _compute_evidence_quality(finding)

    weighted_sum = (
        cfg.impact * f_impact
        + cfg.confidence * f_conf
        + cfg.scope * f_scope
        + cfg.remediation_tractability * f_remed
        + cfg.evidence_quality * f_evidence
    )
    score = round(min(100.0, max(0.0, 100.0 * (weighted_sum / total_w))), 2)
    band = map_score_to_band(score)
    eligibility = determine_eligibility(finding, autonomy_policy)

    explanation = (
        f"Score {score:.2f} ({band.value}): severity={finding.severity.value} "
        f"(I={f_impact:.2f}), confidence={finding.confidence:.2f} (C={f_conf:.2f}), "
        f"scope={scope_label} (S={f_scope:.2f}), risk_tier={finding.risk_tier.value} "
        f"(R={f_remed:.2f}), evidence={ev_label} (E={f_evidence:.2f})."
    )
    breakdown: dict[str, Any] = {
        "formula": "100 * (w_I*I + w_C*C + w_S*S + w_R*R + w_E*E) / sum_w",
        "weights": cfg.model_dump(),
        "factors": {
            "impact": f_impact,
            "confidence": f_conf,
            "scope": f_scope,
            "scope_label": scope_label,
            "remediation_tractability": f_remed,
            "evidence_quality": f_evidence,
            "evidence_label": ev_label,
        },
        "priority_score": score,
        "priority_band": band.value,
        "explanation": explanation,
    }
    return PriorityScoreResult(
        priority_score=score,
        priority_band=band,
        eligibility=eligibility,
        score_breakdown=breakdown,
    )

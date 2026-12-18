"""Shared contracts for isolated deterministic Java analyzer execution."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from packages.domain.enums import ConfidenceBucket
from packages.domain.schemas import NormalizedFinding


class AnalyzerToolStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"
    SKIPPED = "SKIPPED"
    UNAVAILABLE = "UNAVAILABLE"


class PackageCoverageMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package_name: str
    line_covered: int = 0
    line_missed: int = 0
    line_ratio: float = 0.0
    branch_covered: int = 0
    branch_missed: int = 0
    branch_ratio: float = 0.0


class CoverageMetrics(BaseModel):
    """Structured code coverage summary parsed from JaCoCo XML."""

    model_config = ConfigDict(extra="forbid")

    instruction_covered: int = 0
    instruction_missed: int = 0
    instruction_ratio: float = 0.0
    branch_covered: int = 0
    branch_missed: int = 0
    branch_ratio: float = 0.0
    line_covered: int = 0
    line_missed: int = 0
    line_ratio: float = 0.0
    method_covered: int = 0
    method_missed: int = 0
    packages: list[PackageCoverageMetric] = Field(default_factory=list)
    uncovered_classes: list[str] = Field(default_factory=list)


class AnalyzerExecutionOutcome(BaseModel):
    """Per-analyzer execution telemetry isolated from sibling analyzer failures."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    status: AnalyzerToolStatus
    exit_code: int | None = None
    duration_ms: int = 0
    findings_count: int = 0
    raw_report_bytes: int = 0
    error_message: str | None = None


class AnalysisBatchResult(BaseModel):
    """Complete deterministic detection outcome from all executed analyzers."""

    model_config = ConfigDict(extra="forbid")

    findings: list[NormalizedFinding] = Field(default_factory=list)
    outcomes: list[AnalyzerExecutionOutcome] = Field(default_factory=list)
    coverage: CoverageMetrics | None = None
    raw_finding_count: int = 0
    deduplicated_count: int = 0


def confidence_bucket_for(score: float) -> ConfidenceBucket:
    """Convert numerical confidence [0, 1] into canonical ConfidenceBucket."""
    if score >= 0.80:
        return ConfidenceBucket.HIGH
    if score >= 0.55:
        return ConfidenceBucket.MEDIUM
    return ConfidenceBucket.LOW

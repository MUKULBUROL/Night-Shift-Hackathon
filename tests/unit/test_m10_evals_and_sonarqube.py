"""Unit tests for M6-05 SonarQube issue ingestion and M10-02 evals calibration."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from packages.analysis_engine.analyzers.sonarqube import (
    SonarQubeClient,
    normalize_sonar_issues,
)
from packages.domain.enums import (
    AutonomyMode,
    FindingCategory,
    FindingEligibility,
    RiskTier,
    Severity,
    VerificationCheckStatus,
)
from packages.domain.schemas import AutonomyPolicyInput
from packages.remediation.policy import PolicyEvaluator
from tests.conftest import make_test_settings


def test_sonarqube_issue_normalization_and_fingerprinting() -> None:
    """M6-05: Normalize SonarQube Cloud REST/MCP issues deterministically."""
    raw = [
        {
            "key": "AYx123",
            "rule": "java:S2259",
            "severity": "CRITICAL",
            "type": "BUG",
            "status": "OPEN",
            "component": "acme_billing:src/main/java/com/acme/SubscriptionService.java",
            "line": 48,
            "message": "NullPointerException might be thrown as 'paymentMethodId' is nullable.",
        },
        {
            "key": "AYx124",
            "rule": "java:S1192",
            "severity": "MINOR",
            "type": "CODE_SMELL",
            "status": "OPEN",
            "component": "acme_billing:src/main/java/com/acme/BillingService.java",
            "textRange": {"startLine": 90, "endLine": 92},
            "message": "Define a constant instead of duplicating this literal.",
        },
        {
            "key": "AYx125",
            "rule": "java:S2077",
            "severity": "BLOCKER",
            "type": "VULNERABILITY",
            "status": "CLOSED",
            "component": "acme_billing:src/main/java/com/acme/Old.java",
            "line": 10,
            "message": "Closed issue must be skipped.",
        },
    ]
    findings = normalize_sonar_issues(raw, project_key="acme_billing")
    assert len(findings) == 2

    bug = findings[0]
    assert bug.rule_id == "SONAR:java:S2259"
    assert bug.category == FindingCategory.RELIABILITY
    assert bug.severity == Severity.HIGH
    assert bug.file_path == "src/main/java/com/acme/SubscriptionService.java"
    assert bug.start_line == 48
    assert bug.fingerprint and len(bug.fingerprint) == 64

    smell = findings[1]
    assert smell.category == FindingCategory.CODE_QUALITY
    assert smell.risk_tier == RiskTier.LOW
    assert smell.start_line == 90
    assert smell.end_line == 92


@pytest.mark.asyncio
async def test_sonarqube_client_unconfigured_returns_unavailable() -> None:
    """ADR-012: Unconfigured repositories report UNAVAILABLE honestly, never PASSED."""
    settings = make_test_settings()
    client = SonarQubeClient(settings)
    findings, search_status = await client.search_project_issues(None)
    assert findings == []
    assert search_status == "UNAVAILABLE"

    gate = await client.evaluate_quality_gate(None)
    assert gate.status == VerificationCheckStatus.UNAVAILABLE

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/qualitygates/project_status":
            return httpx.Response(200, json={"projectStatus": {"status": "OK", "conditions": []}})
        return httpx.Response(404)

    ok_client = SonarQubeClient(settings, transport=httpx.MockTransport(_ok_handler))
    ok_gate = await ok_client.evaluate_quality_gate("codebase-caretaker", branch="main")
    assert ok_gate.status == VerificationCheckStatus.PASSED


def test_m10_evals_calibration_positive_and_abstention_cases() -> None:
    """M10-02: Calibrated OD-08/OD-09 policy accepts positive evals and abstains safely."""
    eval_path = Path("evals/expected-patches/saas-subscription-billing-backend.json")
    data = json.loads(eval_path.read_text(encoding="utf-8"))
    limits = data["calibrated_limits_od08"]
    policy = AutonomyPolicyInput(
        mode=AutonomyMode.AUTO_LOW_RISK,
        max_files_per_pr=limits["max_files_per_pr"],
        max_diff_lines=limits["max_diff_lines"],
        max_retries=limits["max_recovery_retries"],
    )

    for case in data["positive_cases"]:
        dec = PolicyEvaluator.evaluate_finding(
            file_path=case["file_path"],
            rule_id=case["id"],
            category=case["category"],
            risk_tier=RiskTier.LOW.value,
            confidence=0.90,
            status="OPEN",
            policy=policy,
            exclusion_globs=[],
        )
        assert dec.eligibility.value == case["expected_eligibility"]

    for case in data["abstention_cases"]:
        dec = PolicyEvaluator.evaluate_finding(
            file_path=case["file_path"],
            rule_id=case["id"],
            category=case.get("category", FindingCategory.RELIABILITY.value),
            risk_tier=case["risk_tier"],
            confidence=case.get("confidence", 0.90),
            status="OPEN",
            policy=policy,
            exclusion_globs=[],
        )
        assert dec.eligibility.value == case["expected_eligibility"]
        if case["expected_eligibility"] == FindingEligibility.NEEDS_REVIEW.value:
            assert dec.requires_hitl_approval

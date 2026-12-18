"""Unit tests for Phases 2, 3, and 4: Java analyzers, parsers, path safety, normalization."""

from __future__ import annotations

import pytest

from packages.analysis_engine.analyzers import (
    AnalyzerToolStatus,
    JavaStructuralChecks,
    parse_checkstyle_xml,
    parse_jacoco_xml,
    parse_pmd_xml,
    parse_spotbugs_xml,
)
from packages.analysis_engine.java_recon import JavaAnalyzerAdapter
from packages.analysis_engine.normalization import (
    compute_finding_fingerprint,
    deduplicate_findings,
    normalize_finding,
)
from packages.analysis_engine.paths import is_excluded_path, normalize_analyzer_file_path
from packages.domain.enums import ConfidenceBucket, FindingCategory, RiskTier, Severity
from packages.domain.errors import PolicyBlockedError, ValidationDomainError
from packages.domain.interfaces import SandboxExecResult, SandboxLimits
from packages.domain.schemas import NormalizedFinding, RepoProfile
from packages.sandbox_adapter.mock_adapter import MockSandboxAdapter


def test_normalize_analyzer_file_path_guards() -> None:
    known = {
        "src/main/java/com/acme/saas/service/SubscriptionService.java",
        "src/test/java/com/acme/saas/service/SubscriptionServiceTest.java",
    }
    assert (
        normalize_analyzer_file_path(
            "/workspace/src/main/java/com/acme/saas/service/SubscriptionService.java",
            known_files=known,
        )
        == "src/main/java/com/acme/saas/service/SubscriptionService.java"
    )
    assert (
        normalize_analyzer_file_path(
            "com/acme/saas/service/SubscriptionService.java",
            known_files=known,
        )
        == "src/main/java/com/acme/saas/service/SubscriptionService.java"
    )
    for unsafe in (
        "../../etc/passwd",
        "/etc/shadow",
        "src/main/resources/.env",
        "target/classes/App.class",
        "outside/UnknownFile.java",
    ):
        assert normalize_analyzer_file_path(unsafe, known_files=known) is None

    assert is_excluded_path("src/main/resources/db/migration/V1__init.sql", ["**/db/migration/**"])
    assert not is_excluded_path("src/main/java/App.java", ["**/db/migration/**"])


def test_spotbugs_parser_handles_valid_empty_xxe_and_malformed() -> None:
    known = {"src/main/java/com/acme/saas/service/SubscriptionService.java"}
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <BugCollection>
      <BugInstance type="NP_NULL_ON_SOME_PATH" priority="1" rank="8" category="CORRECTNESS">
        <ShortMessage>Null pointer dereference</ShortMessage>
        <LongMessage>Possible null pointer dereference of paymentMethodId</LongMessage>
        <SourceLine sourcepath="com/acme/saas/service/SubscriptionService.java"
                    start="63" end="65" primary="true"/>
      </BugInstance>
      <BugInstance type="SQL_NONCONSTANT_STRING" priority="1" category="SECURITY">
        <ShortMessage>Injection</ShortMessage>
        <SourceLine sourcepath="../../etc/passwd" start="1" end="1" primary="true"/>
      </BugInstance>
    </BugCollection>"""
    findings = parse_spotbugs_xml(xml, known_files=known)
    assert len(findings) == 1
    assert findings[0].rule_id == "SPOTBUGS:NP_NULL_ON_SOME_PATH"
    assert findings[0].category == FindingCategory.RELIABILITY
    assert findings[0].severity == Severity.HIGH
    assert findings[0].start_line == 63
    assert parse_spotbugs_xml("", known_files=known) == []
    assert parse_spotbugs_xml("<BugCollection/>", known_files=known) == []

    with pytest.raises(PolicyBlockedError):
        parse_spotbugs_xml("<!DOCTYPE foo [<!ENTITY xxe '1'>]><BugCollection/>", known_files=known)
    with pytest.raises(ValidationDomainError):
        parse_spotbugs_xml("<BugCollection><unclosed>", known_files=known)


def test_pmd_and_checkstyle_parsers() -> None:
    known = {"src/main/java/com/acme/Billing.java"}
    pmd_xml = """<pmd version="7.0">
      <file name="/workspace/src/main/java/com/acme/Billing.java">
        <violation beginline="40" endline="45" rule="EmptyCatchBlock"
                   ruleset="Error Prone" priority="2">
          Avoid empty catch blocks
        </violation>
      </file>
    </pmd>"""
    pmd_findings = parse_pmd_xml(pmd_xml, known_files=known)
    assert len(pmd_findings) == 1
    assert pmd_findings[0].rule_id == "PMD:EmptyCatchBlock"
    assert pmd_findings[0].category == FindingCategory.RELIABILITY
    assert pmd_findings[0].severity == Severity.HIGH

    cs_xml = """<checkstyle version="9.3">
      <file name="/workspace/src/main/java/com/acme/Billing.java">
        <error line="10" severity="warning" message="Javadoc missing"
               source="com.puppycrawl.tools.checkstyle.checks.javadoc.MissingJavadocMethodCheck"/>
        <error line="40" severity="error" message="Must not have empty catch block"
               source="com.puppycrawl.tools.checkstyle.checks.blocks.EmptyCatchBlockCheck"/>
      </file>
    </checkstyle>"""
    cs_findings = parse_checkstyle_xml(cs_xml, known_files=known)
    assert len(cs_findings) == 1
    assert cs_findings[0].rule_id == "CHECKSTYLE:EmptyCatchBlockCheck"
    assert cs_findings[0].severity == Severity.MEDIUM


def test_jacoco_parser_respects_threshold_without_high_severity() -> None:
    known = {"src/main/java/com/acme/TokenService.java"}
    xml = """<report name="demo">
      <package name="com/acme">
        <class name="com/acme/TokenService" sourcefilename="TokenService.java">
          <counter type="LINE" missed="20" covered="0"/>
        </class>
        <counter type="LINE" missed="20" covered="5"/>
        <counter type="BRANCH" missed="8" covered="2"/>
      </package>
      <counter type="INSTRUCTION" missed="80" covered="20"/>
      <counter type="BRANCH" missed="8" covered="2"/>
      <counter type="LINE" missed="20" covered="5"/>
      <counter type="METHOD" missed="4" covered="1"/>
    </report>"""
    metrics, findings = parse_jacoco_xml(
        xml,
        known_files=known,
        min_line_coverage=0.40,
        min_branch_coverage=0.30,
    )
    assert metrics.line_covered == 5
    assert metrics.line_missed == 20
    assert metrics.line_ratio == 0.2
    assert all(f.severity in {Severity.LOW, Severity.MEDIUM} for f in findings)
    assert any(f.rule_id == "JACOCO:LOW_COVERAGE_THRESHOLD" for f in findings)
    assert any(f.rule_id == "JACOCO:UNCOVERED_COMPONENT" for f in findings)


def test_java_structural_checks_cover_reliability_and_quality_patterns() -> None:
    sample = """package com.acme.service;
public class BillingService {
    public long prorate(int daysRemaining, long priceDiff) {
        return (daysRemaining / 30) * priceDiff;
    }
    public void cancel(Subscription sub) {
        if (sub.getPaymentMethodId().startsWith("pm_")) {
            return;
        }
    }
    private long legacyHelper(long x) {
        return x * 2;
    }
}
"""
    known = {"src/main/java/com/acme/service/BillingService.java"}
    findings = JavaStructuralChecks().analyze_sources(
        {"src/main/java/com/acme/service/BillingService.java": sample},
        known_files=known,
    )
    rule_ids = {f.rule_id for f in findings}
    assert "JAVA_STRUCT:INT_DIVISION_TRUNCATION" in rule_ids
    assert "JAVA_STRUCT:UNGUARDED_NULL_DEREF" in rule_ids
    assert "JAVA_STRUCT:UNUSED_PRIVATE_METHOD" in rule_ids


def test_fingerprinting_and_cross_analyzer_deduplication() -> None:
    base_kwargs = dict(
        title="Empty catch block",
        description="Catch block swallows exception",
        file_path="src/main/java/com/acme/Service.java",
        severity=Severity.MEDIUM,
        confidence=0.80,
        confidence_bucket=ConfidenceBucket.HIGH,
        evidence={"snippet": "catch (Exception e) {}"},
        recommended_remediation="Log or rethrow the exception",
        risk_tier=RiskTier.LOW,
    )
    f_pmd = NormalizedFinding(
        rule_id="PMD:EmptyCatchBlock",
        category=FindingCategory.RELIABILITY,
        start_line=42,
        end_line=42,
        detection_source="pmd",
        **base_kwargs,
    )
    f_cs = NormalizedFinding(
        rule_id="CHECKSTYLE:EmptyCatchBlockCheck",
        category=FindingCategory.RELIABILITY,
        start_line=43,
        end_line=43,
        detection_source="checkstyle",
        **base_kwargs,
    )
    f_diff_line = NormalizedFinding(
        rule_id="PMD:EmptyCatchBlock",
        category=FindingCategory.RELIABILITY,
        start_line=99,
        end_line=99,
        detection_source="pmd",
        **base_kwargs,
    )
    f_distinct_rule = NormalizedFinding(
        rule_id="PMD:UnusedLocalVariable",
        category=FindingCategory.CODE_QUALITY,
        start_line=42,
        end_line=42,
        detection_source="pmd",
        **base_kwargs,
    )
    f_missing_loc = NormalizedFinding(
        rule_id="JACOCO:LOW_COVERAGE_THRESHOLD",
        category=FindingCategory.TESTING,
        start_line=None,
        end_line=None,
        detection_source="jacoco",
        **base_kwargs,
    )

    # Identical across scans
    assert compute_finding_fingerprint(f_pmd) == compute_finding_fingerprint(
        normalize_finding(f_pmd)
    )
    # Same rule at different locations -> distinct fingerprints
    assert compute_finding_fingerprint(f_pmd) != compute_finding_fingerprint(f_diff_line)
    # Different rules at same location -> distinct fingerprints
    assert compute_finding_fingerprint(f_pmd) != compute_finding_fingerprint(f_distinct_rule)
    # Missing location -> deterministic
    assert compute_finding_fingerprint(f_missing_loc) == compute_finding_fingerprint(
        normalize_finding(f_missing_loc)
    )

    deduped = deduplicate_findings([f_pmd, f_cs, f_diff_line, f_distinct_rule])
    assert len(deduped) == 3
    merged = next(
        f
        for f in deduped
        if f.start_line in {42, 43} and "EMPTY_CATCH_BLOCK" in (f.canonical_rule_id or "")
    )
    assert sorted({merged.detection_source, *merged.also_detected_by}) == ["checkstyle", "pmd"]


@pytest.mark.asyncio
async def test_java_analyzer_adapter_isolates_partial_tool_failure() -> None:
    sha = "a" * 40
    clone_url = "https://github.com/acme/demo.git"
    adapter = MockSandboxAdapter()
    adapter.seed_commit(
        clone_url,
        sha,
        {
            "pom.xml": "<project/>",
            "src/main/java/com/acme/Service.java": (
                "package com.acme;\n"
                "public class Service {\n"
                "  private void deadHelper() {}\n"
                "}\n"
            ),
            "target/pmd.xml": (
                "<pmd><file name='/workspace/src/main/java/com/acme/Service.java'>"
                "<violation beginline='2' endline='2' rule='UseUtilityClass' "
                "ruleset='Design' priority='3'>Make utility class final</violation>"
                "</file></pmd>"
            ),
            # Malformed SpotBugs XML must NOT discard PMD or structural findings
            "target/spotbugsXml.xml": "<BugCollection><broken",
        },
    )

    def _handler(label: str, _argv: list[str], _files: dict[str, str]) -> SandboxExecResult:
        if label == "checkstyle-analyze":
            return SandboxExecResult(
                command_label=label,
                exit_code=124,
                duration_ms=10,
                stdout="",
                stderr="",
                timed_out=True,
            )
        return SandboxExecResult(
            command_label=label, exit_code=0, duration_ms=5, stdout="", stderr=""
        )

    adapter.set_command_handler(_handler)
    sbx_id = await adapter.provision("run_partial", SandboxLimits())
    await adapter.checkout_pinned_commit(sbx_id, clone_url, sha)
    profile = RepoProfile(
        commit_sha=sha, default_branch="main", primary_language="Java", build_system="maven"
    )

    try:
        batch = await JavaAnalyzerAdapter().analyze_with_details(sbx_id, adapter, profile, [])
        status_by_tool = {o.tool: o.status for o in batch.outcomes}
        assert status_by_tool["java_structural"] == AnalyzerToolStatus.PASSED
        assert status_by_tool["pmd"] == AnalyzerToolStatus.PASSED
        assert status_by_tool["spotbugs"] == AnalyzerToolStatus.FAILED
        assert status_by_tool["checkstyle"] == AnalyzerToolStatus.TIMEOUT
        rule_ids = {f.rule_id for f in batch.findings}
        assert "JAVA_STRUCT:UNUSED_PRIVATE_METHOD" in rule_ids
        assert "PMD:UseUtilityClass" in rule_ids
    finally:
        await adapter.destroy(sbx_id)

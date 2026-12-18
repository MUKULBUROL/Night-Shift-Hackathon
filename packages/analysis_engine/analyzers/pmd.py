"""PMD offline Maven runner and safe XML parser."""

from __future__ import annotations

from packages.analysis_engine.analyzers.base import (
    AnalyzerExecutionOutcome,
    AnalyzerToolStatus,
    confidence_bucket_for,
)
from packages.analysis_engine.paths import normalize_analyzer_file_path
from packages.analysis_engine.xml_safety import parse_safe_xml
from packages.domain.enums import FindingCategory, RiskTier, Severity
from packages.domain.errors import CaretakerError
from packages.domain.interfaces import SandboxAdapter
from packages.domain.schemas import NormalizedFinding

_PMD_GOAL = "org.apache.maven.plugins:maven-pmd-plugin:3.25.0:pmd"
_DEFAULT_REPORT_PATH = "target/pmd.xml"

_RELIABILITY_RULESETS = frozenset({"Error Prone", "Multithreading", "Security", "Performance"})


def _parse_pos_int(raw: str | None) -> int | None:
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val >= 1 else None
    except ValueError:
        return None


def _map_pmd_severity(priority: int, ruleset: str) -> tuple[Severity, RiskTier, float]:
    is_rel = ruleset in _RELIABILITY_RULESETS
    if priority <= 1:
        return Severity.HIGH, (RiskTier.HIGH if is_rel else RiskTier.MEDIUM), 0.88
    if priority == 2:
        return Severity.HIGH, RiskTier.MEDIUM, 0.84
    if priority == 3:
        return Severity.MEDIUM, (RiskTier.MEDIUM if is_rel else RiskTier.LOW), 0.78
    if priority == 4:
        return Severity.LOW, RiskTier.LOW, 0.70
    return Severity.INFO, RiskTier.LOW, 0.65


def parse_pmd_xml(
    raw_xml: str,
    *,
    known_files: set[str] | None = None,
    max_findings: int = 500,
) -> list[NormalizedFinding]:
    """Parse PMD XML output safely into NormalizedFinding instances."""
    if not raw_xml.strip():
        return []
    root = parse_safe_xml(raw_xml)
    if root.tag != "pmd":
        return []

    findings: list[NormalizedFinding] = []
    seen_keys: set[tuple[str, str, int | None]] = set()

    for file_node in root.find_children("file"):
        if len(findings) >= max_findings:
            break
        raw_path = file_node.attrib.get("name", "")
        safe_path = normalize_analyzer_file_path(raw_path, known_files=known_files)
        if safe_path is None:
            continue

        for violation in file_node.find_children("violation"):
            if len(findings) >= max_findings:
                break
            rule = violation.attrib.get("rule", "").strip()
            if not rule:
                continue
            ruleset = violation.attrib.get("ruleset", "Best Practices").strip()
            begin_line = _parse_pos_int(violation.attrib.get("beginline"))
            end_line = _parse_pos_int(violation.attrib.get("endline"))
            if begin_line is not None and (end_line is None or end_line < begin_line):
                end_line = begin_line
            priority = _parse_pos_int(violation.attrib.get("priority")) or 3

            key = (rule, safe_path, begin_line)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            message = (violation.text or f"PMD rule violation: {rule}").strip()
            severity, risk_tier, conf = _map_pmd_severity(priority, ruleset)
            category = (
                FindingCategory.RELIABILITY
                if ruleset in _RELIABILITY_RULESETS
                else FindingCategory.CODE_QUALITY
            )

            findings.append(
                NormalizedFinding(
                    rule_id=f"PMD:{rule}",
                    category=category,
                    title=f"[{rule}] {message}"[:255],
                    description=message[:4000],
                    file_path=safe_path,
                    start_line=begin_line,
                    end_line=end_line,
                    severity=severity,
                    confidence=conf,
                    confidence_bucket=confidence_bucket_for(conf),
                    evidence={
                        "tool": "pmd",
                        "rule": rule,
                        "ruleset": ruleset,
                        "priority": priority,
                        "message": message[:300],
                    },
                    recommended_remediation=(
                        f"Refactor code violating PMD {rule} ({ruleset}) in {safe_path}"
                        + (f" at line {begin_line}." if begin_line else ".")
                    ),
                    risk_tier=risk_tier,
                    detection_source="pmd",
                )
            )
    return findings


class PMDAnalyzer:
    """Executes PMD offline via SandboxAdapter and parses XML findings."""

    name = "pmd"

    async def run_with_findings(
        self,
        *,
        sandbox_id: str,
        sandbox: SandboxAdapter,
        known_files: set[str],
        build_system: str,
    ) -> tuple[AnalyzerExecutionOutcome, list[NormalizedFinding]]:
        if build_system != "maven":
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.SKIPPED,
                    error_message=f"PMD runner currently supports Maven (found {build_system}).",
                ),
                [],
            )
        try:
            exec_res = await sandbox.exec_allowlisted(
                sandbox_id,
                "pmd-analyze",
                ["mvn", _PMD_GOAL],
                timeout_seconds=240,
            )
            if exec_res.timed_out:
                return (
                    AnalyzerExecutionOutcome(
                        tool=self.name,
                        status=AnalyzerToolStatus.TIMEOUT,
                        exit_code=exec_res.exit_code,
                        duration_ms=exec_res.duration_ms,
                        error_message="PMD execution timed out in sandbox.",
                    ),
                    [],
                )
            raw_xml = await sandbox.read_workspace_file(sandbox_id, _DEFAULT_REPORT_PATH)
            findings = parse_pmd_xml(raw_xml, known_files=known_files)
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.PASSED,
                    exit_code=exec_res.exit_code,
                    duration_ms=exec_res.duration_ms,
                    findings_count=len(findings),
                    raw_report_bytes=len(raw_xml.encode("utf-8")),
                ),
                findings,
            )
        except CaretakerError as exc:
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.FAILED,
                    error_message=f"{exc.code.value}: {exc.message}",
                ),
                [],
            )
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.FAILED,
                    error_message=f"PMD failed: {type(exc).__name__}",
                ),
                [],
            )

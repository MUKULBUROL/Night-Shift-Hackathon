"""Checkstyle offline Maven runner and safe XML parser."""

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

_CHECKSTYLE_GOAL = "org.apache.maven.plugins:maven-checkstyle-plugin:3.5.0:check"
_DEFAULT_REPORT_PATH = "target/checkstyle-result.xml"

# Filter pure cosmetic/javadoc noise when repositories use Checkstyle's default sun_checks.xml
_NOISY_COSMETIC_CHECKS = frozenset(
    {
        "JavadocPackageCheck",
        "JavadocVariableCheck",
        "MissingJavadocMethodCheck",
        "JavadocStyleCheck",
        "FinalParametersCheck",
        "DesignForExtensionCheck",
        "LineLengthCheck",
    }
)

_HIGH_SIGNAL_RELIABILITY_CHECKS = frozenset(
    {
        "EmptyCatchBlockCheck",
        "EqualsHashCodeCheck",
        "FallThroughCheck",
        "MissingSwitchDefaultCheck",
        "ModifiedControlVariableCheck",
        "StringLiteralEqualityCheck",
    }
)


def _parse_pos_int(raw: str | None) -> int | None:
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val >= 1 else None
    except ValueError:
        return None


def _short_rule_name(source: str) -> str:
    cleaned = source.strip()
    if not cleaned:
        return "CheckstyleViolation"
    return cleaned.rsplit(".", 1)[-1]


def parse_checkstyle_xml(
    raw_xml: str,
    *,
    known_files: set[str] | None = None,
    max_findings: int = 300,
    include_cosmetic: bool = False,
) -> list[NormalizedFinding]:
    """Parse Checkstyle XML output into repository-grounded NormalizedFinding items."""
    if not raw_xml.strip():
        return []
    root = parse_safe_xml(raw_xml)
    if root.tag != "checkstyle":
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

        for err_node in file_node.find_children("error"):
            if len(findings) >= max_findings:
                break
            rule_name = _short_rule_name(err_node.attrib.get("source", ""))
            if not include_cosmetic and rule_name in _NOISY_COSMETIC_CHECKS:
                continue

            line = _parse_pos_int(err_node.attrib.get("line"))
            key = (rule_name, safe_path, line)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            raw_sev = err_node.attrib.get("severity", "warning").strip().lower()
            message = err_node.attrib.get("message", rule_name).strip() or rule_name

            is_rel = rule_name in _HIGH_SIGNAL_RELIABILITY_CHECKS
            category = FindingCategory.RELIABILITY if is_rel else FindingCategory.CODE_QUALITY
            if raw_sev == "error" and is_rel:
                severity = Severity.MEDIUM
                conf = 0.85
            elif raw_sev == "error":
                severity = Severity.LOW
                conf = 0.80
            elif raw_sev == "warning":
                severity = Severity.LOW
                conf = 0.72
            else:
                severity = Severity.INFO
                conf = 0.65

            findings.append(
                NormalizedFinding(
                    rule_id=f"CHECKSTYLE:{rule_name}",
                    category=category,
                    title=f"[{rule_name}] {message}"[:255],
                    description=message[:4000],
                    file_path=safe_path,
                    start_line=line,
                    end_line=line,
                    severity=severity,
                    confidence=conf,
                    confidence_bucket=confidence_bucket_for(conf),
                    evidence={
                        "tool": "checkstyle",
                        "rule": rule_name,
                        "source": err_node.attrib.get("source", ""),
                        "raw_severity": raw_sev,
                        "message": message[:300],
                    },
                    recommended_remediation=(
                        f"Address Checkstyle {rule_name} violation in {safe_path}"
                        + (f" at line {line}." if line else ".")
                    ),
                    risk_tier=RiskTier.LOW,
                    detection_source="checkstyle",
                )
            )
    return findings


class CheckstyleAnalyzer:
    """Executes Checkstyle offline via SandboxAdapter and parses XML findings."""

    name = "checkstyle"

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
                    error_message=(
                        f"Checkstyle runner currently supports Maven (found {build_system})."
                    ),
                ),
                [],
            )
        try:
            exec_res = await sandbox.exec_allowlisted(
                sandbox_id,
                "checkstyle-analyze",
                [
                    "mvn",
                    _CHECKSTYLE_GOAL,
                    "-Dcheckstyle.failOnViolation=false",
                    "-Dcheckstyle.failsOnError=false",
                ],
                timeout_seconds=240,
            )
            if exec_res.timed_out:
                return (
                    AnalyzerExecutionOutcome(
                        tool=self.name,
                        status=AnalyzerToolStatus.TIMEOUT,
                        exit_code=exec_res.exit_code,
                        duration_ms=exec_res.duration_ms,
                        error_message="Checkstyle execution timed out in sandbox.",
                    ),
                    [],
                )
            raw_xml = await sandbox.read_workspace_file(sandbox_id, _DEFAULT_REPORT_PATH)
            findings = parse_checkstyle_xml(raw_xml, known_files=known_files)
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
                    error_message=f"Checkstyle failed: {type(exc).__name__}",
                ),
                [],
            )

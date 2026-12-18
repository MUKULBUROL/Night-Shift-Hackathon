"""SpotBugs offline Maven runner and safe XML parser."""

from __future__ import annotations

from packages.analysis_engine.analyzers.base import (
    AnalyzerExecutionOutcome,
    AnalyzerToolStatus,
    confidence_bucket_for,
)
from packages.analysis_engine.paths import normalize_analyzer_file_path
from packages.analysis_engine.xml_safety import XmlNode, parse_safe_xml
from packages.domain.enums import FindingCategory, RiskTier, Severity
from packages.domain.errors import CaretakerError
from packages.domain.interfaces import SandboxAdapter
from packages.domain.schemas import NormalizedFinding

_SPOTBUGS_GOAL = "com.github.spotbugs:spotbugs-maven-plugin:4.8.6.4:spotbugs"
_DEFAULT_REPORT_PATH = "target/spotbugsXml.xml"

_CATEGORY_MAP: dict[str, FindingCategory] = {
    "CORRECTNESS": FindingCategory.RELIABILITY,
    "MT_CORRECTNESS": FindingCategory.RELIABILITY,
    "SECURITY": FindingCategory.RELIABILITY,
    "PERFORMANCE": FindingCategory.RELIABILITY,
    "BAD_PRACTICE": FindingCategory.CODE_QUALITY,
    "STYLE": FindingCategory.CODE_QUALITY,
    "MALICIOUS_CODE": FindingCategory.RELIABILITY,
    "I18N": FindingCategory.CODE_QUALITY,
    "EXPERIMENTAL": FindingCategory.CODE_QUALITY,
}

_SECURITY_HINTS = ("SQL", "XXE", "COMMAND", "PATH_TRAVERSAL", "CRYPTO", "XSS", "CSRF")


def _parse_pos_int(raw: str | None) -> int | None:
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val >= 1 else None
    except ValueError:
        return None


def _map_spotbugs_severity(
    bug_type: str, category: str, priority: int, rank: int | None
) -> tuple[Severity, RiskTier, float]:
    upper_type = bug_type.upper()
    if any(hint in upper_type for hint in _SECURITY_HINTS) or (rank is not None and rank <= 4):
        return Severity.HIGH, RiskTier.HIGH, 0.90
    if priority <= 1 or (rank is not None and rank <= 9):
        tier = RiskTier.HIGH if category in {"CORRECTNESS", "SECURITY"} else RiskTier.MEDIUM
        return Severity.HIGH, tier, 0.88
    if priority == 2 or (rank is not None and rank <= 14):
        return Severity.MEDIUM, RiskTier.MEDIUM, 0.80
    return Severity.LOW, RiskTier.LOW, 0.72


def parse_spotbugs_xml(
    raw_xml: str,
    *,
    known_files: set[str] | None = None,
    max_findings: int = 500,
) -> list[NormalizedFinding]:
    """Parse SpotBugs XML into repository-grounded NormalizedFinding records."""
    if not raw_xml.strip():
        return []
    root = parse_safe_xml(raw_xml)
    if root.tag != "BugCollection":
        return []

    findings: list[NormalizedFinding] = []
    seen_keys: set[tuple[str, str, int | None, str]] = set()

    for bug in root.find_children("BugInstance"):
        if len(findings) >= max_findings:
            break
        bug_type = bug.attrib.get("type", "").strip()
        if not bug_type:
            continue
        sb_cat = bug.attrib.get("category", "STYLE").strip().upper()
        priority = _parse_pos_int(bug.attrib.get("priority")) or 3
        rank = _parse_pos_int(bug.attrib.get("rank"))

        source_node: XmlNode | None = None
        for src in bug.find_children("SourceLine"):
            if src.attrib.get("primary") == "true":
                source_node = src
                break
        if source_node is None:
            desc_sources = bug.iter_descendants("SourceLine")
            source_node = desc_sources[0] if desc_sources else None
        if source_node is None:
            continue

        raw_path = source_node.attrib.get("sourcepath") or source_node.attrib.get("classname", "")
        if raw_path and "." in raw_path and not raw_path.endswith(".java"):
            raw_path = raw_path.replace(".", "/") + ".java"
        safe_path = normalize_analyzer_file_path(raw_path, known_files=known_files)
        if safe_path is None:
            continue

        start_line = _parse_pos_int(source_node.attrib.get("start"))
        end_line = _parse_pos_int(source_node.attrib.get("end"))
        if start_line is not None and (end_line is None or end_line < start_line):
            end_line = start_line

        dedupe_key = (bug_type, safe_path, start_line, sb_cat)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        short_msg = (bug.child_text("ShortMessage") or bug_type).strip()
        long_msg = (bug.child_text("LongMessage") or short_msg).strip()

        severity, risk_tier, conf = _map_spotbugs_severity(bug_type, sb_cat, priority, rank)
        category = _CATEGORY_MAP.get(sb_cat, FindingCategory.CODE_QUALITY)

        findings.append(
            NormalizedFinding(
                rule_id=f"SPOTBUGS:{bug_type}",
                category=category,
                title=f"[{bug_type}] {short_msg}"[:255],
                description=long_msg[:4000],
                file_path=safe_path,
                start_line=start_line,
                end_line=end_line,
                severity=severity,
                confidence=conf,
                confidence_bucket=confidence_bucket_for(conf),
                evidence={
                    "tool": "spotbugs",
                    "bug_type": bug_type,
                    "spotbugs_category": sb_cat,
                    "priority": priority,
                    "rank": rank,
                    "message": short_msg[:300],
                },
                recommended_remediation=(
                    f"Inspect and resolve SpotBugs finding {bug_type} in {safe_path}"
                    + (f" around line {start_line}." if start_line else ".")
                ),
                risk_tier=risk_tier,
                detection_source="spotbugs",
            )
        )
    return findings


class SpotBugsAnalyzer:
    """Executes SpotBugs offline via SandboxAdapter and parses XML findings."""

    name = "spotbugs"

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
                        f"SpotBugs runner currently supports Maven (found {build_system})."
                    ),
                ),
                [],
            )
        try:
            exec_res = await sandbox.exec_allowlisted(
                sandbox_id,
                "spotbugs-analyze",
                ["mvn", "test-compile", _SPOTBUGS_GOAL],
                timeout_seconds=300,
            )
            if exec_res.timed_out:
                return (
                    AnalyzerExecutionOutcome(
                        tool=self.name,
                        status=AnalyzerToolStatus.TIMEOUT,
                        exit_code=exec_res.exit_code,
                        duration_ms=exec_res.duration_ms,
                        error_message="SpotBugs execution timed out in sandbox.",
                    ),
                    [],
                )
            raw_xml = await sandbox.read_workspace_file(sandbox_id, _DEFAULT_REPORT_PATH)
            findings = parse_spotbugs_xml(raw_xml, known_files=known_files)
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
                    error_message=f"SpotBugs failed: {type(exc).__name__}",
                ),
                [],
            )

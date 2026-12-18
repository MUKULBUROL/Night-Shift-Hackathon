"""JaCoCo offline Maven test runner and safe XML coverage parser."""

from __future__ import annotations

from packages.analysis_engine.analyzers.base import (
    AnalyzerExecutionOutcome,
    AnalyzerToolStatus,
    CoverageMetrics,
    PackageCoverageMetric,
    confidence_bucket_for,
)
from packages.analysis_engine.paths import normalize_analyzer_file_path
from packages.analysis_engine.xml_safety import XmlNode, parse_safe_xml
from packages.domain.enums import FindingCategory, RiskTier, Severity
from packages.domain.errors import CaretakerError
from packages.domain.interfaces import SandboxAdapter
from packages.domain.schemas import NormalizedFinding

_JACOCO_PREPARE = "org.jacoco:jacoco-maven-plugin:0.8.12:prepare-agent"
_JACOCO_REPORT = "org.jacoco:jacoco-maven-plugin:0.8.12:report"
_DEFAULT_REPORT_PATH = "target/site/jacoco/jacoco.xml"


def _int_attr(node: XmlNode, name: str) -> int:
    try:
        return max(0, int(node.attrib.get(name, "0")))
    except ValueError:
        return 0


def _ratio(covered: int, missed: int) -> float:
    total = covered + missed
    if total <= 0:
        return 0.0
    return round(covered / total, 4)


def _extract_counters(node: XmlNode) -> dict[str, tuple[int, int]]:
    counters: dict[str, tuple[int, int]] = {}
    for counter in node.find_children("counter"):
        ctype = counter.attrib.get("type", "").strip().upper()
        if ctype:
            counters[ctype] = (_int_attr(counter, "covered"), _int_attr(counter, "missed"))
    return counters


def parse_jacoco_xml(
    raw_xml: str,
    *,
    known_files: set[str] | None = None,
    min_line_coverage: float = 0.40,
    min_branch_coverage: float = 0.30,
) -> tuple[CoverageMetrics, list[NormalizedFinding]]:
    """Parse JaCoCo XML coverage counters into metrics and threshold-explained findings."""
    if not raw_xml.strip():
        return CoverageMetrics(), []
    root = parse_safe_xml(raw_xml, allow_jacoco_doctype=True)
    if root.tag != "report":
        return CoverageMetrics(), []

    top_counters = _extract_counters(root)
    inst_c, inst_m = top_counters.get("INSTRUCTION", (0, 0))
    br_c, br_m = top_counters.get("BRANCH", (0, 0))
    ln_c, ln_m = top_counters.get("LINE", (0, 0))
    meth_c, meth_m = top_counters.get("METHOD", (0, 0))

    packages: list[PackageCoverageMetric] = []
    uncovered_classes: list[str] = []
    findings: list[NormalizedFinding] = []

    for pkg in root.find_children("package"):
        pkg_name = pkg.attrib.get("name", "").strip()
        pkg_counters = _extract_counters(pkg)
        p_lc, p_lm = pkg_counters.get("LINE", (0, 0))
        p_bc, p_bm = pkg_counters.get("BRANCH", (0, 0))
        packages.append(
            PackageCoverageMetric(
                package_name=pkg_name.replace("/", ".") or "(default)",
                line_covered=p_lc,
                line_missed=p_lm,
                line_ratio=_ratio(p_lc, p_lm),
                branch_covered=p_bc,
                branch_missed=p_bm,
                branch_ratio=_ratio(p_bc, p_bm),
            )
        )

        # Look up exact sourcefile paths in package to ground uncovered production classes
        for cls_node in pkg.find_children("class"):
            cls_name = cls_node.attrib.get("name", "").strip()
            src_file = cls_node.attrib.get("sourcefilename", "").strip()
            if not cls_name or "$" in cls_name:
                continue
            cls_counters = _extract_counters(cls_node)
            c_lc, c_lm = cls_counters.get("LINE", (0, 0))
            if c_lc == 0 and c_lm >= 5:
                rel_candidate = f"{pkg_name}/{src_file}" if pkg_name and src_file else cls_name
                grounded = normalize_analyzer_file_path(
                    rel_candidate, known_files=known_files
                )
                if grounded and "src/test/" not in grounded:
                    uncovered_classes.append(grounded)
                    if len(findings) < 10 and any(
                        token in cls_name
                        for token in ("Service", "Controller", "Security", "Token", "Calculator")
                    ):
                        findings.append(
                            NormalizedFinding(
                                rule_id="JACOCO:UNCOVERED_COMPONENT",
                                category=FindingCategory.TESTING,
                                title=f"Zero test line coverage for {grounded}",
                                description=(
                                    f"JaCoCo measured 0/{c_lm} covered lines in '{grounded}', "
                                    f"below minimum coverage ({min_line_coverage:.0%})."
                                ),
                                file_path=grounded,
                                start_line=1,
                                end_line=None,
                                severity=Severity.MEDIUM,
                                confidence=0.92,
                                confidence_bucket=confidence_bucket_for(0.92),
                                evidence={
                                    "tool": "jacoco",
                                    "class_name": cls_name.replace("/", "."),
                                    "line_covered": c_lc,
                                    "line_missed": c_lm,
                                    "line_ratio": 0.0,
                                    "configured_min_line_coverage": min_line_coverage,
                                },
                                recommended_remediation=(
                                    f"Add focused JUnit unit tests covering edge cases and "
                                    f"error paths in {grounded}."
                                ),
                                risk_tier=RiskTier.LOW,
                                detection_source="jacoco",
                            )
                        )

    # Fallback sum from packages if top-level counters were omitted
    if ln_c + ln_m == 0 and packages:
        ln_c = sum(p.line_covered for p in packages)
        ln_m = sum(p.line_missed for p in packages)
    if br_c + br_m == 0 and packages:
        br_c = sum(p.branch_covered for p in packages)
        br_m = sum(p.branch_missed for p in packages)

    line_ratio = _ratio(ln_c, ln_m)
    branch_ratio = _ratio(br_c, br_m)
    inst_ratio = _ratio(inst_c, inst_m)

    metrics = CoverageMetrics(
        instruction_covered=inst_c,
        instruction_missed=inst_m,
        instruction_ratio=inst_ratio,
        branch_covered=br_c,
        branch_missed=br_m,
        branch_ratio=branch_ratio,
        line_covered=ln_c,
        line_missed=ln_m,
        line_ratio=line_ratio,
        method_covered=meth_c,
        method_missed=meth_m,
        packages=packages,
        uncovered_classes=sorted(set(uncovered_classes)),
    )

    if (ln_c + ln_m) > 0 and (
        line_ratio < min_line_coverage or ((br_c + br_m) > 0 and branch_ratio < min_branch_coverage)
    ):
        anchor_file = uncovered_classes[0] if uncovered_classes else "pom.xml"
        if known_files is not None and anchor_file not in known_files and known_files:
            anchor_file = sorted(known_files)[0]
        findings.insert(
            0,
            NormalizedFinding(
                rule_id="JACOCO:LOW_COVERAGE_THRESHOLD",
                category=FindingCategory.TESTING,
                title=(
                    f"Repository test coverage below configured threshold "
                    f"(line {line_ratio:.1%}, branch {branch_ratio:.1%})"
                ),
                description=(
                    f"JaCoCo measured repository line coverage at {line_ratio:.1%} "
                    f"({ln_c}/{ln_c + ln_m} lines; min {min_line_coverage:.0%}) and branch "
                    f"coverage at {branch_ratio:.1%} ({br_c}/{br_c + br_m} branches; min "
                    f"{min_branch_coverage:.0%})."
                ),
                file_path=anchor_file,
                start_line=None,
                end_line=None,
                severity=Severity.LOW,
                confidence=0.95,
                confidence_bucket=confidence_bucket_for(0.95),
                evidence={
                    "tool": "jacoco",
                    "line_covered": ln_c,
                    "line_missed": ln_m,
                    "line_ratio": line_ratio,
                    "branch_covered": br_c,
                    "branch_missed": br_m,
                    "branch_ratio": branch_ratio,
                    "min_line_coverage": min_line_coverage,
                    "min_branch_coverage": min_branch_coverage,
                    "uncovered_class_count": len(uncovered_classes),
                },
                recommended_remediation=(
                    "Expand JUnit unit and regression test coverage for uncovered service, "
                    "validation, and error-handling branches."
                ),
                risk_tier=RiskTier.LOW,
                detection_source="jacoco",
            ),
        )

    return metrics, findings


class JaCoCoAnalyzer:
    """Executes tests with JaCoCo offline via SandboxAdapter and parses coverage metrics."""

    name = "jacoco"

    async def run_with_coverage(
        self,
        *,
        sandbox_id: str,
        sandbox: SandboxAdapter,
        known_files: set[str],
        build_system: str,
        min_line_coverage: float = 0.40,
        min_branch_coverage: float = 0.30,
    ) -> tuple[AnalyzerExecutionOutcome, CoverageMetrics | None, list[NormalizedFinding]]:
        if build_system != "maven":
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.SKIPPED,
                    error_message=(
                        f"JaCoCo runner currently supports Maven (found {build_system})."
                    ),
                ),
                None,
                [],
            )
        try:
            exec_res = await sandbox.exec_allowlisted(
                sandbox_id,
                "jacoco-test-coverage",
                ["mvn", _JACOCO_PREPARE, "test", _JACOCO_REPORT],
                timeout_seconds=300,
            )
            if exec_res.timed_out:
                return (
                    AnalyzerExecutionOutcome(
                        tool=self.name,
                        status=AnalyzerToolStatus.TIMEOUT,
                        exit_code=exec_res.exit_code,
                        duration_ms=exec_res.duration_ms,
                        error_message="JaCoCo test execution timed out in sandbox.",
                    ),
                    None,
                    [],
                )
            raw_xml = await sandbox.read_workspace_file(sandbox_id, _DEFAULT_REPORT_PATH)
            metrics, findings = parse_jacoco_xml(
                raw_xml,
                known_files=known_files,
                min_line_coverage=min_line_coverage,
                min_branch_coverage=min_branch_coverage,
            )
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.PASSED,
                    exit_code=exec_res.exit_code,
                    duration_ms=exec_res.duration_ms,
                    findings_count=len(findings),
                    raw_report_bytes=len(raw_xml.encode("utf-8")),
                ),
                metrics,
                findings,
            )
        except CaretakerError as exc:
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.FAILED,
                    error_message=f"{exc.code.value}: {exc.message}",
                ),
                None,
                [],
            )
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            return (
                AnalyzerExecutionOutcome(
                    tool=self.name,
                    status=AnalyzerToolStatus.FAILED,
                    error_message=f"JaCoCo failed: {type(exc).__name__}",
                ),
                None,
                [],
            )

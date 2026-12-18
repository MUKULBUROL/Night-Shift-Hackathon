"""Deterministic finding normalization, SHA-256 fingerprinting, and deduplication.

Fingerprint Algorithm
---------------------
Each canonical finding receives a deterministic 64-character lowercase SHA-256 hex digest computed
exclusively from stable issue attributes:

    SHA-256(f"{canonical_rule_id}|{normalized_file_path}|{line_anchor}")

where:
- ``canonical_rule_id`` maps tool-specific synonymous rules (e.g. PMD EmptyCatchBlock,
  Checkstyle EmptyCatchBlockCheck, SpotBugs DE_MIGHT_IGNORE) to one canonical rule identifier,
  or preserves the normalized uppercase ``rule_id`` when no synonym family exists.
- ``normalized_file_path`` is the validated POSIX repository-relative path with no temporary
  sandbox mount prefixes (``/workspace/``) or timestamps.
- ``line_anchor`` is ``str(start_line)`` when present or ``"0"`` when missing.

Unstable fields (random UUIDs, scan_run_id, timestamps, sandbox IDs, container IDs, LLM text)
are strictly excluded from the fingerprint calculation so repeated scans produce identical hashes.
"""

from __future__ import annotations

import hashlib
import posixpath
from typing import Any

from packages.analysis_engine.analyzers.base import confidence_bucket_for
from packages.domain.enums import Severity
from packages.domain.logging import redact_mapping, redact_secrets
from packages.domain.schemas import NormalizedFinding

_SEVERITY_RANK: dict[Severity, int] = {
    Severity.INFO: 0,
    Severity.LOW: 1,
    Severity.MEDIUM: 2,
    Severity.HIGH: 3,
    Severity.CRITICAL: 4,
}

# Explicit cross-analyzer equivalence mapping; avoids merging distinct rules blindly.
CANONICAL_RULE_EQUIVALENCE: dict[str, str] = {
    "PMD:EMPTYCATCHBLOCK": "CANON:EMPTY_CATCH_BLOCK",
    "CHECKSTYLE:EMPTYCATCHBLOCKCHECK": "CANON:EMPTY_CATCH_BLOCK",
    "SPOTBUGS:DE_MIGHT_IGNORE": "CANON:EMPTY_CATCH_BLOCK",
    "SPOTBUGS:UPM_UNCALLED_PRIVATE_METHOD": "CANON:UNUSED_PRIVATE_METHOD",
    "PMD:UNUSEDPRIVATEMETHOD": "CANON:UNUSED_PRIVATE_METHOD",
    "JAVA_STRUCT:UNUSED_PRIVATE_METHOD": "CANON:UNUSED_PRIVATE_METHOD",
    "SPOTBUGS:NP_NULL_ON_SOME_PATH": "CANON:NULL_DEREFERENCE",
    "SPOTBUGS:NP_ALWAYS_NULL": "CANON:NULL_DEREFERENCE",
    "SPOTBUGS:NP_NULL_ON_SOME_PATH_FROM_RETURN_VALUE": "CANON:NULL_DEREFERENCE",
    "JAVA_STRUCT:UNGUARDED_NULL_DEREF": "CANON:NULL_DEREFERENCE",
    "SPOTBUGS:ICAST_IDIV_CAST_TO_DOUBLE": "CANON:INTEGER_DIVISION_TRUNCATION",
    "JAVA_STRUCT:INT_DIVISION_TRUNCATION": "CANON:INTEGER_DIVISION_TRUNCATION",
    "SPOTBUGS:URF_UNREAD_FIELD": "CANON:UNUSED_PRIVATE_FIELD",
    "PMD:UNUSEDPRIVATEFIELD": "CANON:UNUSED_PRIVATE_FIELD",
    "PMD:COGNITIVECOMPLEXITY": "CANON:HIGH_METHOD_COMPLEXITY",
    "PMD:CYCLOMATICCOMPLEXITY": "CANON:HIGH_METHOD_COMPLEXITY",
    "CHECKSTYLE:CYCLOMATICCOMPLEXITYCHECK": "CANON:HIGH_METHOD_COMPLEXITY",
    "JAVA_STRUCT:COMPLEX_NESTED_METHOD": "CANON:HIGH_METHOD_COMPLEXITY",
}


def resolve_canonical_rule_id(rule_id: str) -> str:
    """Resolve an analyzer-specific rule ID into a canonical normalized rule ID."""
    upper = rule_id.strip().upper()
    return CANONICAL_RULE_EQUIVALENCE.get(upper, upper)


def compute_finding_fingerprint(finding: NormalizedFinding) -> str:
    """Compute a stable SHA-256 fingerprint from canonical rule, repo path, and line anchor."""
    canonical = finding.canonical_rule_id or resolve_canonical_rule_id(finding.rule_id)
    rel_path = posixpath.normpath(finding.file_path.strip().replace("\\", "/"))
    if rel_path.startswith("workspace/"):
        rel_path = rel_path.removeprefix("workspace/")
    line_anchor = str(finding.start_line) if finding.start_line is not None else "0"
    payload = f"{canonical}|{rel_path}|{line_anchor}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_finding(finding: NormalizedFinding) -> NormalizedFinding:
    """Normalize rule ID, file path, line bounds, evidence shape, and deterministic fingerprint."""
    rel_path = posixpath.normpath(finding.file_path.strip().replace("\\", "/"))
    start_line = finding.start_line
    end_line = finding.end_line
    if start_line is not None and end_line is not None and end_line < start_line:
        end_line = start_line

    canonical = finding.canonical_rule_id or resolve_canonical_rule_id(finding.rule_id)
    confidence = round(min(max(float(finding.confidence), 0.0), 1.0), 3)

    raw_evidence = dict(finding.evidence or {})
    if "analyzer_evidence" not in raw_evidence:
        evidence: dict[str, Any] = {
            "analyzer_evidence": redact_mapping(raw_evidence),
            "original_rule_id": finding.rule_id,
            "detection_source": finding.detection_source,
        }
    else:
        evidence = redact_mapping(raw_evidence)

    safe_title = redact_secrets(" ".join(finding.title.split()))[:255]
    safe_desc = redact_secrets(finding.description.strip())[:4000]
    safe_remed = redact_secrets(finding.recommended_remediation.strip())[:2000]

    normalized = finding.model_copy(
        update={
            "rule_id": finding.rule_id.strip(),
            "canonical_rule_id": canonical,
            "file_path": rel_path,
            "start_line": start_line,
            "end_line": end_line,
            "title": safe_title,
            "description": safe_desc,
            "confidence": confidence,
            "confidence_bucket": confidence_bucket_for(confidence),
            "evidence": evidence,
            "recommended_remediation": safe_remed,
            "detection_source": finding.detection_source.strip().lower(),
        }
    )
    return normalized.model_copy(update={"fingerprint": compute_finding_fingerprint(normalized)})


def _lines_compatible(a: NormalizedFinding, b: NormalizedFinding) -> bool:
    if a.start_line is None or b.start_line is None:
        return a.start_line is None and b.start_line is None
    return abs(a.start_line - b.start_line) <= 2


def _merge_findings(primary: NormalizedFinding, secondary: NormalizedFinding) -> NormalizedFinding:
    p_rank = (_SEVERITY_RANK[primary.severity], primary.confidence, primary.detection_source)
    s_rank = (_SEVERITY_RANK[secondary.severity], secondary.confidence, secondary.detection_source)
    winner, loser = (primary, secondary) if p_rank >= s_rank else (secondary, primary)

    corroborating = list(winner.also_detected_by)
    for src in [loser.detection_source, *loser.also_detected_by]:
        if src and src != winner.detection_source and src not in corroborating:
            corroborating.append(src)

    merged_evidence = dict(winner.evidence)
    reports = list(merged_evidence.get("corroborating_reports", []))
    reports.append(
        {
            "detection_source": loser.detection_source,
            "rule_id": loser.rule_id,
            "start_line": loser.start_line,
            "end_line": loser.end_line,
        }
    )
    merged_evidence["corroborating_reports"] = reports

    # Slight bounded confidence boost when independent deterministic analyzers corroborate
    boosted_conf = (
        round(min(0.99, max(winner.confidence, loser.confidence) + 0.05), 3)
        if winner.detection_source != loser.detection_source
        else winner.confidence
    )

    return winner.model_copy(
        update={
            "confidence": boosted_conf,
            "confidence_bucket": confidence_bucket_for(boosted_conf),
            "also_detected_by": sorted(set(corroborating)),
            "evidence": merged_evidence,
        }
    )


def deduplicate_findings(findings: list[NormalizedFinding]) -> list[NormalizedFinding]:
    """Deterministically deduplicate repeated and cross-analyzer equivalent findings."""
    normalized_items = [normalize_finding(item) for item in findings]
    normalized_items.sort(
        key=lambda f: (
            f.file_path,
            f.start_line or 0,
            f.canonical_rule_id or f.rule_id,
            -_SEVERITY_RANK[f.severity],
            -f.confidence,
            f.detection_source,
        )
    )

    kept: list[NormalizedFinding] = []
    by_exact_fp: dict[str, int] = {}

    for item in normalized_items:
        fp = item.fingerprint or compute_finding_fingerprint(item)
        if fp in by_exact_fp:
            idx = by_exact_fp[fp]
            kept[idx] = _merge_findings(kept[idx], item)
            continue

        # Check near-line cross-analyzer equivalence ONLY for explicit CANON:* mappings
        canon = item.canonical_rule_id or ""
        merged_near_idx: int | None = None
        if canon.startswith("CANON:"):
            for idx, prev in enumerate(kept):
                if (
                    prev.file_path == item.file_path
                    and prev.canonical_rule_id == canon
                    and _lines_compatible(prev, item)
                ):
                    merged_near_idx = idx
                    break

        if merged_near_idx is not None:
            kept[merged_near_idx] = _merge_findings(kept[merged_near_idx], item)
            continue

        by_exact_fp[fp] = len(kept)
        kept.append(item)

    return kept

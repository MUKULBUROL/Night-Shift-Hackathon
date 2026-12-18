"""Analysis engine package exposing read-only repository reconnaissance adapters."""

from packages.analysis_engine.java_recon import JavaAnalyzerAdapter, JavaReconnaissanceAnalyzer
from packages.analysis_engine.normalization import (
    compute_finding_fingerprint,
    deduplicate_findings,
    normalize_finding,
)
from packages.analysis_engine.reader import (
    LocalReadOnlyTreeReader,
    RepoContentReader,
    RepositoryProviderReader,
    SandboxContentReader,
)

__all__ = [
    "JavaAnalyzerAdapter",
    "JavaReconnaissanceAnalyzer",
    "LocalReadOnlyTreeReader",
    "RepoContentReader",
    "RepositoryProviderReader",
    "SandboxContentReader",
    "compute_finding_fingerprint",
    "deduplicate_findings",
    "normalize_finding",
]

"""Repository-contained path normalization and exclusion matching for analyzer outputs."""

from __future__ import annotations

import posixpath
from fnmatch import fnmatch

from packages.domain.errors import PolicyBlockedError, ValidationDomainError
from packages.github_integration.safety import is_blocked_file_path, validate_repo_relative_path

_DEFAULT_SOURCE_ROOTS: tuple[str, ...] = (
    "src/main/java",
    "src/test/java",
    "src/main/kotlin",
    "src/test/kotlin",
)


def normalize_analyzer_file_path(
    raw_path: str | None,
    *,
    known_files: set[str] | None = None,
    source_roots: tuple[str, ...] = _DEFAULT_SOURCE_ROOTS,
) -> str | None:
    """Normalize an untrusted analyzer path and ensure it remains inside the scanned repo.

    Handles leading /workspace/ prefixes, Windows separators, and SpotBugs package-relative
    source paths (e.g. ``com/acme/Foo.java``) while rejecting path traversal, secret files,
    compiled artifacts, or ungrounded paths outside the scanned repository tree.
    """
    if not raw_path:
        return None
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return None

    for prefix in ("/workspace/", "/workspace", "./"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break

    cleaned = cleaned.lstrip("/") if raw_path.strip().startswith("/workspace/") else cleaned

    # Direct validation first (rejects any remaining leading /, drive letters, traversal, secrets)
    try:
        candidate = validate_repo_relative_path(cleaned)
    except (ValidationDomainError, PolicyBlockedError):
        return None

    if is_blocked_file_path(candidate):
        return None

    if known_files is None:
        return candidate

    if candidate in known_files:
        return candidate

    # SpotBugs often emits sourcepath relative to src/main/java (e.g. com/acme/Service.java)
    for root in source_roots:
        prefixed = posixpath.normpath(f"{root}/{candidate}")
        if prefixed in known_files and not is_blocked_file_path(prefixed):
            return prefixed

    # Suffix fallback only when unique inside known_files
    suffix_matches = [p for p in known_files if p.endswith(f"/{candidate}") or p == candidate]
    if len(suffix_matches) == 1 and not is_blocked_file_path(suffix_matches[0]):
        return suffix_matches[0]

    return None


def is_excluded_path(file_path: str, exclusion_patterns: list[str]) -> bool:
    """Return True if a normalized repository-relative path matches any exclusion glob."""
    for raw_pattern in exclusion_patterns:
        pattern = raw_pattern.strip()
        if not pattern:
            continue
        if fnmatch(file_path, pattern):
            return True
        if pattern.endswith("/**"):
            prefix = pattern[:-3].rstrip("/")
            if file_path == prefix or file_path.startswith(f"{prefix}/"):
                return True
        if pattern.startswith("**/") and fnmatch(file_path, pattern[3:]):
            return True
    return False

"""Safe repository path normalization and secret/binary file blocklist."""

from __future__ import annotations

import posixpath
from fnmatch import fnmatch

from packages.domain.errors import PolicyBlockedError, ValidationDomainError

MAX_FILE_READ_BYTES = 512 * 1024  # 512 KiB

_BLOCKED_BASENAMES: tuple[str, ...] = (
    ".env",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    ".npmrc",
    ".pypirc",
    ".netrc",
)

_BLOCKED_PATTERNS: tuple[str, ...] = (
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*credentials*",
    "*.class",
    "*.jar",
    "*.war",
    "*.exe",
    "*.bin",
)

_ALLOWED_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}


def validate_repo_relative_path(raw_path: str) -> str:
    """Validate and normalize a repository-relative POSIX file path."""
    if not raw_path or "\x00" in raw_path or "\\" in raw_path:
        raise ValidationDomainError("Invalid repository file path.")
    stripped = raw_path.strip()
    if stripped.startswith("/") or ":" in stripped.split("/")[0]:
        raise ValidationDomainError("Absolute or drive-prefixed paths are not permitted.")
    normalized = posixpath.normpath(stripped)
    if normalized in {"", "."} or normalized.startswith("../") or normalized == "..":
        raise ValidationDomainError("Path traversal outside repository root is not permitted.")
    if normalized == ".git" or normalized.startswith(".git/"):
        raise PolicyBlockedError("Access to .git metadata is prohibited.")
    return normalized


def is_blocked_file_path(normalized_path: str) -> bool:
    """Return True if the file path matches secret or compiled binary exclusions."""
    basename = posixpath.basename(normalized_path).lower()
    if basename in _ALLOWED_ENV_TEMPLATES:
        return False
    if basename in _BLOCKED_BASENAMES:
        return True
    return any(fnmatch(basename, pattern) for pattern in _BLOCKED_PATTERNS)


def ensure_safe_readable_path(raw_path: str) -> str:
    """Validate path safety and enforce secret/binary read blocklist."""
    normalized = validate_repo_relative_path(raw_path)
    if is_blocked_file_path(normalized):
        raise PolicyBlockedError(
            "Reading secret or binary artifact files is blocked by policy.",
            details={"path": normalized},
        )
    return normalized

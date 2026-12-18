"""Read-only repository tree and file access boundaries for analysis_engine."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from packages.domain.errors import PolicyBlockedError, ValidationDomainError
from packages.domain.interfaces import RepositoryProvider, SandboxAdapter
from packages.github_integration.safety import (
    MAX_FILE_READ_BYTES,
    ensure_safe_readable_path,
    is_blocked_file_path,
    validate_repo_relative_path,
)

IGNORED_DIRECTORY_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        "target",
        "build",
        ".gradle",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".idea",
        ".mvn",
    }
)
MAX_TREE_PATHS = 10_000
MAX_FILES_READ = 400


def should_ignore_repo_path(path: str) -> bool:
    """Return True if a path belongs to ignored vendor/build dirs or blocked secret/binary files."""
    normalized = validate_repo_relative_path(path)
    parts = normalized.split("/")
    if any(part in IGNORED_DIRECTORY_NAMES for part in parts[:-1]):
        return True
    if parts[0] in IGNORED_DIRECTORY_NAMES:
        return True
    return is_blocked_file_path(normalized)


def filter_safe_tree_paths(
    raw_paths: Iterable[str],
    *,
    max_paths: int = MAX_TREE_PATHS,
) -> list[str]:
    """Normalize, filter, deduplicate, and bound repository-relative file paths."""
    safe: set[str] = set()
    for raw in raw_paths:
        if not raw:
            continue
        try:
            normalized = validate_repo_relative_path(raw)
        except (PolicyBlockedError, ValidationDomainError):
            continue
        if should_ignore_repo_path(normalized):
            continue
        safe.add(normalized)
        if len(safe) >= max_paths:
            break
    return sorted(safe)


class RepoContentReader(Protocol):
    """Read-only file/tree access interface independent of GitHub vs. Sandbox transport."""

    async def list_files(self) -> list[str]: ...

    async def read_file(self, path: str) -> str: ...


class RepositoryProviderReader:
    """Read-only adapter backed by RepositoryProvider (GitHub API or MockRepositoryProvider)."""

    def __init__(
        self,
        *,
        provider: RepositoryProvider,
        installation_id: int,
        repo_id: int,
        owner: str,
        repo_name: str,
        commit_sha: str,
        max_files_read: int = MAX_FILES_READ,
    ) -> None:
        self._provider = provider
        self._installation_id = installation_id
        self._repo_id = repo_id
        self._owner = owner
        self._repo_name = repo_name
        self._commit_sha = commit_sha
        self._max_files_read = max_files_read
        self._tree_cache: list[str] | None = None
        self._file_cache: dict[str, str] = {}

    async def list_files(self) -> list[str]:
        if self._tree_cache is None:
            raw_tree = await self._provider.list_tree(
                self._installation_id,
                self._repo_id,
                self._owner,
                self._repo_name,
                self._commit_sha,
            )
            self._tree_cache = filter_safe_tree_paths(raw_tree)
        return list(self._tree_cache)

    async def read_file(self, path: str) -> str:
        safe_path = ensure_safe_readable_path(path)
        if safe_path in self._file_cache:
            return self._file_cache[safe_path]
        if len(self._file_cache) >= self._max_files_read:
            raise PolicyBlockedError(
                "Repository reconnaissance file read budget exceeded.",
                details={"max_files_read": self._max_files_read},
            )
        content = await self._provider.read_file(
            self._installation_id,
            self._repo_id,
            self._owner,
            self._repo_name,
            safe_path,
            self._commit_sha,
        )
        if len(content.encode("utf-8")) > MAX_FILE_READ_BYTES:
            raise PolicyBlockedError(
                "File exceeds maximum safe inspection size.",
                details={"path": safe_path, "max_bytes": MAX_FILE_READ_BYTES},
            )
        self._file_cache[safe_path] = content
        return content


class LocalReadOnlyTreeReader:
    """Strictly read-only local directory reader with symlink-escape and secret guards."""

    def __init__(self, root_dir: Path, *, max_files_read: int = MAX_FILES_READ) -> None:
        self._root = root_dir.resolve()
        if not self._root.is_dir():
            raise ValidationDomainError("Target repository path is not a directory.")
        self._max_files_read = max_files_read
        self._tree_cache: list[str] | None = None
        self._file_cache: dict[str, str] = {}

    async def list_files(self) -> list[str]:
        if self._tree_cache is not None:
            return list(self._tree_cache)

        discovered: list[str] = []
        for current_root, dirnames, filenames in os.walk(self._root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames if d not in IGNORED_DIRECTORY_NAMES and not d.startswith(".git")
            )
            rel_dir = Path(current_root).resolve().relative_to(self._root)
            for filename in sorted(filenames):
                full_path = Path(current_root) / filename
                if full_path.is_symlink():
                    continue
                rel_posix = (rel_dir / filename).as_posix()
                if rel_posix.startswith("./"):
                    rel_posix = rel_posix[2:]
                discovered.append(rel_posix)

        self._tree_cache = filter_safe_tree_paths(discovered)
        return list(self._tree_cache)

    async def read_file(self, path: str) -> str:
        safe_path = ensure_safe_readable_path(path)
        if safe_path in self._file_cache:
            return self._file_cache[safe_path]
        if len(self._file_cache) >= self._max_files_read:
            raise PolicyBlockedError(
                "Repository reconnaissance file read budget exceeded.",
                details={"max_files_read": self._max_files_read},
            )

        candidate = self._root / safe_path
        if candidate.is_symlink():
            raise PolicyBlockedError("Symlink reads are blocked during repository reconnaissance.")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self._root):
            raise ValidationDomainError("Resolved path escapes repository root.")
        if not resolved.is_file():
            raise ValidationDomainError("Target path does not exist or is not a file.")
        size_bytes = resolved.stat().st_size
        if size_bytes > MAX_FILE_READ_BYTES:
            raise PolicyBlockedError(
                "File exceeds maximum safe inspection size.",
                details={"path": safe_path, "size": size_bytes, "max_bytes": MAX_FILE_READ_BYTES},
            )

        content = resolved.read_text(encoding="utf-8", errors="replace")
        self._file_cache[safe_path] = content
        return content


class SandboxContentReader:
    """Read-only adapter over SandboxAdapter for in-sandbox AnalyzerAdapter execution."""

    def __init__(
        self,
        *,
        sandbox_id: str,
        sandbox: SandboxAdapter,
        max_files_read: int = MAX_FILES_READ,
    ) -> None:
        self._sandbox_id = sandbox_id
        self._sandbox = sandbox
        self._max_files_read = max_files_read
        self._tree_cache: list[str] | None = None
        self._file_cache: dict[str, str] = {}

    async def list_files(self) -> list[str]:
        if self._tree_cache is None:
            result = await self._sandbox.exec_allowlisted(
                self._sandbox_id,
                "list-repo-files",
                ["git", "ls-files"],
            )
            if result.exit_code != 0:
                fallback = await self._sandbox.exec_allowlisted(
                    self._sandbox_id,
                    "find-repo-files",
                    ["find", ".", "-type", "f"],
                )
                raw_lines = [line.removeprefix("./") for line in fallback.stdout.splitlines()]
            else:
                raw_lines = result.stdout.splitlines()
            self._tree_cache = filter_safe_tree_paths(raw_lines)
        return list(self._tree_cache)

    async def read_file(self, path: str) -> str:
        safe_path = ensure_safe_readable_path(path)
        if safe_path in self._file_cache:
            return self._file_cache[safe_path]
        if len(self._file_cache) >= self._max_files_read:
            raise PolicyBlockedError(
                "Repository reconnaissance file read budget exceeded.",
                details={"max_files_read": self._max_files_read},
            )
        content = await self._sandbox.read_workspace_file(self._sandbox_id, safe_path)
        if len(content.encode("utf-8")) > MAX_FILE_READ_BYTES:
            raise PolicyBlockedError(
                "File exceeds maximum safe inspection size.",
                details={"path": safe_path, "max_bytes": MAX_FILE_READ_BYTES},
            )
        self._file_cache[safe_path] = content
        return content

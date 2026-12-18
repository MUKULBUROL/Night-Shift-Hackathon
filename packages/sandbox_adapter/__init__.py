"""Isolated ephemeral sandbox execution adapter and lifecycle manager."""

from packages.sandbox_adapter.allowlist import (
    FORBIDDEN_SANDBOX_ENV_KEYS,
    parse_unified_diff_paths,
    prepare_offline_maven_argv,
    validate_allowlisted_command,
    validate_clone_url,
    validate_commit_sha,
    validate_diff_against_allowed_paths,
)
from packages.sandbox_adapter.docker_adapter import DockerSandboxAdapter
from packages.sandbox_adapter.factory import create_sandbox_adapter
from packages.sandbox_adapter.manager import SandboxManager
from packages.sandbox_adapter.mock_adapter import MockSandboxAdapter
from packages.sandbox_adapter.models import SandboxLifecycleState, SandboxRecord

__all__ = [
    "FORBIDDEN_SANDBOX_ENV_KEYS",
    "DockerSandboxAdapter",
    "MockSandboxAdapter",
    "SandboxLifecycleState",
    "SandboxManager",
    "SandboxRecord",
    "create_sandbox_adapter",
    "parse_unified_diff_paths",
    "prepare_offline_maven_argv",
    "validate_allowlisted_command",
    "validate_clone_url",
    "validate_commit_sha",
    "validate_diff_against_allowed_paths",
]

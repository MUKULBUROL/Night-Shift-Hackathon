"""Lifecycle models and constants for ephemeral sandbox execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from packages.domain.interfaces import SandboxLimits


class SandboxLifecycleState(StrEnum):
    """Explicit lifecycle state of an ephemeral sandbox instance."""

    PROVISIONING = "PROVISIONING"
    READY = "READY"
    DESTROYED = "DESTROYED"
    FAILED = "FAILED"


@dataclass
class SandboxRecord:
    """Control-plane tracking metadata for one ephemeral sandbox."""

    sandbox_id: str
    run_id: str
    container_id: str | None
    limits: SandboxLimits
    state: SandboxLifecycleState
    created_at: datetime
    expires_at: datetime
    destroyed_at: datetime | None = None
    checked_out_sha: str | None = None
    network_isolated: bool = True
    command_count: int = 0

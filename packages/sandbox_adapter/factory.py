"""Factory constructing the configured SandboxAdapter driver."""

from __future__ import annotations

from packages.domain.config import Settings
from packages.domain.interfaces import SandboxAdapter
from packages.sandbox_adapter.docker_adapter import DockerSandboxAdapter
from packages.sandbox_adapter.mock_adapter import MockSandboxAdapter
from packages.sandbox_adapter.tirion_adapter import (
    MockTirionWorker,
    TirionDockerAdapter,
    TirionWorkerProtocol,
)


def create_sandbox_adapter(settings: Settings) -> SandboxAdapter:
    """Instantiate the configured SandboxAdapter ('docker' or 'mock')."""
    if settings.sandbox_provider == "mock":
        return MockSandboxAdapter()
    return DockerSandboxAdapter(settings)


def create_tirion_worker(settings: Settings) -> TirionWorkerProtocol:
    """Instantiate the configured Tirion worker ('docker' when enabled, else mock)."""
    if settings.tirion_enabled:
        return TirionDockerAdapter(settings)
    return MockTirionWorker()

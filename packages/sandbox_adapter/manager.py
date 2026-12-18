"""Lifecycle manager guaranteeing unconditional sandbox cleanup and usage metering."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.domain.db.models import UsageRecord
from packages.domain.enums import UsageMetricType
from packages.domain.interfaces import SandboxAdapter, SandboxLimits
from packages.sandbox_adapter.mock_adapter import MockSandboxAdapter

logger = logging.getLogger(__name__)


class SandboxManager:
    """Coordinates sandbox provisioning, pinned checkout, and guaranteed teardown."""

    def __init__(self, adapter: SandboxAdapter) -> None:
        self._adapter = adapter

    @property
    def adapter(self) -> SandboxAdapter:
        return self._adapter

    @asynccontextmanager
    async def managed_sandbox(
        self,
        *,
        run_id: str,
        limits: SandboxLimits | None = None,
        session: AsyncSession | None = None,
        workspace_id: UUID | None = None,
        repository_id: UUID | None = None,
        agent_run_id: UUID | None = None,
    ) -> AsyncIterator[str]:
        """Provision a sandbox and unconditionally destroy it on completion, error, or cancel."""
        resolved_limits = limits or SandboxLimits()
        sandbox_id = await self._adapter.provision(run_id, resolved_limits)
        start = time.monotonic()
        try:
            yield sandbox_id
        finally:
            try:
                await self._adapter.destroy(sandbox_id)
            finally:
                elapsed_seconds = max(1, round(time.monotonic() - start))
                if session is not None and workspace_id is not None:
                    idem_key = f"usage:sandbox:{sandbox_id}"
                    existing = (
                        await session.execute(
                            select(UsageRecord).where(UsageRecord.idempotency_key == idem_key)
                        )
                    ).scalar_one_or_none()
                    if existing is None:
                        session.add(
                            UsageRecord(
                                workspace_id=workspace_id,
                                repository_id=repository_id,
                                agent_run_id=agent_run_id,
                                idempotency_key=idem_key,
                                metric_type=UsageMetricType.SANDBOX_SECONDS.value,
                                provider=(
                                    "mock"
                                    if isinstance(self._adapter, MockSandboxAdapter)
                                    else "docker"
                                ),
                                model=None,
                                quantity=elapsed_seconds,
                            )
                        )
                        await session.flush()
                logger.info(
                    "Completed sandbox session cleanup",
                    extra={
                        "event_name": "sandbox.session_closed",
                        "extra_data": {
                            "sandbox_id": sandbox_id,
                            "run_id": run_id,
                            "duration_seconds": elapsed_seconds,
                        },
                    },
                )

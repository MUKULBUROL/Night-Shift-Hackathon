"""Unit tests for ARQ worker job envelope and noop health job."""

from __future__ import annotations

from uuid import uuid4

import pytest

from apps.worker.main import JobEnvelope, noop_health_job
from packages.domain.db.models import AuditEvent
from tests.conftest import FakeAsyncSession


class _SessionCtx:
    def __init__(self, session: FakeAsyncSession) -> None:
        self._session = session

    async def __aenter__(self) -> FakeAsyncSession:
        return self._session

    async def __aexit__(self, *args: object) -> None:
        return None


@pytest.mark.asyncio
async def test_noop_health_job_records_audit_event() -> None:
    fake_session = FakeAsyncSession()
    ws_id = uuid4()
    envelope = JobEnvelope(
        workspace_id=ws_id,
        request_id="req_worker_01",
        traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        payload={"check": "smoke"},
    )

    result = await noop_health_job(
        {"session_factory": lambda: _SessionCtx(fake_session)},
        envelope.model_dump(mode="json"),
    )

    assert result["status"] == "ok"
    assert fake_session.committed is True
    assert len(fake_session.added) == 1
    audit_row = fake_session.added[0]
    assert isinstance(audit_row, AuditEvent)
    assert audit_row.workspace_id == ws_id
    assert audit_row.action == "worker.noop"
    assert audit_row.request_id == "req_worker_01"

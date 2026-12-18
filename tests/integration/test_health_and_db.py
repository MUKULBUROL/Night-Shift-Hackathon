"""Integration tests for health checks, request correlation, and PostgreSQL/migration readiness."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.deps import get_db
from apps.api.main import create_app
from tests.conftest import (
    FakeAsyncSession,
    is_postgres_reachable,
    make_test_settings,
    override_db_dependency,
)


@pytest.mark.asyncio
async def test_health_endpoint_ok_and_request_id_echoed() -> None:
    settings = make_test_settings()
    app = create_app(settings=settings, health_check_redis=False)
    app.dependency_overrides[get_db] = override_db_dependency(FakeAsyncSession(healthy=True))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/health", headers={"X-Request-Id": "req_custom_01"})

    assert resp.status_code == 200
    assert resp.headers["X-Request-Id"] == "req_custom_01"
    body = resp.json()
    assert body["status"] == "ok"
    assert body["checks"]["database"] == "ok"


@pytest.mark.asyncio
async def test_health_endpoint_returns_503_when_db_fails() -> None:
    settings = make_test_settings()
    app = create_app(settings=settings, health_check_redis=False)
    app.dependency_overrides[get_db] = override_db_dependency(FakeAsyncSession(healthy=False))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/health")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["database"] == "error"


@pytest.mark.asyncio
async def test_live_postgres_connectivity_when_running() -> None:
    settings = make_test_settings()
    if not await is_postgres_reachable(settings.database_url):
        pytest.skip("PostgreSQL is not running locally (Docker/DB stopped)")

    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT 1"))
            assert result.scalar_one() == 1
    finally:
        await engine.dispose()

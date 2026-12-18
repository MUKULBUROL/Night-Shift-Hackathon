"""Liveness and readiness health check endpoint."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from redis.asyncio import from_url as redis_from_url
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import get_app_settings, get_db
from packages.domain.config import Settings
from packages.domain.schemas import HealthResponse

router = APIRouter(tags=["health"])
logger = logging.getLogger(__name__)


@router.get("/health", response_model=HealthResponse)
async def health_check(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> JSONResponse | HealthResponse:
    """Verify API readiness including database connectivity and optional Redis ping."""
    checks: dict[str, str] = {}
    db_ok = False

    try:
        await db.execute(text("SELECT 1"))
        checks["database"] = "ok"
        db_ok = True
    except (SQLAlchemyError, OSError, RuntimeError):
        logger.exception("Health check database query failed")
        checks["database"] = "error"

    redis_check = getattr(request.app.state, "health_check_redis", True)
    if redis_check:
        try:
            client = redis_from_url(settings.redis_url, socket_connect_timeout=1.0)
            try:
                await client.ping()
                checks["redis"] = "ok"
            finally:
                await client.aclose()
        except (RedisError, OSError):
            checks["redis"] = "unavailable"
    else:
        checks["redis"] = "skipped"

    payload = HealthResponse(
        status="ok" if db_ok else "degraded",
        service="codebase-caretaker-api",
        environment=settings.app_env,
        checks=checks,
    )
    if not db_ok:
        return JSONResponse(status_code=503, content=payload.model_dump())
    return payload

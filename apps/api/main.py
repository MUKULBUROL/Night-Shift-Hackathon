"""FastAPI application factory, middleware, and canonical error handlers."""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from apps.api.routes import (
    agent_runs,
    auth,
    findings,
    github,
    health,
    internal,
    remediations,
    repositories,
    scans,
    workspaces,
)
from packages.agent_orchestrator.omega_client import OmegaWorkflowClient
from packages.domain.config import Settings, get_settings
from packages.domain.db.base import create_engine_from_url, create_session_factory
from packages.domain.errors import CaretakerError, ErrorCode
from packages.domain.interfaces import RepositoryProvider
from packages.domain.logging import (
    collect_sensitive_secrets,
    configure_logging,
    request_id_var,
    workspace_id_var,
)
from packages.domain.schemas import ErrorDetail, ErrorEnvelope
from packages.github_integration.client import GitHubRepositoryProvider

logger = logging.getLogger(__name__)
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.-]{4,64}$")


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    retryable: bool = False,
    details: dict | None = None,
) -> JSONResponse:
    req_id = request_id_var.get() or f"req_{uuid4().hex}"
    envelope = ErrorEnvelope(
        error=ErrorDetail(
            code=code,
            message=message,
            retryable=retryable,
            details=details or {},
        ),
        request_id=req_id,
    )
    return JSONResponse(status_code=status_code, content=envelope.model_dump())


def create_app(
    settings: Settings | None = None,
    *,
    health_check_redis: bool = True,
    repository_provider: RepositoryProvider | None = None,
    arq_pool: Any | None = None,
) -> FastAPI:
    """Create and configure the Codebase Caretaker FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(
        service_name="caretaker-api",
        level=resolved_settings.log_level,
        extra_secrets=collect_sensitive_secrets(resolved_settings),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine_from_url(resolved_settings.database_url)
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        logger.info("Control Plane API started", extra={"event_name": "api.startup"})
        try:
            yield
        finally:
            pool = getattr(app.state, "arq_pool", None)
            if pool is not None and getattr(app.state, "owns_arq_pool", False):
                close_fn = getattr(pool, "aclose", None) or getattr(pool, "close", None)
                if close_fn is not None:
                    res = close_fn()
                    if hasattr(res, "__await__"):
                        await res
            await engine.dispose()
            logger.info("Control Plane API stopped", extra={"event_name": "api.shutdown"})

    app = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        docs_url="/api/v1/docs",
        openapi_url="/api/v1/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.health_check_redis = health_check_redis
    app.state.repository_provider = repository_provider or GitHubRepositoryProvider(
        resolved_settings
    )
    app.state.arq_pool = arq_pool
    app.state.owns_arq_pool = False
    app.state.used_state_jtis = set()
    app.state.http_idempotency_cache = {}
    app.state.omega_client = (
        OmegaWorkflowClient(resolved_settings) if resolved_settings.omega_enabled else None
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[resolved_settings.web_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-Id", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def correlation_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming_id = request.headers.get("X-Request-Id", "").strip()
        req_id = incoming_id if _VALID_REQUEST_ID.match(incoming_id) else f"req_{uuid4().hex}"
        req_token = request_id_var.set(req_id)
        ws_token = workspace_id_var.set(None)
        try:
            response = await call_next(request)
            response.headers["X-Request-Id"] = req_id
            return response
        finally:
            request_id_var.reset(req_token)
            workspace_id_var.reset(ws_token)

    @app.exception_handler(CaretakerError)
    async def caretaker_error_handler(_: Request, exc: CaretakerError) -> JSONResponse:
        return _error_response(
            status_code=exc.status_code,
            code=exc.code.value,
            message=exc.message,
            retryable=exc.retryable,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_response(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR.value,
            message="Request validation failed.",
            details={"errors": exc.errors()},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = (
            ErrorCode.NOT_FOUND.value if exc.status_code == 404 else ErrorCode.INTERNAL_ERROR.value
        )
        return _error_response(
            status_code=exc.status_code,
            code=code,
            message=str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled API exception", extra={"event_name": "api.unhandled_error"})
        return _error_response(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR.value,
            message="An unexpected internal error occurred.",
        )

    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(workspaces.router, prefix="/api/v1")
    app.include_router(github.github_router, prefix="/api/v1")
    app.include_router(github.webhook_router, prefix="/api/v1")
    app.include_router(repositories.router, prefix="/api/v1")
    app.include_router(scans.router, prefix="/api/v1")
    app.include_router(findings.router, prefix="/api/v1")
    app.include_router(remediations.router, prefix="/api/v1")
    app.include_router(agent_runs.router, prefix="/api/v1")
    app.include_router(internal.router, prefix="/api/v1")
    return app


app = create_app()

"""FastAPI dependency providers for settings, database sessions, auth, and RBAC."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any
from uuid import UUID

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import Depends, Path, Request
from sqlalchemy.ext.asyncio import AsyncSession

from packages.domain.config import Settings
from packages.domain.enums import WorkspaceRole
from packages.domain.errors import CaretakerError, ErrorCode, UnauthorizedError
from packages.domain.identity import (
    AuthenticatedActor,
    authorize_workspace,
    decode_session_token,
)
from packages.domain.interfaces import RepositoryProvider
from packages.domain.logging import workspace_id_var

SESSION_COOKIE_NAME = "caretaker_session"


def get_app_settings(request: Request) -> Settings:
    """Return Settings attached to application state."""
    return request.app.state.settings  # type: ignore[no-any-return]


def get_repository_provider(request: Request) -> RepositoryProvider:
    """Return RepositoryProvider attached to application state."""
    return request.app.state.repository_provider  # type: ignore[no-any-return]


async def get_arq_pool(request: Request) -> Any:
    """Return configured or lazily connected ARQ Redis pool, failing loudly on unavailability."""
    pool = getattr(request.app.state, "arq_pool", None)
    if pool is not None:
        return pool
    settings: Settings = request.app.state.settings
    try:
        redis_settings = RedisSettings.from_dsn(settings.redis_url)
        redis_settings.conn_timeout = 2
        redis_settings.conn_retries = 0
        pool = await create_pool(redis_settings)
        # Verify Redis is responsive before handing back the pool
        await pool.ping()
    except Exception as exc:
        raise CaretakerError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Task queue (Redis/ARQ) is unavailable.",
            status_code=503,
            retryable=True,
            details={"reason": type(exc).__name__},
        ) from exc
    request.app.state.arq_pool = pool
    request.app.state.owns_arq_pool = True
    return pool


async def enqueue_api_job(
    request: Request,
    function_name: str,
    envelope_payload: dict[str, Any],
) -> str:
    """Dispatch an ARQ job and verify queue acceptance."""
    pool = await get_arq_pool(request)
    try:
        job = await pool.enqueue_job(function_name, envelope_payload)
    except CaretakerError:
        raise
    except Exception as exc:
        raise CaretakerError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Failed to enqueue job to ARQ worker queue.",
            status_code=503,
            retryable=True,
            details={"function_name": function_name, "reason": type(exc).__name__},
        ) from exc
    if job is None:
        raise CaretakerError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Worker queue did not accept the job.",
            status_code=503,
            retryable=True,
            details={"function_name": function_name},
        )
    return str(getattr(job, "job_id", "") or envelope_payload.get("job_id", ""))


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a request-scoped AsyncSession."""
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        yield session


def extract_bearer_or_cookie_token(request: Request) -> str | None:
    """Extract session JWT from Authorization Bearer header or HTTP-only cookie."""
    auth_header = request.headers.get("Authorization")
    if auth_header:
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            return token.strip()
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    return None


async def get_current_actor(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthenticatedActor:
    """Authenticate session token and verify active workspace membership against DB."""
    token = extract_bearer_or_cookie_token(request)
    if not token:
        raise UnauthorizedError("Missing authentication credentials.")

    user_id, workspace_id, _ = decode_session_token(token, settings)
    actor = await authorize_workspace(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        required_role=WorkspaceRole.VIEWER,
    )
    workspace_id_var.set(str(actor.workspace_id))
    return actor


def require_role(required_role: WorkspaceRole) -> Callable[..., AuthenticatedActor]:
    """Dependency enforcing minimum role in the actor's active workspace."""

    async def _dependency(
        actor: Annotated[AuthenticatedActor, Depends(get_current_actor)],
        db: Annotated[AsyncSession, Depends(get_db)],
    ) -> AuthenticatedActor:
        return await authorize_workspace(
            db,
            user_id=actor.user_id,
            workspace_id=actor.workspace_id,
            required_role=required_role,
        )

    return _dependency  # type: ignore[return-value]


def require_workspace_access(required_role: WorkspaceRole) -> Callable[..., AuthenticatedActor]:
    """Dependency enforcing path workspace_id ownership and RBAC role (AT-01)."""

    async def _dependency(
        workspace_id: Annotated[UUID, Path(...)],
        actor: Annotated[AuthenticatedActor, Depends(get_current_actor)],
        db: Annotated[AsyncSession, Depends(get_db)],
    ) -> AuthenticatedActor:
        return await authorize_workspace(
            db,
            user_id=actor.user_id,
            workspace_id=workspace_id,
            required_role=required_role,
        )

    return _dependency  # type: ignore[return-value]

"""Session authentication endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import (
    SESSION_COOKIE_NAME,
    extract_bearer_or_cookie_token,
    get_app_settings,
    get_current_actor,
    get_db,
)
from packages.domain.audit import record_audit_event
from packages.domain.config import Settings
from packages.domain.enums import ActorType
from packages.domain.errors import UnauthorizedError
from packages.domain.identity import (
    AuthenticatedActor,
    authenticate_user,
    decode_session_token,
    issue_session_token,
)
from packages.domain.logging import request_id_var
from packages.domain.schemas import (
    ApiResponse,
    SessionCreateRequest,
    SessionTokenResponse,
    SessionUserInfo,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _actor_to_user_info(actor: AuthenticatedActor) -> SessionUserInfo:
    return SessionUserInfo(
        user_id=actor.user_id,
        email=actor.email,
        display_name=actor.display_name,
        workspace_id=actor.workspace_id,
        workspace_name=actor.workspace_name,
        workspace_slug=actor.workspace_slug,
        role=actor.role,
    )


@router.post("/session", response_model=ApiResponse[SessionTokenResponse])
async def create_session(
    payload: SessionCreateRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[SessionTokenResponse]:
    """Authenticate credentials and issue an HTTP-only cookie + Bearer session token."""
    actor = await authenticate_user(db, email=payload.email, password=payload.password)
    token = issue_session_token(
        user_id=actor.user_id,
        workspace_id=actor.workspace_id,
        role=actor.role,
        settings=settings,
    )
    await record_audit_event(
        db,
        workspace_id=actor.workspace_id,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        action="auth.login",
        target_type="workspace",
        target_id=str(actor.workspace_id),
        metadata={"role": actor.role.value},
    )
    await db.commit()

    ttl_seconds = settings.session_ttl_minutes * 60
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.app_env in {"staging", "prod"},
        max_age=ttl_seconds,
        path="/",
    )
    return ApiResponse(
        data=SessionTokenResponse(
            access_token=token,
            expires_in_seconds=ttl_seconds,
            user=_actor_to_user_info(actor),
        ),
        request_id=request_id_var.get() or "",
    )


@router.get("/session", response_model=ApiResponse[SessionUserInfo])
async def get_session(
    actor: Annotated[AuthenticatedActor, Depends(get_current_actor)],
) -> ApiResponse[SessionUserInfo]:
    """Return the currently authenticated user and active workspace role."""
    return ApiResponse(
        data=_actor_to_user_info(actor),
        request_id=request_id_var.get() or "",
    )


@router.delete("/session", response_model=ApiResponse[dict[str, bool]])
async def delete_session(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[dict[str, bool]]:
    """Sign out and clear the session cookie."""
    token = extract_bearer_or_cookie_token(request)
    if token:
        try:
            user_id, workspace_id, _ = decode_session_token(token, settings)
            await record_audit_event(
                db,
                workspace_id=workspace_id,
                actor_type=ActorType.USER,
                actor_id=str(user_id),
                action="auth.logout",
                target_type="workspace",
                target_id=str(workspace_id),
            )
            await db.commit()
        except (UnauthorizedError, SQLAlchemyError):
            await db.rollback()

    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return ApiResponse(
        data={"signed_out": True},
        request_id=request_id_var.get() or "",
    )

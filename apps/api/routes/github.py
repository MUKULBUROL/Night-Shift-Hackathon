"""GitHub App installation callback, discovery, and HMAC webhook endpoints."""

from __future__ import annotations

import json
import logging
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import (
    enqueue_api_job,
    get_app_settings,
    get_db,
    get_repository_provider,
    require_role,
)
from packages.domain.audit import record_audit_event
from packages.domain.config import Settings
from packages.domain.db.models import GitHubInstallation, Repository, WebhookDelivery, Workspace
from packages.domain.enums import (
    ActorType,
    InstallationStatus,
    WebhookDeliveryStatus,
    WorkspaceRole,
)
from packages.domain.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    UnauthorizedError,
    ValidationDomainError,
)
from packages.domain.identity import AuthenticatedActor
from packages.domain.interfaces import RepositoryProvider
from packages.domain.logging import request_id_var
from packages.domain.repository_service import get_workspace_installation
from packages.domain.schemas import (
    ApiResponse,
    GitHubAvailableRepoItem,
    GitHubInstallationCallbackRequest,
    GitHubInstallationItem,
)
from packages.github_integration.auth import create_installation_state, verify_installation_state
from packages.github_integration.webhooks import (
    compute_payload_hash,
    parse_webhook_event,
    verify_webhook_signature,
)

MAX_WEBHOOK_PAYLOAD_BYTES = 1_048_576  # 1 MB
_SUPPORTED_PR_ACTIONS = frozenset({"opened", "synchronize", "reopened", "closed"})
_STATE_REPLAY_TTL_SECONDS = 900

github_router = APIRouter(prefix="/github", tags=["github"])
webhook_router = APIRouter(prefix="/webhooks", tags=["webhooks"])


async def _claim_state_jti(request: Request, jti: str) -> bool:
    """Record state jti once (Redis SET NX EX when available, bounded memory fallback)."""
    pool = getattr(request.app.state, "arq_pool", None)
    if pool is not None and hasattr(pool, "set"):
        try:
            claimed = await pool.set(
                f"caretaker:install_state:{jti}",
                "1",
                ex=_STATE_REPLAY_TTL_SECONDS,
                nx=True,
            )
            return bool(claimed)
        except (RedisError, OSError, TimeoutError):
            logging.getLogger(__name__).warning(
                "Redis unavailable for state jti replay check; falling back to app state set",
                extra={"event_name": "github.state_jti_redis_fallback"},
            )
    used: set[str] = getattr(request.app.state, "used_state_jtis", set())
    if jti in used:
        return False
    if len(used) >= 10_000:
        used.clear()
    used.add(jti)
    request.app.state.used_state_jtis = used
    return True


@github_router.get("/installations/state", response_model=ApiResponse[dict[str, str]])
async def get_installation_state(
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.ADMIN))],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[dict[str, str]]:
    """Generate a signed short-lived state token for GitHub App installation flow."""
    state = create_installation_state(
        workspace_id=actor.workspace_id,
        user_id=actor.user_id,
        settings=settings,
    )
    return ApiResponse(data={"state": state}, request_id=request_id_var.get() or "")


@github_router.post(
    "/installations/callback",
    response_model=ApiResponse[GitHubInstallationItem],
)
async def installation_callback(
    request: Request,
    payload: GitHubInstallationCallbackRequest,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.ADMIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
) -> ApiResponse[GitHubInstallationItem]:
    """Verify mandatory signed callback state, bind installation to workspace_id, prevent replay."""
    try:
        jti = verify_installation_state(
            payload.state,
            expected_workspace_id=actor.workspace_id,
            expected_user_id=actor.user_id,
            settings=settings,
        )
    except ForbiddenError:
        await record_audit_event(
            db,
            workspace_id=actor.workspace_id,
            actor_type=ActorType.USER,
            actor_id=str(actor.user_id),
            action="github.installation.invalid_state",
            target_type="github_installation",
            target_id=str(payload.installation_id),
        )
        await db.commit()
        raise

    if not await _claim_state_jti(request, jti):
        await record_audit_event(
            db,
            workspace_id=actor.workspace_id,
            actor_type=ActorType.USER,
            actor_id=str(actor.user_id),
            action="github.installation.replayed_state",
            target_type="github_installation",
            target_id=str(payload.installation_id),
        )
        await db.commit()
        raise ForbiddenError("GitHub installation state token has already been used.")

    meta = await provider.get_installation(payload.installation_id)

    existing = (
        await db.execute(
            select(GitHubInstallation).where(
                GitHubInstallation.installation_id == meta.installation_id
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        if existing.workspace_id != actor.workspace_id:
            raise ConflictError("GitHub installation is already bound to another workspace.")
        existing.account_login = meta.account_login
        existing.account_type = meta.account_type
        existing.status = InstallationStatus.ACTIVE.value
        existing.granted_permissions = dict(meta.granted_permissions)
        inst = existing
    else:
        inst = GitHubInstallation(
            workspace_id=actor.workspace_id,
            installation_id=meta.installation_id,
            account_login=meta.account_login,
            account_type=meta.account_type,
            status=InstallationStatus.ACTIVE.value,
            granted_permissions=dict(meta.granted_permissions),
        )
        db.add(inst)
        await db.flush()

    await record_audit_event(
        db,
        workspace_id=actor.workspace_id,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        action="github.installation.connected",
        target_type="github_installation",
        target_id=str(inst.id),
        metadata={
            "github_installation_id": inst.installation_id,
            "account_login": inst.account_login,
        },
    )
    await db.commit()
    await db.refresh(inst)

    return ApiResponse(
        data=GitHubInstallationItem(
            id=inst.id,
            workspace_id=inst.workspace_id,
            installation_id=inst.installation_id,
            account_login=inst.account_login,
            account_type=inst.account_type,
            status=inst.status,
            granted_permissions=inst.granted_permissions,
            created_at=inst.created_at,
            updated_at=inst.updated_at,
        ),
        request_id=request_id_var.get() or "",
    )


@github_router.get(
    "/installations/{installation_uuid}/repositories",
    response_model=ApiResponse[list[GitHubAvailableRepoItem]],
)
async def list_installation_repositories(
    installation_uuid: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.ADMIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
) -> ApiResponse[list[GitHubAvailableRepoItem]]:
    """List repositories authorized on the workspace's GitHub App installation."""
    inst = await get_workspace_installation(
        db,
        workspace_id=actor.workspace_id,
        installation_uuid=installation_uuid,
    )
    available = await provider.list_installation_repositories(inst.installation_id)

    selected_rows = (
        await db.execute(
            select(Repository.github_repo_id).where(
                Repository.workspace_id == actor.workspace_id,
                Repository.selected.is_(True),
            )
        )
    ).scalars().all()
    selected_ids = set(selected_rows)

    items = [
        GitHubAvailableRepoItem(
            github_repo_id=repo.github_repo_id,
            owner=repo.owner,
            name=repo.name,
            default_branch=repo.default_branch,
            private=repo.private,
            primary_language=repo.primary_language,
            already_selected=repo.github_repo_id in selected_ids,
        )
        for repo in available
    ]
    return ApiResponse(data=items, request_id=request_id_var.get() or "")


@webhook_router.post("/github")
async def receive_github_webhook(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> JSONResponse:
    """Verify HMAC signature, deduplicate delivery, validate policy, and dispatch to ARQ."""
    raw_body = await request.body()
    if len(raw_body) > MAX_WEBHOOK_PAYLOAD_BYTES:
        raise ValidationDomainError("Webhook payload exceeds 1 MB limit.")

    signature = request.headers.get("X-Hub-Signature-256")
    webhook_secret = settings.github_webhook_secret.get_secret_value()
    if not verify_webhook_signature(
        raw_body=raw_body,
        signature_header=signature,
        webhook_secret=webhook_secret,
    ):
        raise UnauthorizedError(
            "Invalid GitHub webhook signature.",
            code=ErrorCode.INVALID_WEBHOOK_SIGNATURE,
        )

    delivery_id = request.headers.get("X-GitHub-Delivery", "").strip()
    event_type = request.headers.get("X-GitHub-Event", "").strip() or "unknown"
    if not delivery_id:
        raise ValidationDomainError("Missing X-GitHub-Delivery header.")

    existing_delivery = (
        await db.execute(
            select(WebhookDelivery).where(WebhookDelivery.delivery_id == delivery_id)
        )
    ).scalar_one_or_none()
    if existing_delivery is not None:
        return JSONResponse(
            status_code=200,
            content={"status": "duplicate", "delivery_id": delivery_id},
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationDomainError("Webhook body must be valid JSON.") from exc

    parsed = parse_webhook_event(event_type, payload)
    payload_hash = compute_payload_hash(raw_body)

    if event_type == "installation" and parsed.action in {"deleted", "suspend", "unsuspend"}:
        inst = (
            await db.execute(
                select(GitHubInstallation).where(
                    GitHubInstallation.installation_id == parsed.installation_id
                )
            )
        ).scalar_one_or_none()
        if inst is not None:
            if parsed.action == "deleted":
                inst.status = InstallationStatus.REVOKED.value
            elif parsed.action == "suspend":
                inst.status = InstallationStatus.SUSPENDED.value
            else:
                inst.status = InstallationStatus.ACTIVE.value
            db.add(
                WebhookDelivery(
                    delivery_id=delivery_id,
                    event_type=parsed.event_type,
                    installation_id=parsed.installation_id,
                    repository_id=None,
                    payload_hash=payload_hash,
                    status=WebhookDeliveryStatus.PROCESSED.value,
                )
            )
            await record_audit_event(
                db,
                workspace_id=inst.workspace_id,
                actor_type=ActorType.WEBHOOK,
                actor_id="github",
                action=f"github.installation.{parsed.action}",
                target_type="github_installation",
                target_id=str(inst.installation_id),
                metadata={"delivery_id": delivery_id},
            )
            await db.commit()
            return JSONResponse(
                status_code=200,
                content={
                    "status": f"installation_{parsed.action}",
                    "delivery_id": delivery_id,
                    "installation_id": inst.installation_id,
                },
            )
        db.add(
            WebhookDelivery(
                delivery_id=delivery_id,
                event_type=parsed.event_type,
                installation_id=parsed.installation_id,
                repository_id=None,
                payload_hash=payload_hash,
                status=WebhookDeliveryStatus.IGNORED.value,
            )
        )
        await db.commit()
        return JSONResponse(
            status_code=200,
            content={"status": "ignored_unknown_installation", "delivery_id": delivery_id},
        )

    is_supported_event = (
        parsed.event_type == "pull_request" and parsed.action in _SUPPORTED_PR_ACTIONS
    ) or (parsed.event_type == "push" and bool(parsed.head_sha) and parsed.head_sha != "0" * 40)
    if not is_supported_event:
        db.add(
            WebhookDelivery(
                delivery_id=delivery_id,
                event_type=parsed.event_type,
                installation_id=parsed.installation_id,
                repository_id=None,
                payload_hash=payload_hash,
                status=WebhookDeliveryStatus.IGNORED.value,
            )
        )
        await db.commit()
        return JSONResponse(
            status_code=200,
            content={
                "status": "ignored_unsupported_event",
                "delivery_id": delivery_id,
                "event_type": parsed.event_type,
            },
        )

    repo: Repository | None = None
    if parsed.github_repo_id is not None:
        repo = (
            await db.execute(
                select(Repository).where(
                    Repository.github_repo_id == parsed.github_repo_id,
                    Repository.selected.is_(True),
                )
            )
        ).scalar_one_or_none()

    if repo is None:
        db.add(
            WebhookDelivery(
                delivery_id=delivery_id,
                event_type=parsed.event_type,
                installation_id=parsed.installation_id,
                repository_id=None,
                payload_hash=payload_hash,
                status=WebhookDeliveryStatus.IGNORED.value,
            )
        )
        await db.commit()
        return JSONResponse(
            status_code=200,
            content={"status": "ignored_unselected_repo", "delivery_id": delivery_id},
        )

    inst = (
        await db.execute(
            select(GitHubInstallation).where(GitHubInstallation.id == repo.installation_id)
        )
    ).scalar_one_or_none()
    ws = (
        await db.execute(select(Workspace).where(Workspace.id == repo.workspace_id))
    ).scalar_one_or_none()

    if inst is None or inst.status != InstallationStatus.ACTIVE.value:
        db.add(
            WebhookDelivery(
                delivery_id=delivery_id,
                event_type=parsed.event_type,
                installation_id=parsed.installation_id,
                repository_id=repo.id,
                payload_hash=payload_hash,
                status=WebhookDeliveryStatus.IGNORED.value,
            )
        )
        await db.commit()
        return JSONResponse(
            status_code=200,
            content={"status": "ignored_inactive_installation", "delivery_id": delivery_id},
        )

    if settings.global_kill_switch or (ws is not None and ws.kill_switch_active):
        db.add(
            WebhookDelivery(
                delivery_id=delivery_id,
                event_type=parsed.event_type,
                installation_id=parsed.installation_id,
                repository_id=repo.id,
                payload_hash=payload_hash,
                status=WebhookDeliveryStatus.IGNORED.value,
            )
        )
        await record_audit_event(
            db,
            workspace_id=repo.workspace_id,
            actor_type=ActorType.WEBHOOK,
            actor_id="github",
            action="webhook.ignored_kill_switch",
            target_type="repository",
            target_id=str(repo.id),
            metadata={"delivery_id": delivery_id},
        )
        await db.commit()
        return JSONResponse(
            status_code=200,
            content={"status": "ignored_kill_switch", "delivery_id": delivery_id},
        )

    delivery = WebhookDelivery(
        delivery_id=delivery_id,
        event_type=parsed.event_type,
        installation_id=parsed.installation_id,
        repository_id=repo.id,
        payload_hash=payload_hash,
        status=WebhookDeliveryStatus.IGNORED.value,
    )
    db.add(delivery)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        return JSONResponse(
            status_code=200,
            content={"status": "duplicate", "delivery_id": delivery_id},
        )

    job_id = uuid4().hex
    envelope_payload = {
        "job_id": job_id,
        "workspace_id": str(repo.workspace_id),
        "request_id": request_id_var.get() or f"req_{uuid4().hex}",
        "traceparent": None,
        "payload": {
            "delivery_id": delivery_id,
            "event_type": parsed.event_type,
            "action": parsed.action,
            "repository_id": str(repo.id),
            "pr_number": parsed.pr_number,
            "commit_sha": parsed.head_sha,
            "merged": parsed.pr_merged,
        },
    }
    try:
        enqueued_job_id = await enqueue_api_job(
            request, "github_webhook_event_job", envelope_payload
        )
    except Exception:
        # Roll back RECEIVED delivery so GitHub retries with the same X-GitHub-Delivery
        # are accepted once the worker queue recovers.
        await db.rollback()
        raise

    delivery.status = WebhookDeliveryStatus.PROCESSED.value
    await record_audit_event(
        db,
        workspace_id=repo.workspace_id,
        actor_type=ActorType.WEBHOOK,
        actor_id="github",
        action=f"webhook.{parsed.event_type}",
        target_type="repository",
        target_id=str(repo.id),
        metadata={
            "delivery_id": delivery_id,
            "action": parsed.action,
            "job_id": enqueued_job_id,
        },
    )
    await db.commit()

    return JSONResponse(
        status_code=202,
        content={
            "status": "enqueued",
            "job_id": enqueued_job_id,
            "delivery_id": delivery_id,
            "event_type": parsed.event_type,
            "repository_id": str(repo.id),
        },
    )

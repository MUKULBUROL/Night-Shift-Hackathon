"""Workspace-scoped repository onboarding, inspection, safe file access, and settings."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import (
    enqueue_api_job,
    get_app_settings,
    get_db,
    get_repository_provider,
    require_role,
)
from apps.api.idempotency import get_idempotent_response, store_idempotent_response
from apps.api.routes.scans import to_scan_run_item
from packages.domain.config import Settings
from packages.domain.db.models import GitHubInstallation, Repository
from packages.domain.enums import (
    ActorType,
    FindingCategory,
    FindingStatus,
    InstallationStatus,
    ScanTriggerType,
    Severity,
    WorkspaceRole,
)
from packages.domain.errors import NotFoundError, PolicyBlockedError
from packages.domain.identity import AuthenticatedActor
from packages.domain.interfaces import RepositoryProvider
from packages.domain.logging import request_id_var
from packages.domain.recon_service import (
    get_persisted_repository_profile,
    list_repository_scans,
    run_repository_reconnaissance,
)
from packages.domain.repository_service import (
    get_repository_settings_bundle,
    get_workspace_installation,
    get_workspace_repository,
    select_and_register_repository,
    update_repository_settings_bundle,
)
from packages.domain.scan_service import (
    enqueue_scan_run,
    list_repository_findings,
)
from packages.domain.schemas import (
    ApiResponse,
    FindingItem,
    PaginatedResponse,
    PaginationMeta,
    RepositoryFileContent,
    RepositoryItem,
    RepositoryProfileGenerateRequest,
    RepositoryProfileResponse,
    RepositorySelectRequest,
    RepositorySettingsResponse,
    RepositorySettingsUpdateRequest,
    ScanCreateRequest,
    ScanEnqueueResponse,
    ScanRunItem,
)
from packages.github_integration.safety import ensure_safe_readable_path

router = APIRouter(prefix="/repositories", tags=["repositories"])


def _to_repo_item(
    repo: Repository,
    *,
    head_commit_sha: str | None = None,
    head_commit_message: str | None = None,
) -> RepositoryItem:
    return RepositoryItem(
        id=repo.id,
        workspace_id=repo.workspace_id,
        installation_id=repo.installation_id,
        github_repo_id=repo.github_repo_id,
        owner=repo.owner,
        name=repo.name,
        default_branch=repo.default_branch,
        primary_language=repo.primary_language,
        selected=repo.selected,
        onboarding_completed=repo.onboarding_completed,
        head_commit_sha=head_commit_sha,
        head_commit_message=head_commit_message,
        created_at=repo.created_at,
        updated_at=repo.updated_at,
    )


@router.get("", response_model=ApiResponse[list[RepositoryItem]])
async def list_repositories(
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[list[RepositoryItem]]:
    """List selected repositories belonging to the active workspace."""
    rows = (
        await db.execute(
            select(Repository)
            .where(Repository.workspace_id == actor.workspace_id, Repository.selected.is_(True))
            .order_by(Repository.created_at.desc())
        )
    ).scalars().all()
    return ApiResponse(
        data=[_to_repo_item(r) for r in rows],
        request_id=request_id_var.get() or "",
    )


@router.post("", status_code=201, response_model=ApiResponse[RepositoryItem])
async def select_repository(
    payload: RepositorySelectRequest,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.ADMIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
) -> ApiResponse[RepositoryItem]:
    """Explicitly authorize and onboard one repository from a workspace installation."""
    inst = await get_workspace_installation(
        db,
        workspace_id=actor.workspace_id,
        installation_uuid=payload.installation_id,
    )
    meta = await provider.get_repository(inst.installation_id, payload.github_repo_id)
    repo = await select_and_register_repository(
        db,
        workspace_id=actor.workspace_id,
        actor_user_id=actor.user_id,
        installation=inst,
        repo_meta=meta,
        confirm_llm_data_consent=payload.confirm_llm_data_consent,
    )
    return ApiResponse(
        data=_to_repo_item(repo, head_commit_sha=meta.head_commit_sha),
        request_id=request_id_var.get() or "",
    )


async def _get_repo_and_installation(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
) -> tuple[Repository, GitHubInstallation]:
    repo = await get_workspace_repository(
        db, workspace_id=workspace_id, repository_id=repository_id
    )
    inst = (
        await db.execute(
            select(GitHubInstallation).where(
                GitHubInstallation.id == repo.installation_id,
                GitHubInstallation.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if inst is None:
        raise NotFoundError("GitHub installation not found.")
    if inst.status != InstallationStatus.ACTIVE.value:
        raise PolicyBlockedError(
            "GitHub installation is suspended or revoked.",
            details={"installation_id": inst.installation_id, "status": inst.status},
        )
    return repo, inst


@router.get("/{repository_id}", response_model=ApiResponse[RepositoryItem])
async def get_repository(
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    include_head: Annotated[bool, Query()] = True,
) -> ApiResponse[RepositoryItem]:
    """Inspect a connected workspace repository including default branch and head commit."""
    head_sha: str | None = None
    head_msg: str | None = None
    if include_head:
        repo, inst = await _get_repo_and_installation(
            db, workspace_id=actor.workspace_id, repository_id=repository_id
        )
        head_sha = await provider.get_branch_head_sha(
            inst.installation_id,
            repo.github_repo_id,
            repo.owner,
            repo.name,
            repo.default_branch,
        )
        commit_meta = await provider.get_commit(
            inst.installation_id,
            repo.github_repo_id,
            repo.owner,
            repo.name,
            head_sha,
        )
        head_msg = commit_meta.message
    else:
        repo = await get_workspace_repository(
            db, workspace_id=actor.workspace_id, repository_id=repository_id
        )

    return ApiResponse(
        data=_to_repo_item(repo, head_commit_sha=head_sha, head_commit_message=head_msg),
        request_id=request_id_var.get() or "",
    )


@router.get("/{repository_id}/tree", response_model=ApiResponse[dict[str, object]])
async def get_repository_tree(
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    commit_sha: Annotated[str | None, Query(pattern=r"^[0-9a-f]{40}$")] = None,
) -> ApiResponse[dict[str, object]]:
    """List safe non-secret file paths for a connected repository at a pinned commit."""
    repo, inst = await _get_repo_and_installation(
        db, workspace_id=actor.workspace_id, repository_id=repository_id
    )
    target_sha = commit_sha or await provider.get_branch_head_sha(
        inst.installation_id,
        repo.github_repo_id,
        repo.owner,
        repo.name,
        repo.default_branch,
    )
    paths = await provider.list_tree(
        inst.installation_id, repo.github_repo_id, repo.owner, repo.name, target_sha
    )
    return ApiResponse(
        data={"commit_sha": target_sha, "paths": paths},
        request_id=request_id_var.get() or "",
    )


@router.get("/{repository_id}/files", response_model=ApiResponse[RepositoryFileContent])
async def read_repository_file(
    repository_id: UUID,
    path: Annotated[str, Query(min_length=1, max_length=500)],
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    commit_sha: Annotated[str | None, Query(pattern=r"^[0-9a-f]{40}$")] = None,
) -> ApiResponse[RepositoryFileContent]:
    """Safely read one repository file via permitted GitHub APIs."""
    safe_path = ensure_safe_readable_path(path)
    repo, inst = await _get_repo_and_installation(
        db, workspace_id=actor.workspace_id, repository_id=repository_id
    )
    target_sha = commit_sha or await provider.get_branch_head_sha(
        inst.installation_id,
        repo.github_repo_id,
        repo.owner,
        repo.name,
        repo.default_branch,
    )
    content = await provider.read_file(
        inst.installation_id,
        repo.github_repo_id,
        repo.owner,
        repo.name,
        safe_path,
        target_sha,
    )
    return ApiResponse(
        data=RepositoryFileContent(
            path=safe_path,
            commit_sha=target_sha,
            content=content,
            size_bytes=len(content.encode("utf-8")),
        ),
        request_id=request_id_var.get() or "",
    )


@router.get(
    "/{repository_id}/settings",
    response_model=ApiResponse[RepositorySettingsResponse],
)
async def get_repository_settings(
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[RepositorySettingsResponse]:
    """Read repository settings, autonomy policy, and exclusion rules."""
    bundle = await get_repository_settings_bundle(
        db, workspace_id=actor.workspace_id, repository_id=repository_id
    )
    return ApiResponse(data=bundle, request_id=request_id_var.get() or "")


@router.patch(
    "/{repository_id}/settings",
    response_model=ApiResponse[RepositorySettingsResponse],
)
async def update_repository_settings(
    repository_id: UUID,
    payload: RepositorySettingsUpdateRequest,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.ADMIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[RepositorySettingsResponse]:
    """Update repository settings, autonomy policy, and exclusions with optimistic locking."""
    bundle = await update_repository_settings_bundle(
        db,
        workspace_id=actor.workspace_id,
        actor_user_id=actor.user_id,
        repository_id=repository_id,
        payload=payload,
    )
    return ApiResponse(data=bundle, request_id=request_id_var.get() or "")


@router.post(
    "/{repository_id}/profile",
    response_model=ApiResponse[RepositoryProfileResponse],
)
async def generate_repository_profile(
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.MEMBER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: Annotated[
        RepositoryProfileGenerateRequest,
        Body(default_factory=RepositoryProfileGenerateRequest),
    ],
) -> ApiResponse[RepositoryProfileResponse]:
    """Run read-only repository reconnaissance and persist RepoProfile without raw code."""
    profile_res = await run_repository_reconnaissance(
        db,
        workspace_id=actor.workspace_id,
        repository_id=repository_id,
        provider=provider,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        commit_sha=payload.commit_sha,
        branch=payload.branch,
        trigger_type=ScanTriggerType.MANUAL,
        force_refresh=payload.force_refresh,
        apply_recommended_exclusions=payload.apply_recommended_exclusions,
        global_kill_switch=settings.global_kill_switch,
    )
    return ApiResponse(data=profile_res, request_id=request_id_var.get() or "")


@router.get(
    "/{repository_id}/profile",
    response_model=ApiResponse[RepositoryProfileResponse],
)
async def get_repository_profile(
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[RepositoryProfileResponse]:
    """Read persisted repository reconnaissance profile from repository_settings."""
    profile_res = await get_persisted_repository_profile(
        db,
        workspace_id=actor.workspace_id,
        repository_id=repository_id,
    )
    return ApiResponse(data=profile_res, request_id=request_id_var.get() or "")


@router.get(
    "/{repository_id}/scans",
    response_model=PaginatedResponse[ScanRunItem],
)
async def list_repo_scans(
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> PaginatedResponse[ScanRunItem]:
    """List persisted scan runs for a workspace-scoped repository."""
    rows, total_estimate = await list_repository_scans(
        db,
        workspace_id=actor.workspace_id,
        repository_id=repository_id,
        limit=limit,
    )
    return PaginatedResponse(
        data=[to_scan_run_item(row) for row in rows],
        pagination=PaginationMeta(limit=limit, total_estimate=total_estimate),
        request_id=request_id_var.get() or "",
    )


@router.post(
    "/{repository_id}/scans",
    status_code=202,
    response_model=ApiResponse[ScanEnqueueResponse],
)
async def create_repository_scan(
    request: Request,
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.MEMBER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: Annotated[ScanCreateRequest, Body(default_factory=ScanCreateRequest)],
) -> ApiResponse[ScanEnqueueResponse]:
    """Create a durable ScanRun and dispatch an analysis job to the ARQ worker."""
    body_fp = hashlib.sha256(
        json.dumps(
            {
                "repo_id": str(repository_id),
                "commit_sha": payload.commit_sha,
                "branch": payload.branch,
                "scan_profile": payload.scan_profile,
                "force_refresh": payload.force_refresh,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    cached = await get_idempotent_response(
        request,
        workspace_id=actor.workspace_id,
        route_key=f"scan:{repository_id}",
        body_fingerprint=body_fp,
    )
    if cached is not None:
        return ApiResponse(
            data=ScanEnqueueResponse.model_validate(cached),
            request_id=request_id_var.get() or "",
        )

    scan_run, agent_run, should_dispatch = await enqueue_scan_run(
        db,
        workspace_id=actor.workspace_id,
        repository_id=repository_id,
        provider=provider,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        commit_sha=payload.commit_sha,
        branch=payload.branch,
        scan_profile=payload.scan_profile,
        trigger_type=ScanTriggerType.MANUAL,
        force_refresh=payload.force_refresh,
        global_kill_switch=settings.global_kill_switch,
    )
    if should_dispatch:
        job_id = uuid4().hex
        envelope_payload = {
            "job_id": job_id,
            "workspace_id": str(actor.workspace_id),
            "request_id": request_id_var.get() or f"req_{uuid4().hex}",
            "traceparent": None,
            "payload": {
                "repository_id": str(repository_id),
                "scan_id": str(scan_run.id),
                "agent_run_id": str(agent_run.id),
                "commit_sha": scan_run.commit_sha,
            },
        }
        try:
            await enqueue_api_job(request, "run_repository_scan_job", envelope_payload)
        except Exception:
            await db.rollback()
            raise

    await db.commit()
    resp_data = ScanEnqueueResponse(
        scan_id=scan_run.id,
        agent_run_id=agent_run.id,
        commit_sha=scan_run.commit_sha,
        trigger_type=scan_run.trigger_type,
        status=scan_run.status,
    )
    await store_idempotent_response(
        request,
        workspace_id=actor.workspace_id,
        route_key=f"scan:{repository_id}",
        body_fingerprint=body_fp,
        response_payload=resp_data.model_dump(mode="json"),
    )
    return ApiResponse(
        data=resp_data,
        request_id=request_id_var.get() or "",
    )


@router.get(
    "/{repository_id}/findings",
    response_model=PaginatedResponse[FindingItem],
)
async def list_repo_findings(
    repository_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    severity: Annotated[Severity | None, Query()] = None,
    category: Annotated[FindingCategory | None, Query()] = None,
    status: Annotated[FindingStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[FindingItem]:
    """List latest prioritized findings for a connected repository."""
    items, total = await list_repository_findings(
        db,
        workspace_id=actor.workspace_id,
        repository_id=repository_id,
        severity=severity.value if severity else None,
        category=category.value if category else None,
        status=status.value if status else None,
        limit=limit,
        offset=offset,
    )
    next_cursor = str(offset + limit) if (offset + len(items)) < total else None
    return PaginatedResponse(
        data=items,
        pagination=PaginationMeta(
            cursor=str(offset) if offset else None,
            next_cursor=next_cursor,
            limit=limit,
            total_estimate=total,
        ),
        request_id=request_id_var.get() or "",
    )

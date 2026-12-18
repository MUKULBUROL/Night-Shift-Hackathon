"""Workspace-scoped Finding detail, status triage, and remediation request endpoints (M8-02)."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, Request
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
from packages.domain.audit import record_audit_event
from packages.domain.config import Settings
from packages.domain.db.models import Finding, FindingOccurrence, Remediation, Repository
from packages.domain.enums import ActorType, WorkspaceRole
from packages.domain.errors import NotFoundError
from packages.domain.identity import AuthenticatedActor
from packages.domain.interfaces import RepositoryProvider
from packages.domain.logging import request_id_var
from packages.domain.scan_service import _to_finding_item
from packages.domain.schemas import (
    ApiResponse,
    FindingDetailResponse,
    FindingOccurrenceItem,
    FindingPatchRequest,
    RemediationCreateRequest,
    RemediationEnqueueResponse,
)
from packages.remediation.service import request_remediation

router = APIRouter(prefix="/findings", tags=["findings"])


async def _get_workspace_finding(
    db: AsyncSession, *, workspace_id: UUID, finding_id: UUID
) -> Finding:
    finding = (
        await db.execute(
            select(Finding).where(Finding.id == finding_id, Finding.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if finding is None:
        raise NotFoundError("Finding not found in workspace.")
    return finding


@router.get("/{finding_id}", response_model=ApiResponse[FindingDetailResponse])
async def get_finding_detail(
    finding_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[FindingDetailResponse]:
    """Get workspace-scoped finding detail, priority breakdown, occurrences, and remediations."""
    finding = await _get_workspace_finding(
        db, workspace_id=actor.workspace_id, finding_id=finding_id
    )
    occs = list(
        (
            await db.execute(
                select(FindingOccurrence)
                .where(FindingOccurrence.finding_id == finding.id)
                .order_by(FindingOccurrence.created_at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    rems = list(
        (
            await db.execute(
                select(Remediation.id)
                .where(Remediation.finding_id == finding.id)
                .order_by(Remediation.created_at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    base_item = _to_finding_item(finding, occs[0] if occs else None)
    detail = FindingDetailResponse(
        **base_item.model_dump(),
        occurrences=[
            FindingOccurrenceItem(
                id=o.id,
                scan_run_id=o.scan_run_id,
                file_path=o.file_path,
                start_line=o.start_line,
                end_line=o.end_line,
                evidence_json=o.evidence_json,
                created_at=o.created_at,
            )
            for o in occs
        ],
        remediation_ids=rems,
    )
    return ApiResponse(data=detail, request_id=request_id_var.get() or "")


@router.patch("/{finding_id}", response_model=ApiResponse[FindingDetailResponse])
async def update_finding_status(
    finding_id: UUID,
    payload: FindingPatchRequest,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.MEMBER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[FindingDetailResponse]:
    """Update finding triage status (OPEN, ACCEPTED, EXCLUDED, FALSE_POSITIVE, FIXED)."""
    finding = await _get_workspace_finding(
        db, workspace_id=actor.workspace_id, finding_id=finding_id
    )
    prev_status = finding.status
    finding.status = payload.status.value
    await record_audit_event(
        db,
        workspace_id=actor.workspace_id,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        action="finding.status_updated",
        target_type="finding",
        target_id=str(finding.id),
        metadata={"previous_status": prev_status, "new_status": finding.status},
    )
    await db.commit()
    await db.refresh(finding)
    return await get_finding_detail(finding_id=finding.id, actor=actor, db=db)


@router.post(
    "/{finding_id}/remediations",
    status_code=202,
    response_model=ApiResponse[RemediationEnqueueResponse],
)
async def create_finding_remediation(
    request: Request,
    finding_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.MEMBER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: Annotated[RemediationCreateRequest, Body(default_factory=RemediationCreateRequest)],
) -> ApiResponse[RemediationEnqueueResponse]:
    """Request supervised remediation for an eligible finding (supports Idempotency-Key)."""
    body_fp = hashlib.sha256(
        json.dumps({"finding_id": str(finding_id), "sha": payload.source_commit_sha}).encode()
    ).hexdigest()
    cached = await get_idempotent_response(
        request,
        workspace_id=actor.workspace_id,
        route_key=f"remediation:{finding_id}",
        body_fingerprint=body_fp,
    )
    if cached is not None:
        return ApiResponse(
            data=RemediationEnqueueResponse.model_validate(cached),
            request_id=request_id_var.get() or "",
        )

    finding = await _get_workspace_finding(
        db, workspace_id=actor.workspace_id, finding_id=finding_id
    )
    repo = (
        await db.execute(
            select(Repository).where(
                Repository.id == finding.repository_id,
                Repository.workspace_id == actor.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if repo is None:
        raise NotFoundError("Repository not found in workspace.")

    source_sha = payload.source_commit_sha
    if not source_sha:
        from packages.domain.db.models import GitHubInstallation

        inst = (
            await db.execute(
                select(GitHubInstallation).where(GitHubInstallation.id == repo.installation_id)
            )
        ).scalar_one()
        source_sha = await provider.get_branch_head_sha(
            inst.installation_id, repo.github_repo_id, repo.owner, repo.name, repo.default_branch
        )

    remediation, agent_run = await request_remediation(
        db,
        workspace_id=actor.workspace_id,
        finding_id=finding.id,
        source_commit_sha=source_sha,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        global_kill_switch=settings.global_kill_switch,
    )

    envelope = {
        "job_id": uuid4().hex,
        "workspace_id": str(actor.workspace_id),
        "request_id": request_id_var.get() or f"req_{uuid4().hex}",
        "traceparent": None,
        "payload": {
            "remediation_id": str(remediation.id),
            "agent_run_id": str(agent_run.id),
            "repository_id": str(repo.id),
        },
    }
    try:
        await enqueue_api_job(request, "run_remediation_job", envelope)
    except Exception:
        await db.rollback()
        raise

    await db.commit()
    resp_data = RemediationEnqueueResponse(
        remediation_id=remediation.id,
        agent_run_id=agent_run.id,
        status=remediation.status,
    )
    await store_idempotent_response(
        request,
        workspace_id=actor.workspace_id,
        route_key=f"remediation:{finding_id}",
        body_fingerprint=body_fp,
        response_payload=resp_data.model_dump(mode="json"),
    )
    return ApiResponse(data=resp_data, request_id=request_id_var.get() or "")

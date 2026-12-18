"""Workspace-scoped scan status and prioritized findings endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import get_db, require_role
from packages.domain.db.models import ScanRun
from packages.domain.enums import FindingCategory, FindingStatus, Severity, WorkspaceRole
from packages.domain.identity import AuthenticatedActor
from packages.domain.logging import request_id_var
from packages.domain.prioritization import PriorityBand
from packages.domain.recon_service import get_workspace_scan_run
from packages.domain.scan_service import list_scan_findings, to_scan_detail_response
from packages.domain.schemas import (
    ApiResponse,
    FindingItem,
    PaginatedResponse,
    PaginationMeta,
    ScanDetailResponse,
    ScanRunItem,
)

router = APIRouter(prefix="/scans", tags=["scans"])


def to_scan_run_item(scan: ScanRun) -> ScanRunItem:
    """Convert a ScanRun ORM row into an API ScanRunItem schema."""
    return ScanRunItem(
        id=scan.id,
        workspace_id=scan.workspace_id,
        repository_id=scan.repository_id,
        commit_sha=scan.commit_sha,
        base_commit_sha=scan.base_commit_sha,
        pr_number=scan.pr_number,
        scan_profile=scan.scan_profile,
        exclusion_hash=scan.exclusion_hash,
        trigger_type=scan.trigger_type,
        status=scan.status,
        health_summary=scan.health_summary,
        artifact_ref=scan.artifact_ref,
        error_code=scan.error_code,
        error_message=scan.error_message,
        started_at=scan.started_at,
        finished_at=scan.finished_at,
        created_at=scan.created_at,
    )


@router.get("/{scan_id}", response_model=ApiResponse[ScanDetailResponse])
async def get_scan_run(
    scan_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[ScanDetailResponse]:
    """Get workspace-scoped scan status, analyzer outcomes, coverage, and enrichment summary."""
    scan = await get_workspace_scan_run(
        db,
        workspace_id=actor.workspace_id,
        scan_id=scan_id,
    )
    return ApiResponse(
        data=to_scan_detail_response(scan),
        request_id=request_id_var.get() or "",
    )


@router.get("/{scan_id}/findings", response_model=PaginatedResponse[FindingItem])
async def get_scan_findings(
    scan_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    severity: Annotated[Severity | None, Query()] = None,
    category: Annotated[FindingCategory | None, Query()] = None,
    priority_band: Annotated[PriorityBand | None, Query()] = None,
    min_priority: Annotated[float | None, Query(ge=0.0, le=100.0)] = None,
    status: Annotated[FindingStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[FindingItem]:
    """List deterministically ordered findings discovered during a specific scan run."""
    items, total = await list_scan_findings(
        db,
        workspace_id=actor.workspace_id,
        scan_id=scan_id,
        severity=severity.value if severity else None,
        category=category.value if category else None,
        priority_band=priority_band,
        min_priority=min_priority,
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

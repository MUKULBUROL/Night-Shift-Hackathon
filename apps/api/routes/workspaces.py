"""Workspace overview, kill switch, and audit trail endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import get_db, require_role, require_workspace_access
from packages.domain.audit import record_audit_event
from packages.domain.db.models import AgentRun, AuditEvent, Remediation, Workspace
from packages.domain.enums import ActorType, AgentRunStatus, WorkspaceRole
from packages.domain.errors import NotFoundError
from packages.domain.identity import AuthenticatedActor
from packages.domain.logging import request_id_var
from packages.domain.night_shift import generate_morning_report
from packages.domain.schemas import (
    ApiResponse,
    AuditEventItem,
    KillSwitchRequest,
    PaginatedResponse,
    PaginationMeta,
    WorkspaceOverview,
)

router = APIRouter(tags=["workspaces"])


@router.get(
    "/workspaces/{workspace_id}",
    response_model=ApiResponse[WorkspaceOverview],
)
async def get_workspace(
    workspace_id: UUID,
    actor: Annotated[
        AuthenticatedActor,
        Depends(require_workspace_access(WorkspaceRole.VIEWER)),
    ],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[WorkspaceOverview]:
    """Get workspace overview (enforces server-side workspace membership)."""
    workspace = (
        await db.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    if workspace is None:
        raise NotFoundError("Workspace not found.")

    return ApiResponse(
        data=WorkspaceOverview(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            plan=workspace.plan,
            llm_consent_granted=workspace.llm_consent_granted,
            kill_switch_active=workspace.kill_switch_active,
            role=actor.role,
            created_at=workspace.created_at,
        ),
        request_id=request_id_var.get() or "",
    )


@router.post(
    "/workspaces/{workspace_id}/kill-switch",
    response_model=ApiResponse[WorkspaceOverview],
)
async def toggle_kill_switch(
    request: Request,
    workspace_id: UUID,
    payload: KillSwitchRequest,
    actor: Annotated[
        AuthenticatedActor,
        Depends(require_workspace_access(WorkspaceRole.ADMIN)),
    ],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[WorkspaceOverview]:
    """Activate or deactivate the workspace emergency kill switch."""
    workspace = (
        await db.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    if workspace is None:
        raise NotFoundError("Workspace not found.")

    workspace.kill_switch_active = payload.active
    if payload.active:
        now = datetime.now(UTC)
        terminal = {
            AgentRunStatus.COMPLETED.value,
            AgentRunStatus.FAILED.value,
            AgentRunStatus.CANCELLED.value,
        }
        active_runs = list(
            (
                await db.execute(
                    select(AgentRun).where(
                        AgentRun.workspace_id == workspace.id,
                        AgentRun.status.notin_(terminal),
                    )
                )
            ).scalars().all()
        )
        omega_client = getattr(request.app.state, "omega_client", None)
        for run in active_runs:
            run.status = AgentRunStatus.CANCELLED.value
            run.current_step_label = "cancelled_kill_switch"
            run.finished_at = now
            if omega_client is not None and run.omega_run_id:
                await omega_client.cancel_run(run.omega_run_id, thread_id=run.omega_thread_id)
        active_rems = list(
            (
                await db.execute(
                    select(Remediation).where(
                        Remediation.workspace_id == workspace.id,
                        Remediation.status.notin_(terminal),
                    )
                )
            ).scalars().all()
        )
        for rem in active_rems:
            rem.status = AgentRunStatus.CANCELLED.value

    await record_audit_event(
        db,
        workspace_id=workspace.id,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        action="kill_switch.activated" if payload.active else "kill_switch.deactivated",
        target_type="workspace",
        target_id=str(workspace.id),
        metadata={"reason": payload.reason} if payload.reason else {},
    )
    await db.commit()
    await db.refresh(workspace)

    return ApiResponse(
        data=WorkspaceOverview(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            plan=workspace.plan,
            llm_consent_granted=workspace.llm_consent_granted,
            kill_switch_active=workspace.kill_switch_active,
            role=actor.role,
            created_at=workspace.created_at,
        ),
        request_id=request_id_var.get() or "",
    )


@router.get("/audit-events", response_model=PaginatedResponse[AuditEventItem])
async def list_audit_events(
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.ADMIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    action: Annotated[str | None, Query(max_length=100)] = None,
) -> PaginatedResponse[AuditEventItem]:
    """Query workspace-scoped audit trail (ADMIN only)."""
    base_filter = [AuditEvent.workspace_id == actor.workspace_id]
    if action:
        base_filter.append(AuditEvent.action == action)

    total_estimate = (
        await db.execute(select(func.count()).select_from(AuditEvent).where(*base_filter))
    ).scalar_one()

    rows = (
        await db.execute(
            select(AuditEvent)
            .where(*base_filter)
            .order_by(AuditEvent.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()

    items = [
        AuditEventItem(
            id=row.id,
            workspace_id=row.workspace_id,
            actor_type=row.actor_type,
            actor_id=row.actor_id,
            action=row.action,
            target_type=row.target_type,
            target_id=row.target_id,
            request_id=row.request_id,
            metadata=row.metadata_json,
            created_at=row.created_at,
        )
        for row in rows
    ]

    return PaginatedResponse(
        data=items,
        pagination=PaginationMeta(limit=limit, total_estimate=int(total_estimate)),
        request_id=request_id_var.get() or "",
    )


@router.get("/workspaces/{workspace_id}/morning-report")
async def get_workspace_morning_report(
    workspace_id: UUID,
    actor: Annotated[
        AuthenticatedActor,
        Depends(require_workspace_access(WorkspaceRole.VIEWER)),
    ],
    db: Annotated[AsyncSession, Depends(get_db)],
    window_hours: Annotated[int, Query(ge=1, le=168)] = 24,
) -> ApiResponse[dict[str, object]]:
    """Generate structured and Markdown Morning Report for Night Shift runs."""
    _ = actor
    report = await generate_morning_report(
        db, workspace_id=workspace_id, window_hours=window_hours
    )
    return ApiResponse(
        data={
            "workspace_id": str(report.workspace_id),
            "window_hours": report.window_hours,
            "generated_at": report.generated_at.isoformat(),
            "scans_completed": report.scans_completed,
            "scans_failed": report.scans_failed,
            "findings_open": report.findings_open,
            "findings_fixed": report.findings_fixed,
            "remediations_completed": report.remediations_completed,
            "remediations_needs_review": report.remediations_needs_review,
            "remediations_failed": report.remediations_failed,
            "prs_awaiting_review": report.prs_awaiting_review,
            "markdown_summary": report.markdown_summary,
        },
        request_id=request_id_var.get() or "",
    )

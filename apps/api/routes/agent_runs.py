"""Workspace-scoped AgentRun listing, cancellation, and HITL approval endpoints (M8-02)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import enqueue_api_job, get_db, require_role
from packages.domain.audit import record_audit_event
from packages.domain.db.models import AgentRun, Remediation, RemediationPlan
from packages.domain.enums import ActorType, AgentRunStatus, WorkspaceRole
from packages.domain.errors import NotFoundError, ValidationDomainError
from packages.domain.identity import AuthenticatedActor
from packages.domain.logging import request_id_var
from packages.domain.schemas import (
    AgentRunActionResponse,
    AgentRunApproveRequest,
    AgentRunItem,
    ApiResponse,
)

router = APIRouter(prefix="/agent-runs", tags=["agent-runs"])

_TERMINAL_RUN_STATUSES = frozenset(
    {
        AgentRunStatus.COMPLETED.value,
        AgentRunStatus.FAILED.value,
        AgentRunStatus.CANCELLED.value,
    }
)


@router.get("", response_model=ApiResponse[list[AgentRunItem]])
async def list_agent_runs(
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> ApiResponse[list[AgentRunItem]]:
    """List recent workspace-scoped AgentRuns."""
    rows = list(
        (
            await db.execute(
                select(AgentRun)
                .where(AgentRun.workspace_id == actor.workspace_id)
                .order_by(AgentRun.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        data=[
            AgentRunItem(
                id=r.id,
                workspace_id=r.workspace_id,
                repository_id=r.repository_id,
                scan_run_id=r.scan_run_id,
                status=r.status,
                current_step_label=r.current_step_label,
                omega_thread_id=r.omega_thread_id,
                omega_run_id=r.omega_run_id,
                error_code=r.error_code,
                error_message=r.error_message,
                started_at=r.started_at,
                finished_at=r.finished_at,
                created_at=r.created_at,
            )
            for r in rows
        ],
        request_id=request_id_var.get() or "",
    )


@router.post("/{agent_run_id}/cancel", response_model=ApiResponse[AgentRunActionResponse])
async def cancel_agent_run(
    request: Request,
    agent_run_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.MEMBER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[AgentRunActionResponse]:
    """Cancel an active AgentRun, propagate to Omega runs.cancel, and reap run sandboxes."""
    run = (
        await db.execute(
            select(AgentRun).where(
                AgentRun.id == agent_run_id,
                AgentRun.workspace_id == actor.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if run is None:
        raise NotFoundError("AgentRun not found in workspace.")

    if run.status not in _TERMINAL_RUN_STATUSES:
        run.status = AgentRunStatus.CANCELLED.value
        run.current_step_label = "cancelled"
        run.finished_at = datetime.now(UTC)

        rem = (
            await db.execute(select(Remediation).where(Remediation.agent_run_id == run.id))
        ).scalar_one_or_none()
        if rem is not None and rem.status not in _TERMINAL_RUN_STATUSES:
            rem.status = AgentRunStatus.CANCELLED.value

        omega_client = getattr(request.app.state, "omega_client", None)
        if omega_client is not None and run.omega_run_id:
            await omega_client.cancel_run(run.omega_run_id, thread_id=run.omega_thread_id)

        sandbox_adapter = getattr(request.app.state, "sandbox_adapter", None)
        if sandbox_adapter is not None and hasattr(sandbox_adapter, "reap_sandboxes_for_run"):
            await sandbox_adapter.reap_sandboxes_for_run(str(run.id))
            if run.scan_run_id is not None:
                await sandbox_adapter.reap_sandboxes_for_run(str(run.scan_run_id))

        await record_audit_event(
            db,
            workspace_id=actor.workspace_id,
            actor_type=ActorType.USER,
            actor_id=str(actor.user_id),
            action="agent_run.cancelled",
            target_type="agent_run",
            target_id=str(run.id),
            metadata={"omega_run_id": run.omega_run_id},
        )
        await db.commit()

    rem_id = (
        await db.execute(select(Remediation.id).where(Remediation.agent_run_id == run.id))
    ).scalar_one_or_none()
    return ApiResponse(
        data=AgentRunActionResponse(
            agent_run_id=run.id,
            status=run.status,
            omega_run_id=run.omega_run_id,
            remediation_id=rem_id,
        ),
        request_id=request_id_var.get() or "",
    )


@router.post("/{agent_run_id}/approve", response_model=ApiResponse[AgentRunActionResponse])
async def approve_agent_run(
    request: Request,
    agent_run_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.ADMIN))],
    db: Annotated[AsyncSession, Depends(get_db)],
    payload: Annotated[AgentRunApproveRequest, Body(default_factory=AgentRunApproveRequest)],
) -> ApiResponse[AgentRunActionResponse]:
    """Resolve pending HITL NEEDS_REVIEW interrupt (ADMIN only) and resume or dismiss."""
    run = (
        await db.execute(
            select(AgentRun).where(
                AgentRun.id == agent_run_id,
                AgentRun.workspace_id == actor.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if run is None:
        raise NotFoundError("AgentRun not found in workspace.")
    if run.status != AgentRunStatus.NEEDS_REVIEW.value:
        raise ValidationDomainError(
            "AgentRun is not awaiting HITL approval (status must be NEEDS_REVIEW).",
            details={"status": run.status},
        )

    rem = (
        await db.execute(select(Remediation).where(Remediation.agent_run_id == run.id))
    ).scalar_one_or_none()

    omega_client = getattr(request.app.state, "omega_client", None)
    if omega_client is not None and run.omega_run_id:
        pending = await omega_client.list_pending_interrupts(run.omega_run_id)
        for intr in pending:
            await omega_client.resolve_interrupt(
                str(intr["id"]),
                decision={"approved": payload.approved, "note": payload.note},
                idempotency_key=f"approve:{run.id}:{intr['id']}",
            )

    if not payload.approved:
        run.status = AgentRunStatus.CANCELLED.value
        run.current_step_label = "dismissed"
        run.finished_at = datetime.now(UTC)
        if rem is not None:
            rem.status = AgentRunStatus.CANCELLED.value
    else:
        run.status = AgentRunStatus.QUEUED.value
        run.current_step_label = "approved_resuming"
        if rem is not None:
            rem.status = AgentRunStatus.QUEUED.value
            plan_row = (
                await db.execute(
                    select(RemediationPlan)
                    .where(RemediationPlan.remediation_id == rem.id)
                    .order_by(RemediationPlan.plan_version.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if plan_row is not None:
                plan_row.policy_approved = True

            if getattr(request.app.state, "arq_pool", None) is not None:
                await enqueue_api_job(
                    request,
                    "run_remediation_job",
                    {
                        "job_id": uuid4().hex,
                        "workspace_id": str(actor.workspace_id),
                        "request_id": request_id_var.get() or f"req_{uuid4().hex}",
                        "traceparent": None,
                        "payload": {
                            "remediation_id": str(rem.id),
                            "agent_run_id": str(run.id),
                            "repository_id": str(run.repository_id),
                        },
                    },
                )

    await record_audit_event(
        db,
        workspace_id=actor.workspace_id,
        actor_type=ActorType.USER,
        actor_id=str(actor.user_id),
        action="agent_run.approved" if payload.approved else "agent_run.dismissed",
        target_type="agent_run",
        target_id=str(run.id),
        metadata={"note": payload.note, "remediation_id": str(rem.id) if rem else None},
    )
    await db.commit()

    return ApiResponse(
        data=AgentRunActionResponse(
            agent_run_id=run.id,
            status=run.status,
            omega_run_id=run.omega_run_id,
            remediation_id=rem.id if rem else None,
        ),
        request_id=request_id_var.get() or "",
    )

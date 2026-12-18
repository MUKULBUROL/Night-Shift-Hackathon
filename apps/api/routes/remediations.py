"""Workspace-scoped Remediation detail endpoint (M8-02)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import get_db, require_role
from packages.domain.db.models import (
    PullRequestRecord,
    Remediation,
    RemediationPlan,
    VerificationCheck,
    VerificationRun,
)
from packages.domain.enums import WorkspaceRole
from packages.domain.errors import NotFoundError
from packages.domain.identity import AuthenticatedActor
from packages.domain.logging import request_id_var
from packages.domain.schemas import (
    ApiResponse,
    PullRequestSummary,
    RemediationDetailResponse,
    VerificationCheckItem,
    VerificationRunSummary,
)

router = APIRouter(prefix="/remediations", tags=["remediations"])


@router.get("/{remediation_id}", response_model=ApiResponse[RemediationDetailResponse])
async def get_remediation_detail(
    remediation_id: UUID,
    actor: Annotated[AuthenticatedActor, Depends(require_role(WorkspaceRole.VIEWER))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[RemediationDetailResponse]:
    """Get remediation plan, deterministic verification checks, and pull request details."""
    rem = (
        await db.execute(
            select(Remediation).where(
                Remediation.id == remediation_id,
                Remediation.workspace_id == actor.workspace_id,
            )
        )
    ).scalar_one_or_none()
    if rem is None:
        raise NotFoundError("Remediation not found in workspace.")

    plan_row = (
        await db.execute(
            select(RemediationPlan)
            .where(RemediationPlan.remediation_id == rem.id)
            .order_by(RemediationPlan.plan_version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    vrun = (
        await db.execute(
            select(VerificationRun)
            .where(VerificationRun.remediation_id == rem.id)
            .order_by(VerificationRun.attempt_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    v_summary: VerificationRunSummary | None = None
    if vrun is not None:
        checks = list(
            (
                await db.execute(
                    select(VerificationCheck)
                    .where(VerificationCheck.verification_run_id == vrun.id)
                    .order_by(VerificationCheck.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        v_summary = VerificationRunSummary(
            id=vrun.id,
            attempt_number=vrun.attempt_number,
            status=vrun.status,
            summary_json=vrun.summary_json,
            checks=[
                VerificationCheckItem(
                    check_type=c.check_type,
                    command_label=c.command_label,
                    status=c.status,
                    exit_code=c.exit_code,
                    duration_ms=c.duration_ms,
                    output_ref=c.output_ref,
                )
                for c in checks
            ],
            started_at=vrun.started_at,
            finished_at=vrun.finished_at,
        )

    pr_row = (
        await db.execute(
            select(PullRequestRecord).where(PullRequestRecord.remediation_id == rem.id)
        )
    ).scalar_one_or_none()
    pr_summary = (
        PullRequestSummary(
            id=pr_row.id,
            github_pr_number=pr_row.github_pr_number,
            url=pr_row.url,
            branch_name=pr_row.branch_name,
            base_branch=pr_row.base_branch,
            base_sha=pr_row.base_sha,
            head_sha=pr_row.head_sha,
            state=pr_row.state,
            merged_at=pr_row.merged_at,
            closed_at=pr_row.closed_at,
        )
        if pr_row is not None
        else None
    )

    return ApiResponse(
        data=RemediationDetailResponse(
            id=rem.id,
            workspace_id=rem.workspace_id,
            agent_run_id=rem.agent_run_id,
            repository_id=rem.repository_id,
            finding_id=rem.finding_id,
            status=rem.status,
            source_sha=rem.source_sha,
            branch_name=rem.branch_name,
            patch_hash=rem.patch_hash,
            retry_count=rem.retry_count,
            max_retries=rem.max_retries,
            plan=plan_row.plan_json if plan_row is not None else None,
            policy_approved=plan_row.policy_approved if plan_row is not None else None,
            verification=v_summary,
            pull_request=pr_summary,
            created_at=rem.created_at,
            updated_at=rem.updated_at,
        ),
        request_id=request_id_var.get() or "",
    )

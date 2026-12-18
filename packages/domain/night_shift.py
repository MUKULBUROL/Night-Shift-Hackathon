"""Night Shift epoch-deduplicated scheduler, run logger, and Morning Report generator (M10-01)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.domain.audit import record_audit_event
from packages.domain.config import Settings
from packages.domain.db.models import (
    AgentRun,
    AuditEvent,
    Finding,
    PullRequestRecord,
    Remediation,
    Repository,
    RepositorySettings,
    ScanRun,
    Workspace,
)
from packages.domain.enums import (
    ActorType,
    AgentRunStatus,
    PullRequestState,
    ScanTriggerType,
)
from packages.domain.interfaces import RepositoryProvider
from packages.domain.logging import redact_secrets
from packages.domain.scan_service import enqueue_scan_run


def _cron_field_matches(field_expr: str, value: int, *, minimum: int, maximum: int) -> bool:
    expr = field_expr.strip()
    if expr == "*":
        return True
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("*/"):
            step = int(part[2:])
            if step <= 0:
                continue
            if (value - minimum) % step == 0:
                return True
        elif "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if lo <= value <= hi:
                return True
        else:
            num = int(part)
            # Support Sunday as 0 or 7
            if maximum == 6 and num == 7:
                num = 0
            if value == num:
                return True
    return False


def compute_cron_epoch(cron_expr: str | None, now: datetime | None = None) -> str | None:
    """Return UTC minute epoch string if 5-field cron matches `now`, else None."""
    if not cron_expr or not cron_expr.strip():
        return None
    parts = cron_expr.strip().split()
    if len(parts) != 5:
        return None
    ts = (now or datetime.now(UTC)).astimezone(UTC).replace(second=0, microsecond=0)
    # Python weekday(): Monday=0..Sunday=6 -> cron dow: Sunday=0..Saturday=6
    cron_dow = (ts.weekday() + 1) % 7
    try:
        matches = (
            _cron_field_matches(parts[0], ts.minute, minimum=0, maximum=59)
            and _cron_field_matches(parts[1], ts.hour, minimum=0, maximum=23)
            and _cron_field_matches(parts[2], ts.day, minimum=1, maximum=31)
            and _cron_field_matches(parts[3], ts.month, minimum=1, maximum=12)
            and _cron_field_matches(parts[4], cron_dow, minimum=0, maximum=6)
        )
    except ValueError:
        return None
    if not matches:
        return None
    return ts.strftime("%Y-%m-%dT%H:%MZ")


def append_night_shift_log(
    event_name: str,
    detail: dict[str, Any] | None = None,
    *,
    log_path: str = "./runs/night-shift.log",
) -> str:
    """Append a secret-redacted timestamped line to runs/night-shift.log."""
    target = Path(log_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).isoformat()
    safe_json = redact_secrets(json.dumps(detail or {}, sort_keys=True, default=str))
    line = f"[{ts}] [caretaker] {event_name} {safe_json}\n"
    with target.open("a", encoding="utf-8") as fh:
        fh.write(line)
    return line


async def dispatch_scheduled_epoch_scans(
    session: AsyncSession,
    *,
    provider: RepositoryProvider,
    settings: Settings,
    now: datetime | None = None,
    redis_pool: Any | None = None,
) -> list[dict[str, str]]:
    """Evaluate scan_schedule_cron with strict epoch deduplication (OD-18 / AT-17)."""
    if settings.global_kill_switch:
        return []

    ts = (now or datetime.now(UTC)).astimezone(UTC)
    rows = (
        await session.execute(
            select(Repository, RepositorySettings, Workspace)
            .join(RepositorySettings, RepositorySettings.repository_id == Repository.id)
            .join(Workspace, Workspace.id == Repository.workspace_id)
            .where(
                Repository.selected.is_(True),
                RepositorySettings.scan_schedule_cron.is_not(None),
                Workspace.kill_switch_active.is_(False),
            )
        )
    ).all()

    dispatched: list[dict[str, str]] = []
    for repo, repo_settings, _ws in rows:
        epoch = compute_cron_epoch(repo_settings.scan_schedule_cron, ts)
        if not epoch:
            continue
        epoch_key = f"schedule:{repo.id}:{epoch}"

        if redis_pool is not None and hasattr(redis_pool, "set"):
            claimed = await redis_pool.set(f"caretaker:cron:{epoch_key}", "1", ex=86_400, nx=True)
            if not claimed:
                continue

        # Database epoch dedupe guard (works with or without Redis)
        recent_audits = list(
            (
                await session.execute(
                    select(AuditEvent).where(
                        AuditEvent.workspace_id == repo.workspace_id,
                        AuditEvent.action == "night_shift.epoch_dispatched",
                        AuditEvent.target_id == str(repo.id),
                    )
                )
            )
            .scalars()
            .all()
        )
        if any((a.metadata_json or {}).get("epoch_key") == epoch_key for a in recent_audits):
            continue

        scan_run, agent_run, should_run = await enqueue_scan_run(
            session,
            workspace_id=repo.workspace_id,
            repository_id=repo.id,
            provider=provider,
            actor_type=ActorType.SYSTEM,
            actor_id="night-shift-scheduler",
            trigger_type=ScanTriggerType.SCHEDULED,
            global_kill_switch=settings.global_kill_switch,
        )
        await record_audit_event(
            session,
            workspace_id=repo.workspace_id,
            actor_type=ActorType.SYSTEM,
            actor_id="night-shift-scheduler",
            action="night_shift.epoch_dispatched",
            target_type="repository",
            target_id=str(repo.id),
            metadata={
                "epoch_key": epoch_key,
                "scan_run_id": str(scan_run.id),
                "agent_run_id": str(agent_run.id),
            },
        )
        append_night_shift_log(
            "scheduler.epoch_dispatched",
            {"epoch_key": epoch_key, "scan_run_id": str(scan_run.id), "should_run": should_run},
            log_path=settings.night_shift_log_path,
        )
        dispatched.append(
            {
                "epoch_key": epoch_key,
                "workspace_id": str(repo.workspace_id),
                "repository_id": str(repo.id),
                "scan_run_id": str(scan_run.id),
                "agent_run_id": str(agent_run.id),
            }
        )
    await session.commit()
    return dispatched


@dataclass
class MorningReport:
    """Structured Morning Report summarizing Night Shift wins, failures, and PRs."""

    workspace_id: UUID
    window_hours: int
    generated_at: datetime
    scans_completed: int
    scans_failed: int
    findings_open: int
    findings_fixed: int
    remediations_completed: int
    remediations_needs_review: int
    remediations_failed: int
    prs_awaiting_review: list[dict[str, Any]] = field(default_factory=list)
    markdown_summary: str = ""


async def generate_morning_report(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    window_hours: int = 24,
) -> MorningReport:
    """Compile Morning Report summary of overnight scans, fixes, failures, and PRs."""
    now = datetime.now(UTC)
    since = now - timedelta(hours=window_hours)

    scans = list(
        (
            await session.execute(
                select(ScanRun).where(
                    ScanRun.workspace_id == workspace_id,
                    ScanRun.created_at >= since,
                )
            )
        )
        .scalars()
        .all()
    )
    findings = list(
        (await session.execute(select(Finding).where(Finding.workspace_id == workspace_id)))
        .scalars()
        .all()
    )
    rems = list(
        (
            await session.execute(
                select(Remediation).where(
                    Remediation.workspace_id == workspace_id,
                    Remediation.created_at >= since,
                )
            )
        )
        .scalars()
        .all()
    )
    open_prs = list(
        (
            await session.execute(
                select(PullRequestRecord).where(
                    PullRequestRecord.workspace_id == workspace_id,
                    PullRequestRecord.state == PullRequestState.OPEN.value,
                )
            )
        )
        .scalars()
        .all()
    )
    needs_review_runs = list(
        (
            await session.execute(
                select(AgentRun).where(
                    AgentRun.workspace_id == workspace_id,
                    AgentRun.status == AgentRunStatus.NEEDS_REVIEW.value,
                )
            )
        )
        .scalars()
        .all()
    )

    scans_completed = sum(1 for s in scans if s.status in {"COMPLETED", "PARTIAL"})
    scans_failed = sum(1 for s in scans if s.status == "FAILED")
    findings_open = sum(1 for f in findings if f.status == "OPEN")
    findings_fixed = sum(1 for f in findings if f.status == "FIXED")
    rem_completed = sum(1 for r in rems if r.status == "COMPLETED")
    rem_needs_review = max(
        sum(1 for r in rems if r.status == "NEEDS_REVIEW"),
        len(needs_review_runs),
    )
    rem_failed = sum(1 for r in rems if r.status == "FAILED")

    pr_items = [
        {
            "github_pr_number": pr.github_pr_number,
            "url": pr.url,
            "branch_name": pr.branch_name,
            "state": pr.state,
            "remediation_id": str(pr.remediation_id),
        }
        for pr in open_prs
    ]

    md_lines = [
        f"# Codebase Caretaker Morning Report ({now.strftime('%Y-%m-%d %H:%M UTC')})",
        "",
        f"- **Window:** Last {window_hours}h",
        f"- **Scans:** {scans_completed} completed, {scans_failed} failed",
        f"- **Findings:** {findings_open} open, {findings_fixed} fixed",
        f"- **Remediations:** {rem_completed} PR-ready, "
        f"{rem_needs_review} awaiting HITL review, {rem_failed} failed",
        "",
        "## PRs Awaiting Human Review",
    ]
    if pr_items:
        for pr in pr_items:
            md_lines.append(f"- PR #{pr['github_pr_number']} (`{pr['branch_name']}`): {pr['url']}")
    else:
        md_lines.append("- None")

    return MorningReport(
        workspace_id=workspace_id,
        window_hours=window_hours,
        generated_at=now,
        scans_completed=scans_completed,
        scans_failed=scans_failed,
        findings_open=findings_open,
        findings_fixed=findings_fixed,
        remediations_completed=rem_completed,
        remediations_needs_review=rem_needs_review,
        remediations_failed=rem_failed,
        prs_awaiting_review=pr_items,
        markdown_summary="\n".join(md_lines),
    )

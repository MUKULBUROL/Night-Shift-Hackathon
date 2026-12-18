"""Unattended Night Shift soak loop writing timestamped logs and Morning Report (M10-01 / AT-18)."""

from __future__ import annotations

import argparse
import asyncio
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from packages.agent_orchestrator.factory import create_llm_gateway
from packages.agent_orchestrator.omega_client import OmegaWorkflowClient
from packages.domain.config import Settings, get_settings
from packages.domain.db.base import create_engine_from_url, create_session_factory
from packages.domain.db.models import AgentRun, Workspace
from packages.domain.night_shift import (
    append_night_shift_log,
    dispatch_scheduled_epoch_scans,
    generate_morning_report,
)
from packages.domain.scan_service import execute_scan_run
from packages.github_integration.client import GitHubRepositoryProvider
from packages.sandbox_adapter.factory import create_sandbox_adapter


async def run_night_shift_soak(
    *,
    duration_hours: float = 6.0,
    tick_interval_seconds: float = 60.0,
    max_ticks: int | None = None,
    settings: Settings | None = None,
    session_factory: Any | None = None,
    provider: Any | None = None,
    sandbox_adapter: Any | None = None,
) -> dict[str, Any]:
    """Execute continuous unattended Night Shift loop with epoch dedupe and Morning Report."""
    cfg = settings or get_settings()
    engine = None
    if session_factory is None:
        engine = create_engine_from_url(cfg.database_url)
        session_factory = create_session_factory(engine)
    resolved_provider = provider or GitHubRepositoryProvider(cfg)
    resolved_sandbox = sandbox_adapter or create_sandbox_adapter(cfg)
    resolved_llm = create_llm_gateway(cfg)
    omega_client = OmegaWorkflowClient(cfg) if cfg.omega_enabled else None

    started_monotonic = time.monotonic()
    deadline = started_monotonic + (duration_hours * 3600.0)
    tick_count = 0
    total_dispatched = 0

    append_night_shift_log(
        "night_shift.started",
        {
            "duration_hours": duration_hours,
            "tick_interval_seconds": tick_interval_seconds,
            "omega_enabled": cfg.omega_enabled,
        },
        log_path=cfg.night_shift_log_path,
    )

    try:
        while True:
            tick_count += 1
            now = datetime.now(UTC)
            async with session_factory() as session:
                dispatched = await dispatch_scheduled_epoch_scans(
                    session,
                    provider=resolved_provider,
                    settings=cfg,
                    now=now,
                )
            total_dispatched += len(dispatched)

            if omega_client is not None:
                for item in dispatched:
                    handle = await omega_client.submit_workflow(
                        graph_id="caretaker-scan-workflow",
                        payload={
                            "scan_id": item["scan_run_id"],
                            "repository_id": item["repository_id"],
                        },
                        idempotency_key=f"scan:{item['scan_run_id']}",
                        wait=False,
                    )
                    agent_run_id = item.get("agent_run_id")
                    if agent_run_id:
                        async with session_factory() as session:
                            run_row = await session.get(AgentRun, UUID(agent_run_id))
                            if run_row is not None:
                                run_row.omega_thread_id = handle.thread_id
                                run_row.omega_run_id = handle.run_id
                                await session.commit()
            else:
                for item in dispatched:
                    async with session_factory() as session:
                        await execute_scan_run(
                            session,
                            workspace_id=UUID(item["workspace_id"]),
                            scan_id=UUID(item["scan_run_id"]),
                            provider=resolved_provider,
                            sandbox_adapter=resolved_sandbox,
                            llm_gateway=resolved_llm,
                            settings=cfg,
                            agent_run_id=UUID(item["agent_run_id"])
                            if item.get("agent_run_id")
                            else None,
                        )

            if hasattr(resolved_sandbox, "reap_expired_sandboxes"):
                reaped = await resolved_sandbox.reap_expired_sandboxes()
            else:
                reaped = 0

            append_night_shift_log(
                "night_shift.tick",
                {
                    "tick": tick_count,
                    "dispatched": len(dispatched),
                    "reaped_sandboxes": reaped,
                },
                log_path=cfg.night_shift_log_path,
            )

            if max_ticks is not None and tick_count >= max_ticks:
                break
            if time.monotonic() >= deadline:
                break
            sleep_for = min(tick_interval_seconds, max(0.0, deadline - time.monotonic()))
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)

        # Generate Morning Reports for all workspaces
        reports: list[str] = []
        async with session_factory() as session:
            workspaces = list((await session.execute(select(Workspace))).scalars().all())
            for ws in workspaces:
                report = await generate_morning_report(
                    session, workspace_id=ws.id, window_hours=max(1, int(duration_hours) + 1)
                )
                reports.append(report.markdown_summary)
                report_path = Path(cfg.night_shift_log_path).parent / f"morning-report-{ws.slug}.md"
                report_path.write_text(report.markdown_summary, encoding="utf-8")

        append_night_shift_log(
            "night_shift.completed",
            {
                "ticks": tick_count,
                "total_dispatched": total_dispatched,
                "elapsed_seconds": round(time.monotonic() - started_monotonic, 2),
                "reports_generated": len(reports),
            },
            log_path=cfg.night_shift_log_path,
        )
        return {
            "ticks": tick_count,
            "total_dispatched": total_dispatched,
            "reports_generated": len(reports),
            "log_path": cfg.night_shift_log_path,
        }
    finally:
        if engine is not None:
            await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Codebase Caretaker Night Shift Runner")
    parser.add_argument("--duration-hours", type=float, default=6.0)
    parser.add_argument("--tick-seconds", type=float, default=60.0)
    parser.add_argument("--max-ticks", type=int, default=None)
    args = parser.parse_args()
    asyncio.run(
        run_night_shift_soak(
            duration_hours=args.duration_hours,
            tick_interval_seconds=args.tick_seconds,
            max_ticks=args.max_ticks,
        )
    )


if __name__ == "__main__":
    main()

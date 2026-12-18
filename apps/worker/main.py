"""ARQ asynchronous orchestrator worker, Omega dispatcher, and crash recovery reconciler."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from arq import cron
from arq.connections import ArqRedis, RedisSettings
from pydantic import BaseModel, Field
from sqlalchemy import select

from packages.agent_orchestrator.factory import create_llm_gateway
from packages.agent_orchestrator.omega_client import (
    OmegaWorkflowClient,
    OmegaWorkflowClientProtocol,
)
from packages.domain.audit import record_audit_event
from packages.domain.config import Settings, get_settings
from packages.domain.db.base import create_engine_from_url, create_session_factory
from packages.domain.db.models import AgentRun, Remediation, RepositorySettings, ScanRun
from packages.domain.enums import ActorType, AgentRunStatus, ScanTriggerType
from packages.domain.errors import CaretakerError, ErrorCode
from packages.domain.logging import (
    collect_sensitive_secrets,
    configure_logging,
    repository_id_var,
    request_id_var,
    traceparent_var,
    workspace_id_var,
)
from packages.domain.night_shift import (
    append_night_shift_log,
    dispatch_scheduled_epoch_scans,
)
from packages.domain.recon_service import run_repository_reconnaissance
from packages.domain.scan_service import enqueue_scan_run, execute_scan_run
from packages.github_integration.client import GitHubRepositoryProvider
from packages.github_integration.pr_publisher import sync_pull_request_webhook
from packages.remediation.service import execute_remediation_pipeline
from packages.sandbox_adapter.factory import create_sandbox_adapter, create_tirion_worker

logger = logging.getLogger(__name__)


class JobEnvelope(BaseModel):
    """Correlation-aware job payload passed across API -> Redis -> Worker."""

    job_id: str = Field(default_factory=lambda: uuid4().hex)
    workspace_id: UUID
    request_id: str
    traceparent: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


async def enqueue_job(redis: ArqRedis, function_name: str, envelope: JobEnvelope) -> Any:
    """Enqueue an ARQ job with serialized correlation metadata."""
    return await redis.enqueue_job(function_name, envelope.model_dump(mode="json"))


async def noop_health_job(ctx: dict[str, Any], raw_envelope: dict[str, Any]) -> dict[str, Any]:
    """Milestone 1 smoke job verifying queue execution, logging correlation, and audit_events."""
    envelope = JobEnvelope.model_validate(raw_envelope)
    req_token = request_id_var.set(envelope.request_id)
    ws_token = workspace_id_var.set(str(envelope.workspace_id))
    tp_token = traceparent_var.set(envelope.traceparent)

    try:
        session_factory = ctx["session_factory"]
        async with session_factory() as session:
            event = await record_audit_event(
                session,
                workspace_id=envelope.workspace_id,
                actor_type=ActorType.SYSTEM,
                actor_id="caretaker-worker",
                action="worker.noop",
                target_type="job",
                target_id=envelope.job_id,
                request_id=envelope.request_id,
                metadata={"payload_keys": sorted(envelope.payload.keys())},
            )
            await session.commit()

        logger.info(
            "Executed noop health job",
            extra={"event_name": "worker.noop", "extra_data": {"job_id": envelope.job_id}},
        )
        return {"status": "ok", "job_id": envelope.job_id, "audit_event_id": str(event.id)}
    finally:
        request_id_var.reset(req_token)
        workspace_id_var.reset(ws_token)
        traceparent_var.reset(tp_token)


async def repository_reconnaissance_job(
    ctx: dict[str, Any], raw_envelope: dict[str, Any]
) -> dict[str, Any]:
    """Execute read-only repository onboarding reconnaissance for a selected repo."""
    envelope = JobEnvelope.model_validate(raw_envelope)
    repo_id = UUID(str(envelope.payload["repository_id"]))
    req_token = request_id_var.set(envelope.request_id)
    ws_token = workspace_id_var.set(str(envelope.workspace_id))
    repo_token = repository_id_var.set(str(repo_id))
    tp_token = traceparent_var.set(envelope.traceparent)

    try:
        settings: Settings = ctx.get("settings") or get_settings()
        provider = ctx.get("repository_provider") or GitHubRepositoryProvider(settings)
        session_factory = ctx["session_factory"]
        raw_trigger = envelope.payload.get("trigger_type", ScanTriggerType.MANUAL.value)
        trigger_type = ScanTriggerType(str(raw_trigger))

        async with session_factory() as session:
            try:
                result = await run_repository_reconnaissance(
                    session,
                    workspace_id=envelope.workspace_id,
                    repository_id=repo_id,
                    provider=provider,
                    actor_type=ActorType.SYSTEM,
                    actor_id="caretaker-worker",
                    commit_sha=envelope.payload.get("commit_sha"),
                    branch=envelope.payload.get("branch"),
                    trigger_type=trigger_type,
                    force_refresh=bool(envelope.payload.get("force_refresh", False)),
                    apply_recommended_exclusions=bool(
                        envelope.payload.get("apply_recommended_exclusions", False)
                    ),
                    global_kill_switch=settings.global_kill_switch,
                )
            except CaretakerError as exc:
                if exc.code in {ErrorCode.REPOSITORY_UNSUPPORTED, ErrorCode.POLICY_BLOCKED}:
                    return {
                        "status": "failed",
                        "job_id": envelope.job_id,
                        "repository_id": str(repo_id),
                        "error_code": exc.code.value,
                        "message": exc.message,
                    }
                raise

        return {
            "status": "completed",
            "job_id": envelope.job_id,
            "repository_id": str(repo_id),
            "scan_run_id": str(result.scan_run_id),
            "commit_sha": result.commit_sha,
            "primary_language": result.profile.primary_language,
            "build_system": result.profile.build_system,
        }
    finally:
        repository_id_var.reset(repo_token)
        request_id_var.reset(req_token)
        workspace_id_var.reset(ws_token)
        traceparent_var.reset(tp_token)


async def run_repository_scan_job(
    ctx: dict[str, Any], raw_envelope: dict[str, Any]
) -> dict[str, Any]:
    """Execute or submit M5/M6 scan workflow (via Omega when omega_enabled=True)."""
    envelope = JobEnvelope.model_validate(raw_envelope)
    repo_id = UUID(str(envelope.payload["repository_id"]))
    scan_id = UUID(str(envelope.payload["scan_id"]))
    raw_agent_id = envelope.payload.get("agent_run_id")
    agent_run_id = UUID(str(raw_agent_id)) if raw_agent_id else None

    req_token = request_id_var.set(envelope.request_id)
    ws_token = workspace_id_var.set(str(envelope.workspace_id))
    repo_token = repository_id_var.set(str(repo_id))
    tp_token = traceparent_var.set(envelope.traceparent)

    try:
        settings: Settings = ctx.get("settings") or get_settings()
        omega_client: OmegaWorkflowClientProtocol | None = ctx.get("omega_client")
        session_factory = ctx["session_factory"]

        if settings.omega_enabled and omega_client is not None:
            handle = await omega_client.submit_workflow(
                graph_id="caretaker-scan-workflow",
                payload={
                    "scan_id": str(scan_id),
                    "repository_id": str(repo_id),
                    "workspace_id": str(envelope.workspace_id),
                    "agent_run_id": str(agent_run_id) if agent_run_id else None,
                },
                idempotency_key=f"scan:{scan_id}",
                metadata={"scan_id": str(scan_id), "repository_id": str(repo_id)},
                wait=True,
            )
            async with session_factory() as session:
                if agent_run_id is not None:
                    ar = (
                        await session.execute(select(AgentRun).where(AgentRun.id == agent_run_id))
                    ).scalar_one_or_none()
                    if ar is not None:
                        ar.omega_thread_id = handle.thread_id
                        ar.omega_run_id = handle.run_id
                        await session.commit()
                scan_row = (
                    await session.execute(select(ScanRun).where(ScanRun.id == scan_id))
                ).scalar_one_or_none()
            return {
                "status": scan_row.status if scan_row else handle.status.upper(),
                "job_id": envelope.job_id,
                "repository_id": str(repo_id),
                "scan_run_id": str(scan_id),
                "omega_run_id": handle.run_id,
            }

        provider = ctx.get("repository_provider") or GitHubRepositoryProvider(settings)
        sandbox_adapter = ctx.get("sandbox_adapter") or create_sandbox_adapter(settings)
        llm_gateway = ctx.get("llm_gateway") or create_llm_gateway(settings)

        async with session_factory() as session:
            scan_run = await execute_scan_run(
                session,
                workspace_id=envelope.workspace_id,
                scan_id=scan_id,
                provider=provider,
                sandbox_adapter=sandbox_adapter,
                llm_gateway=llm_gateway,
                settings=settings,
                agent_run_id=agent_run_id,
            )

        return {
            "status": scan_run.status,
            "job_id": envelope.job_id,
            "repository_id": str(repo_id),
            "scan_run_id": str(scan_run.id),
            "commit_sha": scan_run.commit_sha,
        }
    finally:
        repository_id_var.reset(repo_token)
        request_id_var.reset(req_token)
        workspace_id_var.reset(ws_token)
        traceparent_var.reset(tp_token)


async def run_remediation_job(ctx: dict[str, Any], raw_envelope: dict[str, Any]) -> dict[str, Any]:
    """Execute supervised remediation workflow via Omega or direct pipeline fallback."""
    envelope = JobEnvelope.model_validate(raw_envelope)
    remediation_id = UUID(str(envelope.payload["remediation_id"]))
    repo_id = UUID(str(envelope.payload["repository_id"]))
    raw_agent_id = envelope.payload.get("agent_run_id")
    agent_run_id = UUID(str(raw_agent_id)) if raw_agent_id else None

    req_token = request_id_var.set(envelope.request_id)
    ws_token = workspace_id_var.set(str(envelope.workspace_id))
    repo_token = repository_id_var.set(str(repo_id))
    tp_token = traceparent_var.set(envelope.traceparent)

    try:
        settings: Settings = ctx.get("settings") or get_settings()
        omega_client: OmegaWorkflowClientProtocol | None = ctx.get("omega_client")
        session_factory = ctx["session_factory"]

        if settings.omega_enabled and omega_client is not None:
            handle = await omega_client.submit_workflow(
                graph_id="caretaker-remediation-workflow",
                payload={
                    "remediation_id": str(remediation_id),
                    "repository_id": str(repo_id),
                    "workspace_id": str(envelope.workspace_id),
                },
                idempotency_key=f"remediation:{remediation_id}",
                metadata={"remediation_id": str(remediation_id)},
                wait=True,
            )
            async with session_factory() as session:
                if agent_run_id is not None:
                    ar = (
                        await session.execute(select(AgentRun).where(AgentRun.id == agent_run_id))
                    ).scalar_one_or_none()
                    if ar is not None:
                        ar.omega_thread_id = handle.thread_id
                        ar.omega_run_id = handle.run_id
                        await session.commit()
                rem_row = (
                    await session.execute(
                        select(Remediation).where(Remediation.id == remediation_id)
                    )
                ).scalar_one_or_none()
            return {
                "status": rem_row.status if rem_row else handle.status.upper(),
                "remediation_id": str(remediation_id),
                "omega_run_id": handle.run_id,
            }

        provider = ctx.get("repository_provider") or GitHubRepositoryProvider(settings)
        sandbox_adapter = ctx.get("sandbox_adapter") or create_sandbox_adapter(settings)
        llm_gateway = ctx.get("llm_gateway") or create_llm_gateway(settings)
        tirion_worker = ctx.get("tirion_worker") or create_tirion_worker(settings)
        async with session_factory() as session:
            rem = await execute_remediation_pipeline(
                session,
                remediation_id=remediation_id,
                settings=settings,
                provider=provider,
                sandbox_adapter=sandbox_adapter,
                tirion_worker=tirion_worker,
                llm_gateway=llm_gateway,
            )
        return {
            "status": rem.status,
            "remediation_id": str(rem.id),
            "branch_name": rem.branch_name,
        }
    finally:
        repository_id_var.reset(repo_token)
        request_id_var.reset(req_token)
        workspace_id_var.reset(ws_token)
        traceparent_var.reset(tp_token)


async def github_webhook_event_job(
    ctx: dict[str, Any], raw_envelope: dict[str, Any]
) -> dict[str, Any]:
    """Process an accepted GitHub webhook event asynchronously on the worker."""
    envelope = JobEnvelope.model_validate(raw_envelope)
    repo_id = UUID(str(envelope.payload["repository_id"]))
    req_token = request_id_var.set(envelope.request_id)
    ws_token = workspace_id_var.set(str(envelope.workspace_id))
    repo_token = repository_id_var.set(str(repo_id))
    tp_token = traceparent_var.set(envelope.traceparent)

    try:
        settings: Settings = ctx.get("settings") or get_settings()
        provider = ctx.get("repository_provider") or GitHubRepositoryProvider(settings)
        sandbox_adapter = ctx.get("sandbox_adapter") or create_sandbox_adapter(settings)
        llm_gateway = ctx.get("llm_gateway") or create_llm_gateway(settings)
        session_factory = ctx["session_factory"]
        event_type = str(envelope.payload.get("event_type") or "")
        action = str(envelope.payload.get("action") or "")
        trigger_type = (
            ScanTriggerType.PR_WEBHOOK if event_type == "pull_request" else ScanTriggerType.MANUAL
        )
        async with session_factory() as session:
            # M8-01: Sync pull_request merge/close state -> Finding.FIXED
            if event_type == "pull_request" and action in {"closed", "reopened"}:
                pr_number = envelope.payload.get("pr_number")
                if isinstance(pr_number, int):
                    await sync_pull_request_webhook(
                        session,
                        repository_id=repo_id,
                        github_pr_number=pr_number,
                        action=action,
                        merged=bool(envelope.payload.get("merged", False)),
                    )
                    await session.commit()
                if action == "closed":
                    return {
                        "status": "pr_synced",
                        "job_id": envelope.job_id,
                        "repository_id": str(repo_id),
                        "pr_number": pr_number,
                    }

            repo_settings = (
                await session.execute(
                    select(RepositorySettings).where(RepositorySettings.repository_id == repo_id)
                )
            ).scalar_one_or_none()
            if repo_settings is not None and repo_settings.pr_trigger_enabled:
                scan_run, agent_run, should_run = await enqueue_scan_run(
                    session,
                    workspace_id=envelope.workspace_id,
                    repository_id=repo_id,
                    provider=provider,
                    actor_type=ActorType.WEBHOOK,
                    actor_id="github-webhook-worker",
                    commit_sha=envelope.payload.get("commit_sha"),
                    trigger_type=trigger_type,
                    pr_number=envelope.payload.get("pr_number"),
                    global_kill_switch=settings.global_kill_switch,
                )
                await session.commit()
                if should_run:
                    scan_run = await execute_scan_run(
                        session,
                        workspace_id=envelope.workspace_id,
                        scan_id=scan_run.id,
                        provider=provider,
                        sandbox_adapter=sandbox_adapter,
                        llm_gateway=llm_gateway,
                        settings=settings,
                        agent_run_id=agent_run.id,
                    )
                scan_id_str = str(scan_run.id)
                status_str = scan_run.status
            else:
                result = await run_repository_reconnaissance(
                    session,
                    workspace_id=envelope.workspace_id,
                    repository_id=repo_id,
                    provider=provider,
                    actor_type=ActorType.WEBHOOK,
                    actor_id="github-webhook-worker",
                    commit_sha=envelope.payload.get("commit_sha"),
                    trigger_type=trigger_type,
                    global_kill_switch=settings.global_kill_switch,
                )
                scan_id_str = str(result.scan_run_id)
                status_str = "completed"

            await record_audit_event(
                session,
                workspace_id=envelope.workspace_id,
                actor_type=ActorType.WEBHOOK,
                actor_id="github-webhook-worker",
                action="worker.webhook_processed",
                target_type="repository",
                target_id=str(repo_id),
                request_id=envelope.request_id,
                metadata={
                    "delivery_id": envelope.payload.get("delivery_id"),
                    "event_type": event_type,
                    "scan_run_id": scan_id_str,
                },
            )
            await session.commit()
        return {
            "status": status_str,
            "job_id": envelope.job_id,
            "repository_id": str(repo_id),
            "scan_run_id": scan_id_str,
            "delivery_id": envelope.payload.get("delivery_id"),
        }
    finally:
        repository_id_var.reset(repo_token)
        request_id_var.reset(req_token)
        workspace_id_var.reset(ws_token)
        traceparent_var.reset(tp_token)


async def reap_orphaned_sandboxes_job(ctx: dict[str, Any]) -> dict[str, int]:
    """Reap expired managed sandbox containers."""
    sandbox_adapter = ctx.get("sandbox_adapter")
    if sandbox_adapter is None:
        return {"reaped": 0}
    reaped = await sandbox_adapter.reap_expired_sandboxes()
    return {"reaped": int(reaped)}


async def night_shift_scheduler_job(ctx: dict[str, Any]) -> dict[str, int]:
    """Cron tick evaluating scan_schedule_cron with strict epoch deduplication (OD-18 / AT-17)."""
    settings: Settings = ctx.get("settings") or get_settings()
    provider = ctx.get("repository_provider") or GitHubRepositoryProvider(settings)
    session_factory = ctx["session_factory"]
    redis_pool = ctx.get("redis")

    async with session_factory() as session:
        dispatched = await dispatch_scheduled_epoch_scans(
            session,
            provider=provider,
            settings=settings,
            redis_pool=redis_pool,
        )
    for item in dispatched:
        await run_repository_scan_job(
            ctx,
            {
                "workspace_id": str(
                    await _lookup_scan_workspace(session_factory, UUID(item["scan_run_id"]))
                ),
                "request_id": f"cron_{uuid4().hex}",
                "payload": {
                    "repository_id": item["repository_id"],
                    "scan_id": item["scan_run_id"],
                    "agent_run_id": item["agent_run_id"],
                },
            },
        )
    return {"dispatched": len(dispatched)}


async def _lookup_scan_workspace(session_factory: Any, scan_id: UUID) -> UUID:
    async with session_factory() as session:
        row = (await session.execute(select(ScanRun).where(ScanRun.id == scan_id))).scalar_one()
        return UUID(str(row.workspace_id))


async def reconcile_interrupted_omega_runs(
    *,
    session_factory: Any,
    omega_client: OmegaWorkflowClientProtocol,
    sandbox_adapter: Any,
    log_path: str = "./runs/night-shift.log",
) -> list[str]:
    """Startup crash-recovery reconciler: reap sandboxes and resume interrupted Omega runs."""
    resumed_ids: list[str] = []
    non_terminal = {
        AgentRunStatus.QUEUED.value,
        AgentRunStatus.PREPARING.value,
        AgentRunStatus.CHECKING_OUT.value,
        AgentRunStatus.ANALYZING.value,
        AgentRunStatus.PRIORITIZING.value,
        AgentRunStatus.PLANNING.value,
        AgentRunStatus.EDITING.value,
        AgentRunStatus.VERIFYING.value,
        AgentRunStatus.RECOVERING.value,
        AgentRunStatus.PUBLISHING.value,
    }
    async with session_factory() as session:
        runs = list(
            (
                await session.execute(
                    select(AgentRun).where(
                        AgentRun.status.in_(non_terminal),
                        AgentRun.omega_run_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )

    for run in runs:
        if not run.omega_run_id:
            continue
        if sandbox_adapter is not None and hasattr(sandbox_adapter, "reap_sandboxes_for_run"):
            await sandbox_adapter.reap_sandboxes_for_run(str(run.id))
            if run.scan_run_id is not None:
                await sandbox_adapter.reap_sandboxes_for_run(str(run.scan_run_id))

        append_night_shift_log(
            "recovery.resuming_omega_run",
            {"agent_run_id": str(run.id), "omega_run_id": run.omega_run_id},
            log_path=log_path,
        )
        await omega_client.continue_run_with_lease_recovery(run.omega_run_id)
        resumed_ids.append(run.omega_run_id)
    return resumed_ids


async def startup(ctx: dict[str, Any]) -> None:
    """Initialize worker database engine, Omega bridge, sandbox adapter, and crash recovery."""
    settings: Settings = get_settings()
    configure_logging(
        service_name="caretaker-worker",
        level=settings.log_level,
        extra_secrets=collect_sensitive_secrets(settings),
    )
    engine = create_engine_from_url(settings.database_url)
    session_factory = create_session_factory(engine)
    sandbox_adapter = create_sandbox_adapter(settings)
    omega_client = OmegaWorkflowClient(settings) if settings.omega_enabled else None

    ctx["settings"] = settings
    ctx["engine"] = engine
    ctx["session_factory"] = session_factory
    ctx["repository_provider"] = GitHubRepositoryProvider(settings)
    ctx["sandbox_adapter"] = sandbox_adapter
    ctx["llm_gateway"] = create_llm_gateway(settings)
    ctx["omega_client"] = omega_client
    ctx["tirion_worker"] = create_tirion_worker(settings)

    if omega_client is not None:
        await reconcile_interrupted_omega_runs(
            session_factory=session_factory,
            omega_client=omega_client,
            sandbox_adapter=sandbox_adapter,
            log_path=settings.night_shift_log_path,
        )
    logger.info("Orchestrator worker started", extra={"event_name": "worker.startup"})


async def shutdown(ctx: dict[str, Any]) -> None:
    """Dispose worker resources cleanly."""
    engine = ctx.get("engine")
    if engine is not None:
        await engine.dispose()
    logger.info("Orchestrator worker stopped", extra={"event_name": "worker.shutdown"})


class WorkerSettings:
    """ARQ worker entrypoint configuration."""

    functions = (
        noop_health_job,
        repository_reconnaissance_job,
        run_repository_scan_job,
        run_remediation_job,
        github_webhook_event_job,
        reap_orphaned_sandboxes_job,
        night_shift_scheduler_job,
    )
    cron_jobs = (
        cron(reap_orphaned_sandboxes_job, minute={0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}),
        cron(night_shift_scheduler_job, second=0),
    )
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)

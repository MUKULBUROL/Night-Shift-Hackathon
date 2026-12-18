"""Scan lifecycle orchestration, finding persistence, and query service (Phases 7-9)."""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.agent_orchestrator.enrichment import enrich_findings_with_budget
from packages.analysis_engine.analyzers.base import AnalysisBatchResult, AnalyzerToolStatus
from packages.analysis_engine.analyzers.sonarqube import SonarQubeClient
from packages.analysis_engine.java_recon import JavaAnalyzerAdapter
from packages.domain.audit import record_audit_event
from packages.domain.config import Settings
from packages.domain.db.models import (
    AgentRun,
    AutonomyPolicy,
    ExclusionRule,
    Finding,
    FindingOccurrence,
    GitHubInstallation,
    Repository,
    RepositorySettings,
    ScanRun,
    UsageRecord,
    Workspace,
)
from packages.domain.enums import (
    ActorType,
    AgentRunStatus,
    AutonomyMode,
    FindingCategory,
    FindingStatus,
    InstallationStatus,
    ScanTriggerType,
    UsageMetricType,
)
from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    NotFoundError,
    PolicyBlockedError,
    ValidationDomainError,
)
from packages.domain.interfaces import LLMGateway, RepositoryProvider, SandboxAdapter
from packages.domain.logging import redact_secrets, repository_id_var, scan_id_var
from packages.domain.prioritization import PriorityBand, map_score_to_band, score_finding_priority
from packages.domain.recon_service import compute_exclusion_hash
from packages.domain.repository_service import get_workspace_repository
from packages.domain.schemas import (
    AutonomyPolicyInput,
    FindingItem,
    NormalizedFinding,
    ScanDetailResponse,
)
from packages.sandbox_adapter.manager import SandboxManager

logger = logging.getLogger(__name__)

SCAN_PROFILE_JAVA_DETECTION = "java_mvp_v1"
_ACTIVE_SCAN_STATUSES = frozenset(
    {
        AgentRunStatus.QUEUED.value,
        AgentRunStatus.PREPARING.value,
        AgentRunStatus.CHECKING_OUT.value,
        AgentRunStatus.ANALYZING.value,
        AgentRunStatus.PRIORITIZING.value,
    }
)


def _active_exclusion_patterns(rules: list[ExclusionRule]) -> list[str]:
    return [r.pattern for r in rules if r.enabled]


async def enqueue_scan_run(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
    provider: RepositoryProvider,
    actor_type: ActorType,
    actor_id: str,
    commit_sha: str | None = None,
    branch: str | None = None,
    scan_profile: str = SCAN_PROFILE_JAVA_DETECTION,
    trigger_type: ScanTriggerType = ScanTriggerType.MANUAL,
    force_refresh: bool = False,
    pr_number: int | None = None,
    global_kill_switch: bool = False,
) -> tuple[ScanRun, AgentRun, bool]:
    """Create or reuse a ScanRun and paired AgentRun in QUEUED state without committing.

    Returns ``(scan_run, agent_run, should_dispatch_to_worker)``.
    """
    if scan_profile != SCAN_PROFILE_JAVA_DETECTION:
        raise ValidationDomainError(
            f"Unsupported scan_profile '{scan_profile}'.",
            details={"supported_profiles": [SCAN_PROFILE_JAVA_DETECTION]},
        )

    workspace = (
        await session.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    if workspace is None:
        raise NotFoundError("Workspace not found.")
    if global_kill_switch or workspace.kill_switch_active:
        raise PolicyBlockedError("Scans are paused because the workspace kill switch is active.")

    repo = await get_workspace_repository(
        session, workspace_id=workspace_id, repository_id=repository_id
    )
    inst = (
        await session.execute(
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

    settings_row = (
        await session.execute(
            select(RepositorySettings).where(RepositorySettings.repository_id == repo.id)
        )
    ).scalar_one_or_none()
    if settings_row is None:
        raise NotFoundError("Repository settings not found.")
    if trigger_type == ScanTriggerType.MANUAL and not settings_row.manual_trigger_enabled:
        raise PolicyBlockedError("Manual scan triggers are disabled for this repository.")

    target_sha = commit_sha or await provider.get_branch_head_sha(
        inst.installation_id,
        repo.github_repo_id,
        repo.owner,
        repo.name,
        branch or repo.default_branch,
    )

    rules = list(
        (
            await session.execute(
                select(ExclusionRule).where(
                    ExclusionRule.workspace_id == workspace_id,
                    ExclusionRule.repository_id == repo.id,
                )
            )
        ).scalars().all()
    )
    exclusion_hash = compute_exclusion_hash(rules)

    existing_scan = (
        await session.execute(
            select(ScanRun).where(
                ScanRun.repository_id == repo.id,
                ScanRun.commit_sha == target_sha,
                ScanRun.scan_profile == scan_profile,
                ScanRun.status.notin_(
                    [AgentRunStatus.FAILED.value, AgentRunStatus.CANCELLED.value]
                ),
            )
        )
    ).scalar_one_or_none()

    if existing_scan is not None:
        existing_agent = (
            await session.execute(
                select(AgentRun)
                .where(
                    AgentRun.workspace_id == workspace_id,
                    AgentRun.scan_run_id == existing_scan.id,
                )
                .order_by(AgentRun.created_at.desc())
            )
        ).scalars().first()

        if existing_scan.status in _ACTIVE_SCAN_STATUSES:
            if existing_agent is not None:
                return existing_scan, existing_agent, False
            agent_run = _create_scan_agent_run(
                workspace_id=workspace_id,
                repository_id=repo.id,
                scan_run_id=existing_scan.id,
                status=AgentRunStatus.QUEUED.value,
            )
            session.add(agent_run)
            await session.flush()
            return existing_scan, agent_run, False

        if not force_refresh and existing_scan.status in {
            AgentRunStatus.COMPLETED.value,
            "PARTIAL",
        }:
            if existing_agent is not None:
                return existing_scan, existing_agent, False
            agent_run = _create_scan_agent_run(
                workspace_id=workspace_id,
                repository_id=repo.id,
                scan_run_id=existing_scan.id,
                status=AgentRunStatus.COMPLETED.value,
            )
            session.add(agent_run)
            await session.flush()
            return existing_scan, agent_run, False

        # Re-using slot for force_refresh under active partial unique index
        existing_scan.status = AgentRunStatus.QUEUED.value
        existing_scan.exclusion_hash = exclusion_hash
        existing_scan.trigger_type = trigger_type.value
        existing_scan.pr_number = pr_number
        existing_scan.error_code = None
        existing_scan.error_message = None
        existing_scan.started_at = None
        existing_scan.finished_at = None
        agent_run = _create_scan_agent_run(
            workspace_id=workspace_id,
            repository_id=repo.id,
            scan_run_id=existing_scan.id,
            status=AgentRunStatus.QUEUED.value,
        )
        session.add(agent_run)
        await session.flush()
        return existing_scan, agent_run, True

    scan_run = ScanRun(
        workspace_id=workspace_id,
        repository_id=repo.id,
        commit_sha=target_sha,
        pr_number=pr_number,
        scan_profile=scan_profile,
        exclusion_hash=exclusion_hash,
        trigger_type=trigger_type.value,
        status=AgentRunStatus.QUEUED.value,
    )
    session.add(scan_run)
    await session.flush()

    agent_run = _create_scan_agent_run(
        workspace_id=workspace_id,
        repository_id=repo.id,
        scan_run_id=scan_run.id,
        status=AgentRunStatus.QUEUED.value,
    )
    session.add(agent_run)
    await session.flush()

    await record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action="scan.queued",
        target_type="scan_run",
        target_id=str(scan_run.id),
        metadata={
            "repository_id": str(repo.id),
            "commit_sha": target_sha,
            "trigger_type": trigger_type.value,
        },
    )
    return scan_run, agent_run, True


def _create_scan_agent_run(
    *,
    workspace_id: UUID,
    repository_id: UUID,
    scan_run_id: UUID,
    status: str,
) -> AgentRun:
    return AgentRun(
        workspace_id=workspace_id,
        repository_id=repository_id,
        scan_run_id=scan_run_id,
        status=status,
        current_step_label="queued" if status == AgentRunStatus.QUEUED.value else "completed",
    )


async def execute_scan_run(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    scan_id: UUID,
    provider: RepositoryProvider,
    sandbox_adapter: SandboxAdapter,
    llm_gateway: LLMGateway | None,
    settings: Settings,
    agent_run_id: UUID | None = None,
    sonar_client: SonarQubeClient | None = None,
) -> ScanRun:
    """Execute full end-to-end M5 detection + enrichment + scoring + persistence pipeline."""
    scan_run = (
        await session.execute(
            select(ScanRun).where(ScanRun.id == scan_id, ScanRun.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if scan_run is None:
        raise NotFoundError("ScanRun not found in workspace.")

    agent_run: AgentRun | None = None
    if agent_run_id is not None:
        agent_run = (
            await session.execute(
                select(AgentRun).where(
                    AgentRun.id == agent_run_id,
                    AgentRun.workspace_id == workspace_id,
                )
            )
        ).scalar_one_or_none()

    # Idempotency guard: do not double-run an already terminal scan
    if scan_run.status in {
        AgentRunStatus.COMPLETED.value,
        "PARTIAL",
        AgentRunStatus.CANCELLED.value,
    }:
        return scan_run

    workspace = (
        await session.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    repo = (
        await session.execute(
            select(Repository).where(
                Repository.id == scan_run.repository_id,
                Repository.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if workspace is None or repo is None:
        raise NotFoundError("Workspace or repository missing for scan.")

    if settings.global_kill_switch or workspace.kill_switch_active:
        now = datetime.now(UTC)
        scan_run.status = AgentRunStatus.CANCELLED.value
        scan_run.error_code = ErrorCode.POLICY_BLOCKED.value
        scan_run.error_message = "Scan cancelled by kill switch."
        scan_run.finished_at = now
        if agent_run is not None:
            agent_run.status = AgentRunStatus.CANCELLED.value
            agent_run.current_step_label = "cancelled"
            agent_run.finished_at = now
        await record_audit_event(
            session,
            workspace_id=workspace_id,
            actor_type=ActorType.SYSTEM,
            actor_id="caretaker-worker",
            action="scan.cancelled_kill_switch",
            target_type="scan_run",
            target_id=str(scan_run.id),
        )
        await session.commit()
        return scan_run

    inst = (
        await session.execute(
            select(GitHubInstallation).where(
                GitHubInstallation.id == repo.installation_id,
                GitHubInstallation.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if inst is None or inst.status != InstallationStatus.ACTIVE.value:
        now = datetime.now(UTC)
        scan_run.status = AgentRunStatus.FAILED.value
        scan_run.error_code = ErrorCode.GITHUB_PERMISSION_DENIED.value
        scan_run.error_message = "GitHub installation is inactive or missing."
        scan_run.finished_at = now
        if agent_run is not None:
            agent_run.status = AgentRunStatus.FAILED.value
            agent_run.finished_at = now
        await session.commit()
        return scan_run

    policy_row = (
        await session.execute(
            select(AutonomyPolicy).where(
                AutonomyPolicy.workspace_id == workspace_id,
                AutonomyPolicy.repository_id == repo.id,
            )
        )
    ).scalar_one_or_none()
    rules = list(
        (
            await session.execute(
                select(ExclusionRule).where(
                    ExclusionRule.workspace_id == workspace_id,
                    ExclusionRule.repository_id == repo.id,
                )
            )
        ).scalars().all()
    )
    exclusion_patterns = _active_exclusion_patterns(rules)
    if policy_row is not None:
        autonomy_policy = AutonomyPolicyInput(
            mode=AutonomyMode(policy_row.mode),
            allowed_categories=[FindingCategory(c) for c in policy_row.allowed_categories],
            max_files_per_pr=policy_row.max_files_per_pr,
            max_diff_lines=policy_row.max_diff_lines,
            max_retries=policy_row.max_retries,
            max_concurrent_runs=policy_row.max_concurrent_runs,
        )
    else:
        autonomy_policy = AutonomyPolicyInput()

    repo_tok = repository_id_var.set(str(repo.id))
    scan_tok = scan_id_var.set(str(scan_run.id))
    started_at = datetime.now(UTC)
    sandbox_start_ns = time.monotonic_ns()

    try:
        scan_run.status = AgentRunStatus.ANALYZING.value
        scan_run.started_at = started_at
        if agent_run is not None:
            agent_run.status = AgentRunStatus.ANALYZING.value
            agent_run.current_step_label = "analyzing"
            agent_run.policy_snapshot = autonomy_policy.model_dump(mode="json")
            agent_run.started_at = started_at
        await session.flush()

        read_token = await provider.mint_read_token(inst.installation_id, repo.github_repo_id)
        clone_url = f"https://github.com/{repo.owner}/{repo.name}.git"
        sandbox_manager = SandboxManager(sandbox_adapter)
        analyzer = JavaAnalyzerAdapter()

        async with sandbox_manager.managed_sandbox(run_id=str(scan_run.id)) as sbx_id:
            if agent_run is not None:
                agent_run.sandbox_id = sbx_id
            checkout_res = await sandbox_adapter.checkout_pinned_commit(
                sbx_id, clone_url, scan_run.commit_sha, read_token=read_token
            )
            if checkout_res.exit_code != 0:
                raise CaretakerError(
                    ErrorCode.SANDBOX_PROVISION_FAILED,
                    f"Repository checkout failed (exit {checkout_res.exit_code}).",
                    status_code=503,
                    retryable=True,
                )

            profile = await analyzer.build_profile(
                sbx_id, sandbox_adapter, scan_run.commit_sha, repo.default_branch
            )
            batch: AnalysisBatchResult = await analyzer.analyze_with_details(
                sbx_id,
                sandbox_adapter,
                profile,
                exclusion_patterns,
                min_line_coverage=settings.jacoco_min_line_coverage,
                min_branch_coverage=settings.jacoco_min_branch_coverage,
            )

        sandbox_seconds = max(1, int((time.monotonic_ns() - sandbox_start_ns) // 1_000_000_000))
        await _record_usage_idempotent(
            session,
            idempotency_key=f"usage:scan:{scan_run.id}:sandbox",
            workspace_id=workspace_id,
            repository_id=repo.id,
            agent_run_id=agent_run.id if agent_run else None,
            metric_type=UsageMetricType.SANDBOX_SECONDS.value,
            provider=settings.sandbox_provider,
            quantity=sandbox_seconds,
        )

        # Prioritizing phase: LLM enrichment + deterministic priority score
        scan_run.status = AgentRunStatus.PRIORITIZING.value
        if agent_run is not None:
            agent_run.status = AgentRunStatus.PRIORITIZING.value
            agent_run.current_step_label = "prioritizing"

        enriched_findings, enrich_summary = await enrich_findings_with_budget(
            batch.findings,
            llm_gateway=llm_gateway,
            settings=settings,
            llm_consent_granted=workspace.llm_consent_granted,
        )

        # M6-05: Ingest SonarQube Cloud issues alongside local Java findings if configured
        repo_settings = (
            await session.execute(
                select(RepositorySettings).where(RepositorySettings.repository_id == repo.id)
            )
        ).scalar_one_or_none()
        sonar_status = "UNAVAILABLE"
        sonar_findings_count = 0
        if repo_settings is not None and repo_settings.sonar_project_key:
            resolved_sonar = sonar_client or SonarQubeClient(settings)
            sonar_findings, sonar_status = await resolved_sonar.search_project_issues(
                repo_settings.sonar_project_key,
                branch=repo.default_branch if scan_run.pr_number is None else None,
                pull_request=scan_run.pr_number,
            )
            sonar_findings_count = len(sonar_findings)
            if sonar_findings:
                enriched_findings = [*enriched_findings, *sonar_findings]

        if enrich_summary.input_tokens > 0:
            await _record_usage_idempotent(
                session,
                idempotency_key=f"usage:scan:{scan_run.id}:llm_in",
                workspace_id=workspace_id,
                repository_id=repo.id,
                agent_run_id=agent_run.id if agent_run else None,
                metric_type=UsageMetricType.LLM_INPUT_TOKENS.value,
                provider=enrich_summary.provider,
                model=enrich_summary.model,
                quantity=enrich_summary.input_tokens,
                estimated_cost_usd=Decimal(str(enrich_summary.estimated_cost_usd)),
            )
        if enrich_summary.output_tokens > 0:
            await _record_usage_idempotent(
                session,
                idempotency_key=f"usage:scan:{scan_run.id}:llm_out",
                workspace_id=workspace_id,
                repository_id=repo.id,
                agent_run_id=agent_run.id if agent_run else None,
                metric_type=UsageMetricType.LLM_OUTPUT_TOKENS.value,
                provider=enrich_summary.provider,
                model=enrich_summary.model,
                quantity=enrich_summary.output_tokens,
            )

        sev_counts: Counter[str] = Counter()
        cat_counts: Counter[str] = Counter()
        band_counts: Counter[str] = Counter()

        await _persist_findings(
            session=session,
            workspace_id=workspace_id,
            repository_id=repo.id,
            scan_run_id=scan_run.id,
            findings=enriched_findings,
            autonomy_policy=autonomy_policy,
            sev_counts=sev_counts,
            cat_counts=cat_counts,
            band_counts=band_counts,
        )

        failed_tools = [
            o
            for o in batch.outcomes
            if o.status in {AnalyzerToolStatus.FAILED, AnalyzerToolStatus.TIMEOUT}
        ]
        passed_tools = [o for o in batch.outcomes if o.status == AnalyzerToolStatus.PASSED]

        if not passed_tools and failed_tools:
            terminal_status = AgentRunStatus.FAILED.value
        elif failed_tools or enrich_summary.status in {"PARTIAL", "SKIPPED_BUDGET"}:
            terminal_status = "PARTIAL"
        else:
            terminal_status = AgentRunStatus.COMPLETED.value

        finished_at = datetime.now(UTC)
        scan_run.status = terminal_status
        scan_run.finished_at = finished_at
        scan_run.health_summary = {
            "summary_counts": {
                "total_findings": len(enriched_findings),
                "raw_finding_count": batch.raw_finding_count,
                "by_severity": dict(sev_counts),
                "by_category": dict(cat_counts),
                "by_priority_band": dict(band_counts),
            },
            "analyzer_statuses": [o.model_dump(mode="json") for o in batch.outcomes],
            "coverage": batch.coverage.model_dump(mode="json") if batch.coverage else None,
            "enrichment": enrich_summary.model_dump(mode="json"),
            "sonarqube": {
                "project_key": repo_settings.sonar_project_key if repo_settings else None,
                "status": sonar_status,
                "ingested_count": sonar_findings_count,
            },
        }

        if agent_run is not None:
            agent_run.status = (
                AgentRunStatus.FAILED.value
                if terminal_status == AgentRunStatus.FAILED.value
                else AgentRunStatus.COMPLETED.value
            )
            agent_run.current_step_label = "completed"
            agent_run.finished_at = finished_at

        await record_audit_event(
            session,
            workspace_id=workspace_id,
            actor_type=ActorType.SYSTEM,
            actor_id="caretaker-worker",
            action="scan.completed" if terminal_status != "FAILED" else "scan.failed",
            target_type="scan_run",
            target_id=str(scan_run.id),
            metadata={
                "repository_id": str(repo.id),
                "status": terminal_status,
                "total_findings": len(enriched_findings),
                "enrichment_status": enrich_summary.status,
            },
        )
        await session.commit()
        return scan_run

    except CaretakerError as exc:
        finished_at = datetime.now(UTC)
        safe_msg = redact_secrets(exc.message)[:1000]
        scan_run.status = AgentRunStatus.FAILED.value
        scan_run.error_code = exc.code.value
        scan_run.error_message = safe_msg
        scan_run.finished_at = finished_at
        if agent_run is not None:
            agent_run.status = AgentRunStatus.FAILED.value
            agent_run.error_code = exc.code.value
            agent_run.error_message = safe_msg
            agent_run.finished_at = finished_at
        await record_audit_event(
            session,
            workspace_id=workspace_id,
            actor_type=ActorType.SYSTEM,
            actor_id="caretaker-worker",
            action="scan.failed",
            target_type="scan_run",
            target_id=str(scan_run.id),
            metadata={"error_code": exc.code.value},
        )
        await session.commit()
        return scan_run
    finally:
        repository_id_var.reset(repo_tok)
        scan_id_var.reset(scan_tok)


async def _record_usage_idempotent(
    session: AsyncSession,
    *,
    idempotency_key: str,
    workspace_id: UUID,
    repository_id: UUID | None,
    agent_run_id: UUID | None,
    metric_type: str,
    provider: str | None,
    quantity: int,
    model: str | None = None,
    estimated_cost_usd: Decimal | None = None,
) -> None:
    """Persist a UsageRecord once per idempotency_key so superstep replay never double-bills."""
    existing = (
        await session.execute(
            select(UsageRecord).where(UsageRecord.idempotency_key == idempotency_key)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return
    session.add(
        UsageRecord(
            workspace_id=workspace_id,
            repository_id=repository_id,
            agent_run_id=agent_run_id,
            idempotency_key=idempotency_key,
            metric_type=metric_type,
            provider=provider,
            model=model,
            quantity=quantity,
            estimated_cost_usd=estimated_cost_usd,
        )
    )


async def _persist_findings(
    *,
    session: AsyncSession,
    workspace_id: UUID,
    repository_id: UUID,
    scan_run_id: UUID,
    findings: list[NormalizedFinding],
    autonomy_policy: AutonomyPolicyInput,
    sev_counts: Counter[str],
    cat_counts: Counter[str],
    band_counts: Counter[str],
) -> None:
    now = datetime.now(UTC)
    existing_rows = list(
        (
            await session.execute(select(Finding).where(Finding.repository_id == repository_id))
        ).scalars().all()
    )
    existing_by_fp = {row.fingerprint: row for row in existing_rows}
    existing_occurrences = {
        occ.finding_id: occ
        for occ in (
            await session.execute(
                select(FindingOccurrence).where(FindingOccurrence.scan_run_id == scan_run_id)
            )
        ).scalars().all()
    }

    for item in findings:
        fp = item.fingerprint or ""
        if not fp:
            continue
        score_res = score_finding_priority(item, autonomy_policy=autonomy_policy)
        sev_counts[item.severity.value] += 1
        cat_counts[item.category.value] += 1
        band_counts[score_res.priority_band.value] += 1

        analyzer_ev = item.evidence.get("analyzer_evidence", item.evidence)
        llm_ev = item.evidence.get("llm_enrichment")
        occurrence_evidence: dict[str, Any] = {
            "canonical_rule_id": item.canonical_rule_id,
            "detection_source": item.detection_source,
            "also_detected_by": item.also_detected_by,
            "recommended_remediation": item.recommended_remediation,
            "priority_band": score_res.priority_band.value,
            "analyzer_evidence": analyzer_ev,
            "llm_enrichment": llm_ev,
        }

        row = existing_by_fp.get(fp)
        if row is None:
            row = Finding(
                workspace_id=workspace_id,
                repository_id=repository_id,
                fingerprint=fp,
                rule_id=item.rule_id,
                category=item.category.value,
                title=item.title,
                description=item.description,
                file_path=item.file_path,
                start_line=item.start_line,
                end_line=item.end_line,
                severity=item.severity.value,
                confidence=Decimal(f"{item.confidence:.3f}"),
                confidence_bucket=item.confidence_bucket.value,
                priority_score=Decimal(f"{score_res.priority_score:.2f}"),
                score_breakdown=score_res.score_breakdown,
                risk_tier=item.risk_tier.value,
                eligibility=score_res.eligibility.value,
                status=FindingStatus.OPEN.value,
                first_seen_at=now,
                last_seen_at=now,
            )
            session.add(row)
            await session.flush()
            existing_by_fp[fp] = row
        else:
            row.rule_id = item.rule_id
            row.category = item.category.value
            row.title = item.title
            row.description = item.description
            row.file_path = item.file_path
            row.start_line = item.start_line
            row.end_line = item.end_line
            row.severity = item.severity.value
            row.confidence = Decimal(f"{item.confidence:.3f}")
            row.confidence_bucket = item.confidence_bucket.value
            row.priority_score = Decimal(f"{score_res.priority_score:.2f}")
            row.score_breakdown = score_res.score_breakdown
            row.risk_tier = item.risk_tier.value
            row.eligibility = score_res.eligibility.value
            row.last_seen_at = now

        existing_occ = existing_occurrences.get(row.id)
        if existing_occ is None:
            occ = FindingOccurrence(
                finding_id=row.id,
                scan_run_id=scan_run_id,
                file_path=item.file_path,
                start_line=item.start_line,
                end_line=item.end_line,
                evidence_json=occurrence_evidence,
            )
            session.add(occ)
            existing_occurrences[row.id] = occ
        else:
            existing_occ.file_path = item.file_path
            existing_occ.start_line = item.start_line
            existing_occ.end_line = item.end_line
            existing_occ.evidence_json = occurrence_evidence


def to_scan_detail_response(scan: ScanRun) -> ScanDetailResponse:
    """Build ScanDetailResponse cleanly from a ScanRun ORM row."""
    hs = scan.health_summary or {}
    return ScanDetailResponse(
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
        summary_counts=dict(hs.get("summary_counts") or {}),
        analyzer_statuses=list(hs.get("analyzer_statuses") or []),
        coverage_summary=hs.get("coverage"),
        enrichment_summary=hs.get("enrichment"),
    )


def _to_finding_item(
    row: Finding,
    occ: FindingOccurrence | None = None,
) -> FindingItem:
    ev = (occ.evidence_json if occ is not None else {}) or {}
    score_float = float(row.priority_score)
    band = (
        ev.get("priority_band")
        or (row.score_breakdown or {}).get("priority_band")
        or map_score_to_band(score_float).value
    )
    return FindingItem(
        id=row.id,
        workspace_id=row.workspace_id,
        repository_id=row.repository_id,
        fingerprint=row.fingerprint,
        rule_id=row.rule_id,
        canonical_rule_id=ev.get("canonical_rule_id"),
        category=row.category,
        title=row.title,
        description=row.description,
        file_path=row.file_path,
        start_line=row.start_line,
        end_line=row.end_line,
        severity=row.severity,
        confidence=float(row.confidence),
        confidence_bucket=row.confidence_bucket,
        priority_score=score_float,
        priority_band=str(band),
        score_breakdown=dict(row.score_breakdown or {}),
        risk_tier=row.risk_tier,
        eligibility=row.eligibility,
        status=row.status,
        detection_source=ev.get("detection_source"),
        also_detected_by=list(ev.get("also_detected_by") or []),
        analyzer_evidence=dict(ev.get("analyzer_evidence") or {}),
        llm_enrichment=ev.get("llm_enrichment"),
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        updated_at=row.updated_at,
    )


async def list_scan_findings(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    scan_id: UUID,
    severity: str | None = None,
    category: str | None = None,
    priority_band: PriorityBand | None = None,
    min_priority: float | None = None,
    status: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[FindingItem], int]:
    """Return paginated, filtered, deterministically ordered findings for a scan run."""
    scan = (
        await session.execute(
            select(ScanRun).where(ScanRun.id == scan_id, ScanRun.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if scan is None:
        raise NotFoundError("ScanRun not found in workspace.")

    stmt = (
        select(Finding, FindingOccurrence)
        .join(FindingOccurrence, FindingOccurrence.finding_id == Finding.id)
        .where(
            FindingOccurrence.scan_run_id == scan_id,
            Finding.workspace_id == workspace_id,
        )
    )
    if severity:
        stmt = stmt.where(Finding.severity == severity.upper())
    if category:
        stmt = stmt.where(Finding.category == category.upper())
    if status:
        stmt = stmt.where(Finding.status == status.upper())
    if min_priority is not None:
        stmt = stmt.where(Finding.priority_score >= Decimal(f"{min_priority:.2f}"))
    if priority_band == PriorityBand.P0:
        stmt = stmt.where(Finding.priority_score >= Decimal("85.00"))
    elif priority_band == PriorityBand.P1:
        stmt = stmt.where(
            Finding.priority_score >= Decimal("70.00"),
            Finding.priority_score < Decimal("85.00"),
        )
    elif priority_band == PriorityBand.P2:
        stmt = stmt.where(
            Finding.priority_score >= Decimal("45.00"),
            Finding.priority_score < Decimal("70.00"),
        )
    elif priority_band == PriorityBand.P3:
        stmt = stmt.where(Finding.priority_score < Decimal("45.00"))

    rows = (
        await session.execute(
            stmt.order_by(Finding.priority_score.desc(), Finding.file_path.asc(), Finding.id.asc())
        )
    ).all()
    total = len(rows)
    sliced = rows[offset : offset + limit]
    return [_to_finding_item(f_row, occ_row) for f_row, occ_row in sliced], total


async def list_repository_findings(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
    severity: str | None = None,
    category: str | None = None,
    status: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[FindingItem], int]:
    """Return latest prioritized findings for a workspace-authorized repository."""
    await get_workspace_repository(session, workspace_id=workspace_id, repository_id=repository_id)
    stmt = select(Finding).where(
        Finding.workspace_id == workspace_id,
        Finding.repository_id == repository_id,
    )
    if severity:
        stmt = stmt.where(Finding.severity == severity.upper())
    if category:
        stmt = stmt.where(Finding.category == category.upper())
    if status:
        stmt = stmt.where(Finding.status == status.upper())

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = int((await session.execute(count_stmt)).scalar_one())

    findings = list(
        (
            await session.execute(
                stmt.order_by(
                    Finding.priority_score.desc(),
                    Finding.last_seen_at.desc(),
                    Finding.id.asc(),
                )
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
    )

    items: list[FindingItem] = []
    for row in findings:
        latest_occ = (
            await session.execute(
                select(FindingOccurrence)
                .where(FindingOccurrence.finding_id == row.id)
                .order_by(FindingOccurrence.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        items.append(_to_finding_item(row, latest_occ))
    return items, total

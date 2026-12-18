"""Remediation lifecycle orchestration across Policy, Tirion, Verification, and PRs."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.analysis_engine.analyzers.sonarqube import SonarQubeClient
from packages.domain.audit import record_audit_event
from packages.domain.config import Settings
from packages.domain.db.models import (
    AgentRun,
    AutonomyPolicy,
    ExclusionRule,
    Finding,
    GitHubInstallation,
    PullRequestRecord,
    Remediation,
    RemediationPlan,
    Repository,
    RepositorySettings,
    UsageRecord,
    VerificationCheck,
    VerificationRun,
    Workspace,
)
from packages.domain.enums import (
    ActorType,
    AgentRunStatus,
    AutonomyMode,
    ExclusionRuleType,
    FindingCategory,
    FindingEligibility,
    UsageMetricType,
    VerificationCheckStatus,
    VerificationStatus,
)
from packages.domain.errors import NotFoundError, PolicyBlockedError
from packages.domain.identity import issue_tirion_proxy_token
from packages.domain.interfaces import LLMGateway, RepositoryProvider, SandboxAdapter
from packages.github_integration.pr_publisher import PRPublisher, build_caretaker_branch_name
from packages.remediation.planner import generate_remediation_plan
from packages.remediation.policy import PolicyEvaluator
from packages.sandbox_adapter.tirion_adapter import (
    TirionEditRequest,
    TirionWorkerProtocol,
)
from packages.verification.runner import VerificationRunner


async def _load_repo_policy_context(
    session: AsyncSession, *, workspace_id: UUID, repository_id: UUID
) -> tuple[AutonomyPolicyInputHelper, list[str], list[str], int]:
    policy_row = (
        await session.execute(
            select(AutonomyPolicy).where(
                AutonomyPolicy.workspace_id == workspace_id,
                AutonomyPolicy.repository_id == repository_id,
            )
        )
    ).scalar_one_or_none()
    rules = list(
        (
            await session.execute(
                select(ExclusionRule).where(
                    ExclusionRule.workspace_id == workspace_id,
                    ExclusionRule.repository_id == repository_id,
                )
            )
        )
        .scalars()
        .all()
    )
    from packages.domain.schemas import AutonomyPolicyInput

    if policy_row is not None:
        policy = AutonomyPolicyInput(
            mode=AutonomyMode(policy_row.mode),
            allowed_categories=[FindingCategory(c) for c in policy_row.allowed_categories],
            max_files_per_pr=policy_row.max_files_per_pr,
            max_diff_lines=policy_row.max_diff_lines,
            max_retries=policy_row.max_retries,
            max_concurrent_runs=policy_row.max_concurrent_runs,
        )
        policy_version = policy_row.version
    else:
        policy = AutonomyPolicyInput()
        policy_version = 1

    excl_globs = [
        r.pattern for r in rules if r.enabled and r.rule_type == ExclusionRuleType.PATH_GLOB.value
    ]
    excl_rules = [
        r.pattern for r in rules if r.enabled and r.rule_type == ExclusionRuleType.RULE_ID.value
    ]
    return policy, excl_globs, excl_rules, policy_version


AutonomyPolicyInputHelper = Any


async def request_remediation(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    finding_id: UUID,
    source_commit_sha: str,
    actor_type: ActorType,
    actor_id: str,
    global_kill_switch: bool = False,
) -> tuple[Remediation, AgentRun]:
    """Create queued AgentRun + Remediation if finding passes deterministic policy gate."""
    ws = (
        await session.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    if ws is None:
        raise NotFoundError("Workspace not found.")
    if global_kill_switch or ws.kill_switch_active:
        raise PolicyBlockedError("Workspace kill switch is active.")

    finding = (
        await session.execute(
            select(Finding).where(Finding.id == finding_id, Finding.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if finding is None:
        raise NotFoundError("Finding not found in workspace.")

    policy, excl_globs, excl_rules, _ = await _load_repo_policy_context(
        session, workspace_id=workspace_id, repository_id=finding.repository_id
    )
    decision = PolicyEvaluator.evaluate_finding(
        file_path=finding.file_path,
        rule_id=finding.rule_id,
        category=finding.category,
        risk_tier=finding.risk_tier,
        confidence=float(finding.confidence),
        status=finding.status,
        policy=policy,
        exclusion_globs=excl_globs,
        excluded_rule_ids=excl_rules,
    )
    if decision.eligibility in {FindingEligibility.POLICY_BLOCKED, FindingEligibility.EXCLUDED}:
        raise PolicyBlockedError(
            decision.reason,
            details={"finding_id": str(finding.id), "matched_rules": decision.matched_rules},
        )

    repo = (
        await session.execute(
            select(Repository).where(
                Repository.id == finding.repository_id,
                Repository.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if repo is None:
        raise NotFoundError("Repository not found.")

    agent_run = AgentRun(
        workspace_id=workspace_id,
        repository_id=repo.id,
        status=AgentRunStatus.QUEUED.value,
        current_step_label="queued",
        policy_snapshot=policy.model_dump(mode="json"),
    )
    session.add(agent_run)
    await session.flush()

    remediation = Remediation(
        workspace_id=workspace_id,
        agent_run_id=agent_run.id,
        repository_id=repo.id,
        finding_id=finding.id,
        source_sha=source_commit_sha,
        branch_name=build_caretaker_branch_name(finding.id, finding.title),
        status=AgentRunStatus.QUEUED.value,
        retry_count=0,
        max_retries=policy.max_retries,
    )
    session.add(remediation)
    await session.flush()

    await record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action="remediation.requested",
        target_type="remediation",
        target_id=str(remediation.id),
        metadata={"finding_id": str(finding.id), "source_sha": source_commit_sha},
    )
    return remediation, agent_run


def _save_patch_artifact(settings: Settings, remediation_id: UUID, diff_text: str) -> str:
    base_dir = Path(settings.object_storage_local_dir) / "patches"
    base_dir.mkdir(parents=True, exist_ok=True)
    patch_file = base_dir / f"{remediation_id}.diff"
    patch_file.write_text(diff_text, encoding="utf-8")
    return str(patch_file)


def _load_patch_artifact(remediation: Remediation) -> str:
    if not remediation.patch_artifact_ref:
        return ""
    path = Path(remediation.patch_artifact_ref)
    if path.exists():
        return path.read_text(encoding="utf-8")
    return ""


async def stage_plan_and_policy(
    session: AsyncSession,
    *,
    remediation_id: UUID,
    settings: Settings,
    llm_gateway: LLMGateway | None,
) -> dict[str, Any]:
    """Superstep 1: Generate RemediationPlan and evaluate deterministically via PolicyEvaluator."""
    rem = (
        await session.execute(select(Remediation).where(Remediation.id == remediation_id))
    ).scalar_one_or_none()
    if rem is None:
        raise NotFoundError("Remediation not found.")

    existing_plan = (
        await session.execute(
            select(RemediationPlan)
            .where(RemediationPlan.remediation_id == rem.id)
            .order_by(RemediationPlan.plan_version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing_plan is not None:
        return {
            "remediation_id": str(rem.id),
            "policy_approved": existing_plan.policy_approved,
            "status": rem.status,
            "max_retries": rem.max_retries,
            "halted": not existing_plan.policy_approved,
        }

    ws = (
        await session.execute(select(Workspace).where(Workspace.id == rem.workspace_id))
    ).scalar_one()
    finding = (
        await session.execute(select(Finding).where(Finding.id == rem.finding_id))
    ).scalar_one()
    agent_run = (
        await session.execute(select(AgentRun).where(AgentRun.id == rem.agent_run_id))
    ).scalar_one()

    rem.status = AgentRunStatus.PLANNING.value
    agent_run.status = AgentRunStatus.PLANNING.value
    agent_run.current_step_label = "planning"
    agent_run.started_at = agent_run.started_at or datetime.now(UTC)

    policy, excl_globs, excl_rules, policy_version = await _load_repo_policy_context(
        session, workspace_id=rem.workspace_id, repository_id=rem.repository_id
    )
    decision = PolicyEvaluator.evaluate_finding(
        file_path=finding.file_path,
        rule_id=finding.rule_id,
        category=finding.category,
        risk_tier=finding.risk_tier,
        confidence=float(finding.confidence),
        status=finding.status,
        policy=policy,
        exclusion_globs=excl_globs,
        excluded_rule_ids=excl_rules,
    )

    plan = await generate_remediation_plan(
        finding_id=str(finding.id),
        rule_id=finding.rule_id,
        title=finding.title,
        description=finding.description,
        file_path=finding.file_path,
        risk_tier=finding.risk_tier,
        source_commit_sha=rem.source_sha,
        policy_version=policy_version,
        policy=policy,
        exclusion_globs=excl_globs,
        llm_gateway=llm_gateway,
        llm_consent_granted=ws.llm_consent_granted,
        settings=settings,
    )

    policy_approved = False
    if decision.allowed and not decision.requires_hitl_approval:
        try:
            PolicyEvaluator.validate_plan(
                plan,
                finding_file_path=finding.file_path,
                policy=policy,
                exclusion_globs=excl_globs,
            )
            policy_approved = True
        except PolicyBlockedError:
            policy_approved = False

    plan_row = RemediationPlan(
        remediation_id=rem.id,
        plan_version=1,
        plan_json=plan.model_dump(mode="json"),
        policy_approved=policy_approved,
    )
    session.add(plan_row)

    if not policy_approved:
        rem.status = AgentRunStatus.NEEDS_REVIEW.value
        agent_run.status = AgentRunStatus.NEEDS_REVIEW.value
        agent_run.current_step_label = "needs_review"
    await session.commit()

    return {
        "remediation_id": str(rem.id),
        "policy_approved": policy_approved,
        "requires_approval": decision.requires_hitl_approval,
        "status": rem.status,
        "max_retries": rem.max_retries,
        "halted": not policy_approved,
        "reason": decision.reason,
    }


async def stage_tirion_edit(
    session: AsyncSession,
    *,
    remediation_id: UUID,
    attempt: int,
    failure_feedback: str | None,
    settings: Settings,
    provider: RepositoryProvider,
    tirion_worker: TirionWorkerProtocol,
) -> dict[str, Any]:
    """Superstep 2 / Recovery: Invoke bounded Tirion coding worker inside isolated sandbox."""
    rem = (
        await session.execute(select(Remediation).where(Remediation.id == remediation_id))
    ).scalar_one_or_none()
    if rem is None:
        raise NotFoundError("Remediation not found.")
    agent_run = (
        await session.execute(select(AgentRun).where(AgentRun.id == rem.agent_run_id))
    ).scalar_one()
    plan_row = (
        await session.execute(
            select(RemediationPlan)
            .where(RemediationPlan.remediation_id == rem.id)
            .order_by(RemediationPlan.plan_version.desc())
            .limit(1)
        )
    ).scalar_one()
    if not plan_row.policy_approved:
        return {"remediation_id": str(rem.id), "halted": True, "status": rem.status}

    repo = (
        await session.execute(select(Repository).where(Repository.id == rem.repository_id))
    ).scalar_one()
    inst = (
        await session.execute(
            select(GitHubInstallation).where(GitHubInstallation.id == repo.installation_id)
        )
    ).scalar_one()
    from packages.domain.schemas import RemediationPlanContract

    plan = RemediationPlanContract.model_validate(plan_row.plan_json)
    rem.status = AgentRunStatus.RECOVERING.value if attempt > 0 else AgentRunStatus.EDITING.value
    rem.retry_count = attempt
    agent_run.status = rem.status
    agent_run.current_step_label = f"tirion_edit_attempt_{attempt}"
    await session.flush()

    prompt = (
        f"Remediate finding cleanly within allowed_paths={plan.allowed_paths}.\n"
        f"Problem: {plan.problem_statement}\n"
        f"Intended behavior: {plan.intended_behavior}\n"
        f"Edit steps: {plan.edit_steps}\n"
    )
    if failure_feedback:
        prompt += f"\nPrevious verification failed with feedback:\n{failure_feedback}\n"

    read_token = await provider.mint_read_token(inst.installation_id, repo.github_repo_id)
    proxy_ttl = min(max(plan.bounds.max_execution_seconds + 60, 60), 1800)
    proxy_token = issue_tirion_proxy_token(
        workspace_id=rem.workspace_id,
        remediation_id=rem.id,
        settings=settings,
        ttl_seconds=proxy_ttl,
    )
    edit_res = await tirion_worker.execute_bounded_edit(
        TirionEditRequest(
            run_id=str(rem.id),
            clone_url=f"https://github.com/{repo.owner}/{repo.name}.git",
            commit_sha=rem.source_sha,
            prompt=prompt,
            allowed_paths=plan.allowed_paths,
            prohibited_paths=plan.prohibited_paths,
            proxy_url=settings.tirion_llm_proxy_url,
            proxy_session_token=proxy_token,
            timeout_seconds=plan.bounds.max_execution_seconds,
            read_token=read_token,
        )
    )

    if edit_res.exit_code != 0 or edit_res.tool_errors > 0 or not edit_res.diff_text.strip():
        rem.status = AgentRunStatus.FAILED.value
        agent_run.status = AgentRunStatus.FAILED.value
        agent_run.error_message = (
            f"Tirion edit failed (exit={edit_res.exit_code}, tool_errors={edit_res.tool_errors})."
        )
        agent_run.finished_at = datetime.now(UTC)
        await session.commit()
        return {
            "remediation_id": str(rem.id),
            "attempt": attempt,
            "halted": True,
            "status": rem.status,
        }

    rem.patch_hash = hashlib.sha256(edit_res.diff_text.encode("utf-8")).hexdigest()
    rem.patch_artifact_ref = _save_patch_artifact(settings, rem.id, edit_res.diff_text)

    for metric, qty in (
        (UsageMetricType.LLM_INPUT_TOKENS.value, edit_res.input_tokens),
        (UsageMetricType.LLM_OUTPUT_TOKENS.value, edit_res.output_tokens),
    ):
        if qty > 0:
            idem = f"usage:remediation:{rem.id}:attempt:{attempt}:{metric}"
            exists = (
                await session.execute(
                    select(UsageRecord).where(UsageRecord.idempotency_key == idem)
                )
            ).scalar_one_or_none()
            if exists is None:
                session.add(
                    UsageRecord(
                        workspace_id=rem.workspace_id,
                        repository_id=rem.repository_id,
                        agent_run_id=rem.agent_run_id,
                        idempotency_key=idem,
                        metric_type=metric,
                        provider="tirion",
                        model="caretaker-proxy",
                        quantity=qty,
                        estimated_cost_usd=Decimal("0.000000"),
                    )
                )
    await session.commit()
    return {
        "remediation_id": str(rem.id),
        "attempt": attempt,
        "policy_approved": True,
        "patch_hash": rem.patch_hash,
        "edited_files": edit_res.edited_files,
        "halted": False,
        "max_retries": rem.max_retries,
    }


async def stage_verify(
    session: AsyncSession,
    *,
    remediation_id: UUID,
    attempt: int,
    settings: Settings,
    provider: RepositoryProvider,
    sandbox_adapter: SandboxAdapter,
    sonar_client: SonarQubeClient | None = None,
) -> dict[str, Any]:
    """Superstep 3: Execute offline VerificationRunner (DIFF_POLICY..BUILD) in sandbox."""
    rem = (
        await session.execute(select(Remediation).where(Remediation.id == remediation_id))
    ).scalar_one()
    agent_run = (
        await session.execute(select(AgentRun).where(AgentRun.id == rem.agent_run_id))
    ).scalar_one()
    repo = (
        await session.execute(select(Repository).where(Repository.id == rem.repository_id))
    ).scalar_one()
    inst = (
        await session.execute(
            select(GitHubInstallation).where(GitHubInstallation.id == repo.installation_id)
        )
    ).scalar_one()
    plan_row = (
        await session.execute(
            select(RemediationPlan)
            .where(RemediationPlan.remediation_id == rem.id)
            .order_by(RemediationPlan.plan_version.desc())
            .limit(1)
        )
    ).scalar_one()
    from packages.domain.schemas import RemediationPlanContract

    plan = RemediationPlanContract.model_validate(plan_row.plan_json)
    _, excl_globs, _, _ = await _load_repo_policy_context(
        session, workspace_id=rem.workspace_id, repository_id=rem.repository_id
    )

    existing_vrun = (
        await session.execute(
            select(VerificationRun).where(
                VerificationRun.remediation_id == rem.id,
                VerificationRun.attempt_number == attempt,
            )
        )
    ).scalar_one_or_none()
    if existing_vrun is not None and existing_vrun.status != VerificationStatus.RUNNING.value:
        return {
            "remediation_id": str(rem.id),
            "attempt": attempt,
            "policy_approved": True,
            "verification_status": existing_vrun.status,
            "verification_run_id": str(existing_vrun.id),
            "can_retry": existing_vrun.status == VerificationStatus.FAILED.value
            and attempt < rem.max_retries,
            "max_retries": rem.max_retries,
        }

    rem.status = AgentRunStatus.VERIFYING.value
    agent_run.status = AgentRunStatus.VERIFYING.value
    agent_run.current_step_label = f"verifying_attempt_{attempt}"

    diff_text = _load_patch_artifact(rem)
    runner = VerificationRunner(
        sandbox_adapter=sandbox_adapter,
        provider=provider,
        settings=settings,
        sonar_client=sonar_client,
    )
    outcome = await runner.run_verification(
        session=session,
        remediation_id=rem.id,
        attempt_number=attempt,
        workspace_id=rem.workspace_id,
        repository_id=rem.repository_id,
        installation_id=inst.installation_id,
        github_repo_id=repo.github_repo_id,
        owner=repo.owner,
        repo_name=repo.name,
        branch_name=rem.branch_name,
        plan=plan,
        diff_text=diff_text,
        exclusion_globs=excl_globs,
        check_sonar_gate=False,
    )

    can_retry = (
        outcome.status == VerificationStatus.FAILED
        and outcome.non_retryable_reason is None
        and attempt < rem.max_retries
    )
    if outcome.status != VerificationStatus.PASSED and not can_retry:
        rem.status = (
            AgentRunStatus.NEEDS_REVIEW.value
            if outcome.status == VerificationStatus.INCOMPLETE
            else AgentRunStatus.FAILED.value
        )
        agent_run.status = rem.status
        agent_run.error_message = outcome.failure_summary
        agent_run.finished_at = datetime.now(UTC)

    await session.commit()
    return {
        "remediation_id": str(rem.id),
        "attempt": attempt,
        "policy_approved": True,
        "verification_status": outcome.status.value,
        "verification_run_id": str(outcome.verification_run_id)
        if outcome.verification_run_id
        else None,
        "can_retry": can_retry,
        "failure_summary": outcome.failure_summary,
        "max_retries": rem.max_retries,
    }


async def stage_sonar_gate(
    session: AsyncSession,
    *,
    remediation_id: UUID,
    settings: Settings,
    provider: RepositoryProvider,
    sandbox_adapter: SandboxAdapter,
    sonar_client: SonarQubeClient | None = None,
) -> dict[str, Any]:
    """Superstep 4: Check authoritative unweakened SONAR_QUALITY_GATE."""
    rem = (
        await session.execute(select(Remediation).where(Remediation.id == remediation_id))
    ).scalar_one()
    agent_run = (
        await session.execute(select(AgentRun).where(AgentRun.id == rem.agent_run_id))
    ).scalar_one()
    repo_settings = (
        await session.execute(
            select(RepositorySettings).where(RepositorySettings.repository_id == rem.repository_id)
        )
    ).scalar_one_or_none()
    latest_vrun = (
        await session.execute(
            select(VerificationRun)
            .where(VerificationRun.remediation_id == rem.id)
            .order_by(VerificationRun.attempt_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest_vrun is None or latest_vrun.status != VerificationStatus.PASSED.value:
        return {
            "remediation_id": str(rem.id),
            "verification_status": latest_vrun.status if latest_vrun else "FAILED",
            "sonar_gate_status": "UNAVAILABLE",
            "halted": True,
        }

    existing_sonar = (
        await session.execute(
            select(VerificationCheck).where(
                VerificationCheck.verification_run_id == latest_vrun.id,
                VerificationCheck.check_type == "SONAR_QUALITY_GATE",
            )
        )
    ).scalar_one_or_none()
    if existing_sonar is not None:
        return {
            "remediation_id": str(rem.id),
            "verification_status": latest_vrun.status,
            "sonar_gate_status": existing_sonar.status,
            "halted": existing_sonar.status == VerificationCheckStatus.FAILED.value,
        }

    runner = VerificationRunner(
        sandbox_adapter=sandbox_adapter,
        provider=provider,
        settings=settings,
        sonar_client=sonar_client,
    )
    chk = await runner.record_sonar_gate_check(
        session=session,
        verification_run_id=latest_vrun.id,
        sonar_project_key=repo_settings.sonar_project_key if repo_settings else None,
        branch_name=rem.branch_name,
    )
    if chk.status == VerificationCheckStatus.FAILED:
        latest_vrun.status = VerificationStatus.FAILED.value
        rem.status = AgentRunStatus.FAILED.value
        agent_run.status = AgentRunStatus.FAILED.value
        agent_run.error_message = chk.output_summary
        agent_run.finished_at = datetime.now(UTC)

    await session.commit()
    return {
        "remediation_id": str(rem.id),
        "verification_status": latest_vrun.status,
        "sonar_gate_status": chk.status.value,
        "halted": chk.status == VerificationCheckStatus.FAILED,
    }


async def stage_publish_pr(
    session: AsyncSession,
    *,
    remediation_id: UUID,
    provider: RepositoryProvider,
) -> dict[str, Any]:
    """Superstep 5: Publish PR via PRPublisher (pre-flight checked, idempotent)."""
    rem = (
        await session.execute(select(Remediation).where(Remediation.id == remediation_id))
    ).scalar_one()
    existing_pr = (
        await session.execute(
            select(PullRequestRecord).where(PullRequestRecord.remediation_id == rem.id)
        )
    ).scalar_one_or_none()
    if existing_pr is not None:
        return {
            "remediation_id": str(rem.id),
            "status": rem.status,
            "pull_request_number": existing_pr.github_pr_number,
            "url": existing_pr.url,
        }

    diff_text = _load_patch_artifact(rem)
    publisher = PRPublisher(provider)
    pr_row = await publisher.publish_remediation_pr(
        session,
        remediation_id=rem.id,
        diff_text=diff_text,
        branch_name=rem.branch_name,
    )
    await session.commit()
    return {
        "remediation_id": str(rem.id),
        "status": rem.status,
        "pull_request_number": pr_row.github_pr_number,
        "url": pr_row.url,
    }


async def execute_remediation_pipeline(
    session: AsyncSession,
    *,
    remediation_id: UUID,
    settings: Settings,
    provider: RepositoryProvider,
    sandbox_adapter: SandboxAdapter,
    tirion_worker: TirionWorkerProtocol,
    llm_gateway: LLMGateway | None,
    sonar_client: SonarQubeClient | None = None,
) -> Remediation:
    """Execute full remediation pipeline sequentially (used in tests and direct ARQ fallback)."""
    plan_out = await stage_plan_and_policy(
        session,
        remediation_id=remediation_id,
        settings=settings,
        llm_gateway=llm_gateway,
    )
    if plan_out.get("halted"):
        return (
            await session.execute(select(Remediation).where(Remediation.id == remediation_id))
        ).scalar_one()

    max_retries = int(plan_out.get("max_retries", 2))
    failure_feedback: str | None = None
    for attempt in range(max_retries + 1):
        edit_out = await stage_tirion_edit(
            session,
            remediation_id=remediation_id,
            attempt=attempt,
            failure_feedback=failure_feedback,
            settings=settings,
            provider=provider,
            tirion_worker=tirion_worker,
        )
        if edit_out.get("halted"):
            return (
                await session.execute(select(Remediation).where(Remediation.id == remediation_id))
            ).scalar_one()

        verify_out = await stage_verify(
            session,
            remediation_id=remediation_id,
            attempt=attempt,
            settings=settings,
            provider=provider,
            sandbox_adapter=sandbox_adapter,
            sonar_client=sonar_client,
        )
        if verify_out.get("verification_status") == VerificationStatus.PASSED.value:
            break
        if not verify_out.get("can_retry"):
            return (
                await session.execute(select(Remediation).where(Remediation.id == remediation_id))
            ).scalar_one()
        failure_feedback = verify_out.get("failure_summary")

    sonar_out = await stage_sonar_gate(
        session,
        remediation_id=remediation_id,
        settings=settings,
        provider=provider,
        sandbox_adapter=sandbox_adapter,
        sonar_client=sonar_client,
    )
    if sonar_out.get("halted"):
        return (
            await session.execute(select(Remediation).where(Remediation.id == remediation_id))
        ).scalar_one()

    await stage_publish_pr(session, remediation_id=remediation_id, provider=provider)
    return (
        await session.execute(select(Remediation).where(Remediation.id == remediation_id))
    ).scalar_one()

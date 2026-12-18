"""Workspace-scoped repository connection, onboarding, settings, and exclusion services."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.domain.audit import record_audit_event
from packages.domain.db.models import (
    AutonomyPolicy,
    ExclusionRule,
    GitHubInstallation,
    Repository,
    RepositorySettings,
    Workspace,
)
from packages.domain.enums import ActorType, AutonomyMode, FindingCategory
from packages.domain.errors import ConflictError, NotFoundError, PolicyBlockedError
from packages.domain.interfaces import RepositoryMetadata
from packages.domain.schemas import (
    AutonomyPolicyInput,
    ExclusionRuleItem,
    RepositorySettingsResponse,
    RepositorySettingsUpdateRequest,
)


async def get_workspace_installation(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    installation_uuid: UUID,
) -> GitHubInstallation:
    """Fetch a GitHub installation strictly scoped to workspace_id."""
    inst = (
        await session.execute(
            select(GitHubInstallation).where(
                GitHubInstallation.id == installation_uuid,
                GitHubInstallation.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if inst is None:
        raise NotFoundError("GitHub installation not found.")
    return inst


async def get_workspace_repository(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
) -> Repository:
    """Fetch a selected repository strictly scoped to workspace_id (AT-01)."""
    repo = (
        await session.execute(
            select(Repository).where(
                Repository.id == repository_id,
                Repository.workspace_id == workspace_id,
                Repository.selected.is_(True),
            )
        )
    ).scalar_one_or_none()
    if repo is None:
        raise NotFoundError("Repository not found.")
    return repo


async def select_and_register_repository(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor_user_id: UUID,
    installation: GitHubInstallation,
    repo_meta: RepositoryMetadata,
    confirm_llm_data_consent: bool,
) -> Repository:
    """Persist an explicitly selected repository with default settings and autonomy policy."""
    if not confirm_llm_data_consent:
        raise PolicyBlockedError(
            "Explicit LLM data processing consent is required before onboarding a repository.",
            details={"field": "confirm_llm_data_consent"},
        )

    workspace = (
        await session.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    if workspace is None:
        raise NotFoundError("Workspace not found.")

    if not workspace.llm_consent_granted:
        workspace.llm_consent_granted = True
        workspace.llm_consent_at = datetime.now(UTC)

    existing = (
        await session.execute(
            select(Repository).where(Repository.github_repo_id == repo_meta.github_repo_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.workspace_id != workspace_id:
            raise ConflictError("Repository is already registered to another workspace.")
        existing.selected = True
        existing.owner = repo_meta.owner
        existing.name = repo_meta.name
        existing.default_branch = repo_meta.default_branch
        existing.primary_language = repo_meta.primary_language
        await record_audit_event(
            session,
            workspace_id=workspace_id,
            actor_type=ActorType.USER,
            actor_id=str(actor_user_id),
            action="repository.selected",
            target_type="repository",
            target_id=str(existing.id),
            metadata={"github_repo_id": repo_meta.github_repo_id, "reactivated": True},
        )
        await session.commit()
        await session.refresh(existing)
        return existing

    repo = Repository(
        workspace_id=workspace_id,
        installation_id=installation.id,
        github_repo_id=repo_meta.github_repo_id,
        owner=repo_meta.owner,
        name=repo_meta.name,
        default_branch=repo_meta.default_branch,
        primary_language=repo_meta.primary_language,
        selected=True,
        onboarding_completed=False,
    )
    session.add(repo)
    await session.flush()

    settings_row = RepositorySettings(
        repository_id=repo.id,
        pr_trigger_enabled=False,
        manual_trigger_enabled=True,
        retention_days=30,
        version=1,
    )
    policy_row = AutonomyPolicy(
        workspace_id=workspace_id,
        repository_id=repo.id,
        mode=AutonomyMode.AUTO_LOW_RISK.value,
        allowed_categories=[
            FindingCategory.CODE_QUALITY.value,
            FindingCategory.RELIABILITY.value,
            FindingCategory.TESTING.value,
        ],
        max_files_per_pr=3,
        max_diff_lines=150,
        max_retries=2,
        max_concurrent_runs=1,
        version=1,
    )
    session.add(settings_row)
    session.add(policy_row)

    await record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_type=ActorType.USER,
        actor_id=str(actor_user_id),
        action="repository.selected",
        target_type="repository",
        target_id=str(repo.id),
        metadata={
            "github_repo_id": repo_meta.github_repo_id,
            "full_name": f"{repo_meta.owner}/{repo_meta.name}",
            "default_branch": repo_meta.default_branch,
        },
    )
    await session.commit()
    await session.refresh(repo)
    return repo


async def get_repository_settings_bundle(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
) -> RepositorySettingsResponse:
    """Return repository settings, autonomy policy, and exclusion rules."""
    repo = await get_workspace_repository(
        session, workspace_id=workspace_id, repository_id=repository_id
    )
    settings_row = (
        await session.execute(
            select(RepositorySettings).where(RepositorySettings.repository_id == repo.id)
        )
    ).scalar_one_or_none()
    if settings_row is None:
        raise NotFoundError("Repository settings not found.")

    policy_row = (
        await session.execute(
            select(AutonomyPolicy).where(
                AutonomyPolicy.workspace_id == workspace_id,
                AutonomyPolicy.repository_id == repo.id,
            )
        )
    ).scalar_one_or_none()

    rule_rows = (
        await session.execute(
            select(ExclusionRule)
            .where(
                ExclusionRule.workspace_id == workspace_id,
                ExclusionRule.repository_id == repo.id,
            )
            .order_by(ExclusionRule.created_at.asc())
        )
    ).scalars().all()

    policy = (
        AutonomyPolicyInput(
            mode=AutonomyMode(policy_row.mode),
            allowed_categories=[FindingCategory(cat) for cat in policy_row.allowed_categories],
            max_files_per_pr=policy_row.max_files_per_pr,
            max_diff_lines=policy_row.max_diff_lines,
            max_retries=policy_row.max_retries,
            max_concurrent_runs=policy_row.max_concurrent_runs,
        )
        if policy_row is not None
        else AutonomyPolicyInput()
    )

    return RepositorySettingsResponse(
        repository_id=repo.id,
        onboarding_completed=repo.onboarding_completed,
        scan_schedule_cron=settings_row.scan_schedule_cron,
        pr_trigger_enabled=settings_row.pr_trigger_enabled,
        manual_trigger_enabled=settings_row.manual_trigger_enabled,
        retention_days=settings_row.retention_days,
        version=settings_row.version,
        autonomy_policy=policy,
        exclusion_rules=[
            ExclusionRuleItem(
                id=r.id,
                rule_type=r.rule_type,  # type: ignore[arg-type]
                pattern=r.pattern,
                reason=r.reason,
                enabled=r.enabled,
                created_at=r.created_at,
            )
            for r in rule_rows
        ],
        updated_at=settings_row.updated_at,
    )


async def update_repository_settings_bundle(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor_user_id: UUID,
    repository_id: UUID,
    payload: RepositorySettingsUpdateRequest,
) -> RepositorySettingsResponse:
    """Update repository settings, autonomy policy, and exclusions with optimistic locking."""
    repo = await get_workspace_repository(
        session, workspace_id=workspace_id, repository_id=repository_id
    )
    settings_row = (
        await session.execute(
            select(RepositorySettings).where(RepositorySettings.repository_id == repo.id)
        )
    ).scalar_one_or_none()
    if settings_row is None:
        raise NotFoundError("Repository settings not found.")

    if payload.version != settings_row.version:
        raise ConflictError(
            "Repository settings have been modified by another request.",
            details={"expected_version": settings_row.version, "provided_version": payload.version},
        )

    settings_row.scan_schedule_cron = payload.scan_schedule_cron
    settings_row.pr_trigger_enabled = payload.pr_trigger_enabled
    settings_row.manual_trigger_enabled = payload.manual_trigger_enabled
    settings_row.retention_days = payload.retention_days
    settings_row.version += 1

    policy_row = (
        await session.execute(
            select(AutonomyPolicy).where(
                AutonomyPolicy.workspace_id == workspace_id,
                AutonomyPolicy.repository_id == repo.id,
            )
        )
    ).scalar_one_or_none()
    if policy_row is None:
        policy_row = AutonomyPolicy(workspace_id=workspace_id, repository_id=repo.id)
        session.add(policy_row)

    policy_row.mode = payload.autonomy_policy.mode.value
    policy_row.allowed_categories = [c.value for c in payload.autonomy_policy.allowed_categories]
    policy_row.max_files_per_pr = payload.autonomy_policy.max_files_per_pr
    policy_row.max_diff_lines = payload.autonomy_policy.max_diff_lines
    policy_row.max_retries = payload.autonomy_policy.max_retries
    policy_row.max_concurrent_runs = payload.autonomy_policy.max_concurrent_runs
    policy_row.version += 1

    await session.execute(
        delete(ExclusionRule).where(
            ExclusionRule.workspace_id == workspace_id,
            ExclusionRule.repository_id == repo.id,
        )
    )
    for rule in payload.exclusion_rules:
        session.add(
            ExclusionRule(
                workspace_id=workspace_id,
                repository_id=repo.id,
                rule_type=rule.rule_type.value,
                pattern=rule.pattern,
                reason=rule.reason,
                enabled=rule.enabled,
            )
        )

    repo.onboarding_completed = True
    await record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_type=ActorType.USER,
        actor_id=str(actor_user_id),
        action="repository.settings.updated",
        target_type="repository",
        target_id=str(repo.id),
        metadata={
            "version": settings_row.version,
            "mode": policy_row.mode,
            "exclusion_count": len(payload.exclusion_rules),
        },
    )
    await session.commit()
    return await get_repository_settings_bundle(
        session, workspace_id=workspace_id, repository_id=repository_id
    )

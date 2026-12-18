"""Workspace-scoped repository reconnaissance orchestration and persistence service."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.analysis_engine.java_recon import JavaReconnaissanceAnalyzer
from packages.analysis_engine.reader import RepositoryProviderReader
from packages.domain.audit import record_audit_event
from packages.domain.db.models import (
    ExclusionRule,
    GitHubInstallation,
    RepositorySettings,
    ScanRun,
    Workspace,
)
from packages.domain.enums import (
    ActorType,
    AgentRunStatus,
    ExclusionRuleType,
    InstallationStatus,
    ScanTriggerType,
)
from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    NotFoundError,
    PolicyBlockedError,
    ValidationDomainError,
)
from packages.domain.interfaces import RepositoryProvider
from packages.domain.logging import repository_id_var, scan_id_var
from packages.domain.repository_service import get_workspace_repository
from packages.domain.schemas import RepoProfile, RepositoryProfileResponse

logger = logging.getLogger(__name__)

REPO_ONBOARDING_SCAN_PROFILE = "repo_onboarding_v1"
PROFILE_SCHEMA_VERSION = "1.0"
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def compute_exclusion_hash(rules: Sequence[ExclusionRule]) -> str:
    """Compute a deterministic SHA-256 hash over enabled repository exclusion rules."""
    canonical = [
        {"rule_type": rule.rule_type, "pattern": rule.pattern}
        for rule in sorted(
            (item for item in rules if item.enabled),
            key=lambda item: (item.rule_type, item.pattern),
        )
    ]
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_language_config_profile(
    repository_id: UUID,
    language_config: dict[str, Any],
) -> RepositoryProfileResponse | None:
    raw_profile = language_config.get("repo_profile")
    if not isinstance(raw_profile, dict):
        return None

    profile = RepoProfile.model_validate(raw_profile)
    raw_detected_at = language_config.get("detected_at")
    detected_at = (
        datetime.fromisoformat(str(raw_detected_at).replace("Z", "+00:00"))
        if raw_detected_at
        else datetime.now(UTC)
    )
    raw_scan_id = language_config.get("scan_run_id")
    scan_run_id = UUID(str(raw_scan_id)) if raw_scan_id else None
    scan_profile = str(language_config.get("scan_profile") or REPO_ONBOARDING_SCAN_PROFILE)
    return RepositoryProfileResponse(
        repository_id=repository_id,
        scan_run_id=scan_run_id,
        commit_sha=profile.commit_sha,
        scan_profile=scan_profile,
        detected_at=detected_at,
        profile=profile,
    )


def _apply_missing_recommended_exclusions(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
    existing_rules: Sequence[ExclusionRule],
    recommended_patterns: Sequence[str],
) -> list[ExclusionRule]:
    existing_keys = {(rule.rule_type, rule.pattern) for rule in existing_rules}
    added: list[ExclusionRule] = []
    for pattern in recommended_patterns:
        key = (ExclusionRuleType.PATH_GLOB.value, pattern)
        if key in existing_keys:
            continue
        row = ExclusionRule(
            workspace_id=workspace_id,
            repository_id=repository_id,
            rule_type=ExclusionRuleType.PATH_GLOB.value,
            pattern=pattern,
            reason="Recommended default exclusion from repository reconnaissance",
            enabled=True,
        )
        session.add(row)
        added.append(row)
        existing_keys.add(key)
    return added


async def run_repository_reconnaissance(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
    provider: RepositoryProvider,
    actor_type: ActorType,
    actor_id: str,
    commit_sha: str | None = None,
    branch: str | None = None,
    trigger_type: ScanTriggerType = ScanTriggerType.MANUAL,
    force_refresh: bool = False,
    apply_recommended_exclusions: bool = False,
    global_kill_switch: bool = False,
) -> RepositoryProfileResponse:
    """Run read-only reconnaissance at a pinned commit SHA and persist RepoProfile + ScanRun."""
    workspace = (
        await session.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    if workspace is None:
        raise NotFoundError("Workspace not found.")
    if global_kill_switch or workspace.kill_switch_active:
        raise PolicyBlockedError(
            "Repository analysis is paused because the kill switch is active."
        )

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

    rule_rows = list(
        (
            await session.execute(
                select(ExclusionRule).where(
                    ExclusionRule.workspace_id == workspace_id,
                    ExclusionRule.repository_id == repo.id,
                )
            )
        ).scalars().all()
    )

    target_sha = commit_sha or await provider.get_branch_head_sha(
        inst.installation_id,
        repo.github_repo_id,
        repo.owner,
        repo.name,
        branch or repo.default_branch,
    )
    if not _COMMIT_SHA_RE.match(target_sha):
        raise ValidationDomainError(
            "Resolved commit SHA is not a valid 40-character hexadecimal SHA.",
            details={"commit_sha": target_sha},
        )

    exclusion_hash = compute_exclusion_hash(rule_rows)
    existing_scan = (
        await session.execute(
            select(ScanRun).where(
                ScanRun.repository_id == repo.id,
                ScanRun.commit_sha == target_sha,
                ScanRun.scan_profile == REPO_ONBOARDING_SCAN_PROFILE,
                ScanRun.status.notin_(
                    [AgentRunStatus.FAILED.value, AgentRunStatus.CANCELLED.value]
                ),
            )
        )
    ).scalar_one_or_none()

    if (
        existing_scan is not None
        and existing_scan.status == AgentRunStatus.COMPLETED.value
        and not force_refresh
        and not apply_recommended_exclusions
    ):
        cached = _parse_language_config_profile(repo.id, settings_row.language_config or {})
        if cached is not None and cached.commit_sha == target_sha:
            return cached

    started_at = datetime.now(UTC)
    if existing_scan is not None:
        scan_run = existing_scan
        scan_run.status = AgentRunStatus.ANALYZING.value
        scan_run.trigger_type = trigger_type.value
        scan_run.exclusion_hash = exclusion_hash
        scan_run.error_code = None
        scan_run.error_message = None
        scan_run.started_at = started_at
        scan_run.finished_at = None
    else:
        scan_run = ScanRun(
            workspace_id=workspace_id,
            repository_id=repo.id,
            commit_sha=target_sha,
            scan_profile=REPO_ONBOARDING_SCAN_PROFILE,
            exclusion_hash=exclusion_hash,
            trigger_type=trigger_type.value,
            status=AgentRunStatus.ANALYZING.value,
            started_at=started_at,
        )
        session.add(scan_run)
        await session.flush()

    repo_token = repository_id_var.set(str(repo.id))
    scan_token = scan_id_var.set(str(scan_run.id))
    try:
        reader = RepositoryProviderReader(
            provider=provider,
            installation_id=inst.installation_id,
            repo_id=repo.github_repo_id,
            owner=repo.owner,
            repo_name=repo.name,
            commit_sha=target_sha,
        )
        analyzer = JavaReconnaissanceAnalyzer()
        try:
            profile = await analyzer.build_profile_from_reader(
                reader,
                commit_sha=target_sha,
                default_branch=repo.default_branch,
            )
        except CaretakerError as exc:
            scan_run.status = AgentRunStatus.FAILED.value
            scan_run.finished_at = datetime.now(UTC)
            scan_run.error_code = exc.code.value
            scan_run.error_message = exc.message
            scan_run.health_summary = {
                "kind": "repo_onboarding",
                "supported": False,
                **exc.details,
            }
            audit_action = (
                "repository.profile.unsupported"
                if exc.code == ErrorCode.REPOSITORY_UNSUPPORTED
                else "repository.profile.failed"
            )
            await record_audit_event(
                session,
                workspace_id=workspace_id,
                actor_type=actor_type,
                actor_id=actor_id,
                action=audit_action,
                target_type="repository",
                target_id=str(repo.id),
                metadata={
                    "scan_run_id": str(scan_run.id),
                    "commit_sha": target_sha,
                    "error_code": exc.code.value,
                },
            )
            await session.commit()
            raise
        except Exception:
            await session.rollback()
            raise

        detected_at = datetime.now(UTC)
        if apply_recommended_exclusions:
            added_rules = _apply_missing_recommended_exclusions(
                session,
                workspace_id=workspace_id,
                repository_id=repo.id,
                existing_rules=rule_rows,
                recommended_patterns=profile.recommended_exclusions,
            )
            if added_rules:
                settings_row.version += 1
                exclusion_hash = compute_exclusion_hash(rule_rows + added_rules)

        repo.primary_language = profile.primary_language
        settings_row.language_config = {
            "profile_version": PROFILE_SCHEMA_VERSION,
            "scan_profile": REPO_ONBOARDING_SCAN_PROFILE,
            "scan_run_id": str(scan_run.id),
            "detected_at": detected_at.isoformat(),
            "repo_profile": profile.model_dump(mode="json"),
        }

        scan_run.status = AgentRunStatus.COMPLETED.value
        scan_run.finished_at = detected_at
        scan_run.exclusion_hash = exclusion_hash
        scan_run.health_summary = {
            "kind": "repo_onboarding",
            "supported": True,
            "primary_language": profile.primary_language,
            "build_system": profile.build_system,
            "jdk_version": profile.jdk_version,
            "frameworks": profile.frameworks,
            "coverage_tool": profile.coverage_tool,
            "entry_point_count": len(profile.entry_points),
            "file_counts": profile.file_counts,
        }

        await record_audit_event(
            session,
            workspace_id=workspace_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="repository.profiled",
            target_type="repository",
            target_id=str(repo.id),
            metadata={
                "scan_run_id": str(scan_run.id),
                "commit_sha": target_sha,
                "primary_language": profile.primary_language,
                "build_system": profile.build_system,
                "frameworks": profile.frameworks,
            },
        )
        await session.commit()

        logger.info(
            "Completed read-only repository reconnaissance",
            extra={
                "event_name": "repository.profiled",
                "extra_data": {
                    "commit_sha": target_sha,
                    "build_system": profile.build_system,
                    "jdk_version": profile.jdk_version,
                    "frameworks": profile.frameworks,
                },
            },
        )

        return RepositoryProfileResponse(
            repository_id=repo.id,
            scan_run_id=scan_run.id,
            commit_sha=profile.commit_sha,
            scan_profile=REPO_ONBOARDING_SCAN_PROFILE,
            detected_at=detected_at,
            profile=profile,
        )
    finally:
        repository_id_var.reset(repo_token)
        scan_id_var.reset(scan_token)


async def get_persisted_repository_profile(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
) -> RepositoryProfileResponse:
    """Return the persisted RepoProfile from repository_settings.language_config."""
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

    parsed = _parse_language_config_profile(repo.id, settings_row.language_config or {})
    if parsed is None:
        raise NotFoundError("Repository profile has not been generated yet.")
    return parsed


async def list_repository_scans(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    repository_id: UUID,
    limit: int = 25,
) -> tuple[list[ScanRun], int]:
    """List scan runs for a workspace-scoped repository."""
    repo = await get_workspace_repository(
        session, workspace_id=workspace_id, repository_id=repository_id
    )
    filters = (ScanRun.workspace_id == workspace_id, ScanRun.repository_id == repo.id)
    total_estimate = (
        await session.execute(select(func.count()).select_from(ScanRun).where(*filters))
    ).scalar_one()
    rows = list(
        (
            await session.execute(
                select(ScanRun)
                .where(*filters)
                .order_by(ScanRun.created_at.desc(), ScanRun.id.desc())
                .limit(limit)
            )
        ).scalars().all()
    )
    return rows, int(total_estimate)


async def get_workspace_scan_run(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    scan_id: UUID,
) -> ScanRun:
    """Fetch a single scan_run strictly scoped to workspace_id (AT-01)."""
    row = (
        await session.execute(
            select(ScanRun).where(
                ScanRun.id == scan_id,
                ScanRun.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Scan run not found.")
    return row

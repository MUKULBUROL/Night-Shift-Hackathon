"""Evidence-backed GitHub PRPublisher and webhook merge state synchronization (M8-01)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.domain.audit import record_audit_event
from packages.domain.db.models import (
    AgentRun,
    Finding,
    GitHubInstallation,
    PullRequestRecord,
    Remediation,
    RemediationPlan,
    Repository,
    VerificationCheck,
    VerificationRun,
)
from packages.domain.enums import (
    ActorType,
    AgentRunStatus,
    FindingStatus,
    PullRequestState,
    VerificationCheckStatus,
    VerificationCheckType,
    VerificationStatus,
)
from packages.domain.errors import CaretakerError, ErrorCode, NotFoundError, PolicyBlockedError
from packages.domain.interfaces import PullRequestCreateRequest, RepositoryProvider
from packages.sandbox_adapter.allowlist import parse_unified_diff_paths
from packages.sandbox_adapter.mock_adapter import _apply_simple_unified_diff

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def build_caretaker_branch_name(finding_id: UUID, title: str) -> str:
    """Build deterministic non-default caretaker/<short-id>-<slug> branch name."""
    short_id = str(finding_id).replace("-", "")[:8]
    slug = _SLUG_CLEAN_RE.sub("-", title.lower()).strip("-")[:36] or "remediation"
    return f"caretaker/{short_id}-{slug}"


def build_pr_body(
    *,
    finding: Finding,
    remediation: Remediation,
    plan: RemediationPlan,
    checks: list[VerificationCheck],
    changed_files: list[str],
) -> str:
    """Construct transparent, evidence-backed PR markdown body (never auto-merged)."""
    plan_data = plan.plan_json or {}
    lines = [
        "## Codebase Caretaker Remediation",
        "",
        f"- **Finding ID:** `{finding.id}`",
        f"- **Rule:** `{finding.rule_id}` (`{finding.category}`)",
        f"- **Risk Tier:** `{finding.risk_tier}`"
        + (
            " *(Explicitly disclosed MEDIUM-risk remediation; human review required)*"
            if finding.risk_tier == "MEDIUM"
            else ""
        ),
        f"- **Pinned Source SHA:** `{remediation.source_sha}`",
        f"- **Remediation ID:** `{remediation.id}`",
        "",
        "### Problem & Intended Behavior",
        f"{plan_data.get('problem_statement', finding.title)}",
        "",
        f"**Intended Change:** {plan_data.get('intended_behavior', '')}",
        "",
        "### Changed Files",
        *[f"- `{path}`" for path in changed_files],
        "",
        "### Deterministic Verification Evidence",
        "| Check | Command / Scope | Status | Exit Code | Duration (ms) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for chk in checks:
        exit_str = str(chk.exit_code) if chk.exit_code is not None else "n/a"
        lines.append(
            f"| `{chk.check_type}` | `{chk.command_label}` | **{chk.status}** | "
            f"`{exit_str}` | {chk.duration_ms} |"
        )
    rollback_note = plan_data.get(
        "rollback_considerations",
        "Revert this branch or close the PR without merging.",
    )
    lines.extend(
        [
            "",
            "### Rollback & Safety",
            f"- {rollback_note}",
            "- Autonomous execution uses bounded Tirion + offline Docker verification; "
            "human review & merge remain mandatory.",
        ]
    )
    return "\n".join(lines)


class PRPublisher:
    """Idempotent GitHub PR publisher enforcing verification, Sonar gate, and branch safety."""

    def __init__(self, provider: RepositoryProvider) -> None:
        self._provider = provider

    async def publish_remediation_pr(
        self,
        session: AsyncSession,
        *,
        remediation_id: UUID,
        diff_text: str,
        branch_name: str | None = None,
    ) -> PullRequestRecord:
        """Validate pre-conditions, push caretaker/* branch, and persist PullRequestRecord."""
        existing_pr = (
            await session.execute(
                select(PullRequestRecord).where(PullRequestRecord.remediation_id == remediation_id)
            )
        ).scalar_one_or_none()
        if existing_pr is not None:
            return existing_pr

        rem = (
            await session.execute(select(Remediation).where(Remediation.id == remediation_id))
        ).scalar_one_or_none()
        if rem is None:
            raise NotFoundError("Remediation not found.")

        repo = (
            await session.execute(select(Repository).where(Repository.id == rem.repository_id))
        ).scalar_one_or_none()
        finding = (
            await session.execute(select(Finding).where(Finding.id == rem.finding_id))
        ).scalar_one_or_none()
        if repo is None or finding is None:
            raise NotFoundError("Repository or Finding missing for remediation.")
        if not repo.selected:
            raise PolicyBlockedError("Cannot publish PR for an unselected repository.")

        inst = (
            await session.execute(
                select(GitHubInstallation).where(GitHubInstallation.id == repo.installation_id)
            )
        ).scalar_one_or_none()
        if inst is None:
            raise NotFoundError("GitHub installation not found.")

        latest_vrun = (
            await session.execute(
                select(VerificationRun)
                .where(VerificationRun.remediation_id == rem.id)
                .order_by(VerificationRun.attempt_number.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest_vrun is None or latest_vrun.status != VerificationStatus.PASSED.value:
            raise PolicyBlockedError(
                "Refusing PR publication: verification_run.status is not PASSED.",
                details={"verification_status": latest_vrun.status if latest_vrun else None},
            )

        checks = list(
            (
                await session.execute(
                    select(VerificationCheck).where(
                        VerificationCheck.verification_run_id == latest_vrun.id
                    )
                )
            )
            .scalars()
            .all()
        )
        secret_checks = [
            c for c in checks if c.check_type == VerificationCheckType.SECRET_SCAN.value
        ]
        if not secret_checks or any(
            c.status != VerificationCheckStatus.PASSED.value for c in secret_checks
        ):
            raise PolicyBlockedError("Refusing PR publication: SECRET_SCAN has not passed.")

        sonar_checks = [
            c for c in checks if c.check_type == VerificationCheckType.SONAR_QUALITY_GATE.value
        ]
        if any(c.status == VerificationCheckStatus.FAILED.value for c in sonar_checks):
            raise PolicyBlockedError("Refusing PR publication: SONAR_QUALITY_GATE failed (AT-16).")

        target_branch = (
            branch_name or rem.branch_name or build_caretaker_branch_name(finding.id, finding.title)
        )
        if target_branch == repo.default_branch or not target_branch.startswith("caretaker/"):
            raise PolicyBlockedError(
                "Refusing PR publication to default or non-caretaker branch (AT-08).",
                details={"branch_name": target_branch, "default_branch": repo.default_branch},
            )

        plan_row = (
            await session.execute(
                select(RemediationPlan)
                .where(RemediationPlan.remediation_id == rem.id)
                .order_by(RemediationPlan.plan_version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if plan_row is None or not plan_row.policy_approved:
            raise PolicyBlockedError("Cannot publish PR without a policy-approved RemediationPlan.")

        changed_files = parse_unified_diff_paths(diff_text)
        updated_contents: dict[str, str] = {}
        for rel_path in changed_files:
            try:
                original = await self._provider.read_file(
                    inst.installation_id,
                    repo.github_repo_id,
                    repo.owner,
                    repo.name,
                    rel_path,
                    rem.source_sha,
                )
            except NotFoundError:
                original = ""
            patched = _apply_simple_unified_diff(original, diff_text, target_path=rel_path)
            if patched is None:
                raise CaretakerError(
                    ErrorCode.PR_PUBLICATION_FAILED,
                    f"Failed to materialize patched content for '{rel_path}'.",
                    status_code=500,
                )
            updated_contents[rel_path] = patched

        commit_msg = f"fix(caretaker): {finding.title[:68]}"
        head_sha = await self._provider.push_patch_branch(
            inst.installation_id,
            repo.github_repo_id,
            repo.owner,
            repo.name,
            base_sha=rem.source_sha,
            branch_name=target_branch,
            default_branch=repo.default_branch,
            file_contents=updated_contents,
            commit_message=commit_msg,
        )

        pr_body = build_pr_body(
            finding=finding,
            remediation=rem,
            plan=plan_row,
            checks=checks,
            changed_files=changed_files,
        )
        pr_info = await self._provider.create_pull_request(
            inst.installation_id,
            repo.github_repo_id,
            PullRequestCreateRequest(
                owner=repo.owner,
                repo=repo.name,
                title=f"[Codebase Caretaker] {finding.title[:80]}",
                body=pr_body,
                head_branch=target_branch,
                base_branch=repo.default_branch,
            ),
        )

        pr_record = PullRequestRecord(
            workspace_id=rem.workspace_id,
            repository_id=repo.id,
            remediation_id=rem.id,
            github_pr_number=pr_info.number,
            url=pr_info.url,
            branch_name=target_branch,
            base_branch=repo.default_branch,
            base_sha=pr_info.base_sha or rem.source_sha,
            head_sha=pr_info.head_sha or head_sha,
            state=PullRequestState.OPEN.value,
        )
        session.add(pr_record)

        rem.branch_name = target_branch
        rem.status = AgentRunStatus.COMPLETED.value

        agent_run = (
            await session.execute(select(AgentRun).where(AgentRun.id == rem.agent_run_id))
        ).scalar_one_or_none()
        if agent_run is not None:
            agent_run.status = AgentRunStatus.COMPLETED.value
            agent_run.current_step_label = "completed"
            agent_run.finished_at = datetime.now(UTC)

        await record_audit_event(
            session,
            workspace_id=rem.workspace_id,
            actor_type=ActorType.SYSTEM,
            actor_id="caretaker-pr-publisher",
            action="pull_request.published",
            target_type="pull_request",
            target_id=str(pr_info.number),
            metadata={
                "remediation_id": str(rem.id),
                "finding_id": str(finding.id),
                "branch_name": target_branch,
                "url": pr_info.url,
            },
        )
        await session.flush()
        return pr_record


async def sync_pull_request_webhook(
    session: AsyncSession,
    *,
    repository_id: UUID,
    github_pr_number: int,
    action: str,
    merged: bool,
) -> PullRequestRecord | None:
    """Sync GitHub pull_request webhook merge/close events into PullRequestRecord & Finding."""
    pr_row = (
        await session.execute(
            select(PullRequestRecord).where(
                PullRequestRecord.repository_id == repository_id,
                PullRequestRecord.github_pr_number == github_pr_number,
            )
        )
    ).scalar_one_or_none()
    if pr_row is None:
        return None

    now = datetime.now(UTC)
    if action == "closed":
        if merged:
            pr_row.state = PullRequestState.MERGED.value
            pr_row.merged_at = now
            rem = (
                await session.execute(
                    select(Remediation).where(Remediation.id == pr_row.remediation_id)
                )
            ).scalar_one_or_none()
            if rem is not None:
                finding = (
                    await session.execute(select(Finding).where(Finding.id == rem.finding_id))
                ).scalar_one_or_none()
                if finding is not None:
                    finding.status = FindingStatus.FIXED.value
                await record_audit_event(
                    session,
                    workspace_id=pr_row.workspace_id,
                    actor_type=ActorType.WEBHOOK,
                    actor_id="github-webhook",
                    action="pull_request.merged",
                    target_type="finding",
                    target_id=str(rem.finding_id),
                    metadata={"github_pr_number": github_pr_number},
                )
        else:
            pr_row.state = PullRequestState.CLOSED.value
            pr_row.closed_at = now
    elif action == "reopened":
        pr_row.state = PullRequestState.OPEN.value
        pr_row.closed_at = None

    await session.flush()
    return pr_row

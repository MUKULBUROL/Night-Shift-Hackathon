"""Security acceptance tests for AT-09, AT-10, AT-12, and AT-16 (Verification & Sonar)."""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from packages.analysis_engine.analyzers.sonarqube import SonarQubeClient
from packages.domain.db.models import (
    AgentRun,
    AutonomyPolicy,
    Finding,
    GitHubInstallation,
    Remediation,
    Repository,
    RepositorySettings,
    VerificationRun,
    Workspace,
)
from packages.domain.enums import (
    AgentRunStatus,
    AutonomyMode,
    VerificationCheckType,
    VerificationStatus,
)
from packages.domain.errors import PolicyBlockedError
from packages.domain.interfaces import SandboxExecResult
from packages.domain.schemas import (
    RemediationPlanBounds,
    RemediationPlanContract,
)
from packages.github_integration.client import MockRepositoryProvider
from packages.github_integration.pr_publisher import PRPublisher
from packages.remediation.service import execute_remediation_pipeline
from packages.sandbox_adapter.mock_adapter import MockSandboxAdapter
from packages.sandbox_adapter.tirion_adapter import MockTirionWorker
from packages.verification.runner import VerificationRunner
from tests.conftest import make_test_settings


def _plan(file_path: str, *, max_retries: int = 2) -> RemediationPlanContract:
    return RemediationPlanContract(
        plan_version="1.0",
        finding_ids=[str(uuid4())],
        source_commit_sha="a" * 40,
        policy_version=1,
        risk_tier="LOW",
        problem_statement="Null guard missing in SubscriptionService",
        root_cause_hypothesis="Nullable paymentMethod",
        intended_behavior="Add null check",
        allowed_paths=[file_path],
        prohibited_paths=["pom.xml"],
        edit_steps=["Guard null"],
        expected_side_effects="Validation error on null",
        required_checks=[
            VerificationCheckType.DIFF_POLICY,
            VerificationCheckType.SECRET_SCAN,
            VerificationCheckType.TARGETED_TESTS,
            VerificationCheckType.BUILD,
        ],
        verification_commands=["mvn test -Dtest=SubscriptionServiceTest", "mvn test-compile"],
        rollback_considerations="Revert branch",
        bounds=RemediationPlanBounds(
            max_changed_files=1, max_diff_lines=50, max_recovery_retries=max_retries
        ),
        stop_conditions=["Out of scope"],
    )


async def _seed_remediation_fixture(
    session, *, sonar_project_key: str | None = None, max_retries: int = 2
):
    ws = Workspace(name="VerifyWS", slug=f"vws-{uuid4().hex[:6]}", llm_consent_granted=True)
    session.add(ws)
    await session.flush()

    inst = GitHubInstallation(
        workspace_id=ws.id,
        installation_id=7100,
        account_login="acme",
        account_type="Organization",
        granted_permissions={"contents": "write", "pull_requests": "write"},
    )
    session.add(inst)
    await session.flush()

    repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=8100,
        owner="acme",
        name="billing",
        default_branch="main",
        selected=True,
    )
    session.add(repo)
    await session.flush()

    session.add(
        RepositorySettings(
            repository_id=repo.id,
            sonar_project_key=sonar_project_key,
        )
    )
    session.add(
        AutonomyPolicy(
            workspace_id=ws.id,
            repository_id=repo.id,
            mode=AutonomyMode.AUTO_LOW_RISK.value,
            allowed_categories=["CODE_QUALITY", "RELIABILITY", "TESTING"],
            max_files_per_pr=3,
            max_diff_lines=150,
            max_retries=max_retries,
        )
    )
    file_path = "src/main/java/com/acme/SubscriptionService.java"
    finding = Finding(
        workspace_id=ws.id,
        repository_id=repo.id,
        fingerprint=uuid4().hex + uuid4().hex,
        rule_id="JAVA_STRUCT:UNGUARDED_NULL_DEREF",
        category="RELIABILITY",
        title="Guard nullable paymentMethod",
        description="Null dereference",
        file_path=file_path,
        severity="HIGH",
        confidence=0.92,
        confidence_bucket="HIGH",
        priority_score=85.0,
        score_breakdown={},
        risk_tier="LOW",
        eligibility="ELIGIBLE",
        status="OPEN",
    )
    session.add(finding)
    await session.flush()

    ar = AgentRun(workspace_id=ws.id, repository_id=repo.id, status="QUEUED", policy_snapshot={})
    session.add(ar)
    await session.flush()

    rem = Remediation(
        workspace_id=ws.id,
        agent_run_id=ar.id,
        repository_id=repo.id,
        finding_id=finding.id,
        source_sha="a" * 40,
        branch_name="caretaker/1234-null-guard",
        status="QUEUED",
        max_retries=max_retries,
    )
    session.add(rem)
    await session.commit()
    return ws, inst, repo, finding, ar, rem


@pytest.mark.asyncio
async def test_at09_and_at10_failing_tests_block_pr_and_stop_at_max_retries(
    sqlite_async_session,
) -> None:
    """AT-09 & AT-10: Failing tests fail verification, stop at max_retries=2, and open 0 PRs."""
    _ws, _inst, _repo, finding, _ar, rem = await _seed_remediation_fixture(
        sqlite_async_session, max_retries=2
    )
    file_path = finding.file_path
    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=7100, account_login="acme")
    provider.seed_repository(
        github_repo_id=8100,
        owner="acme",
        name="billing",
        default_branch="main",
        head_commit_sha="a" * 40,
        files={file_path: "class SubscriptionService {\n  void cancel() {}\n}\n"},
    )

    sandbox = MockSandboxAdapter()
    sandbox.seed_commit(
        "https://github.com/acme/billing.git",
        "a" * 40,
        {file_path: "class SubscriptionService {\n  void cancel() {}\n}\n"},
    )
    sandbox.set_command_handler(
        lambda label, argv, env: SandboxExecResult(
            command_label=label,
            exit_code=1 if label == "targeted-tests" else 0,
            duration_ms=10,
            stdout="",
            stderr="AssertionError in SubscriptionServiceTest" if label == "targeted-tests" else "",
        )
    )

    tirion = MockTirionWorker()
    tirion.default_diff = (
        f"diff --git a/{file_path} b/{file_path}\n"
        f"--- a/{file_path}\n"
        f"+++ b/{file_path}\n"
        "@@ -1,3 +1,3 @@\n"
        " class SubscriptionService {\n"
        "-  void cancel() {}\n"
        "+  void cancel() { /* attempt */ }\n"
        " }\n"
    )

    settings = make_test_settings(sandbox_provider="mock")
    result_rem = await execute_remediation_pipeline(
        sqlite_async_session,
        remediation_id=rem.id,
        settings=settings,
        provider=provider,
        sandbox_adapter=sandbox,
        tirion_worker=tirion,
        llm_gateway=None,
    )

    assert result_rem.status == AgentRunStatus.FAILED.value
    # Attempts 0, 1, 2 => 3 total attempts (retry_count == 2 == max_retries)
    assert result_rem.retry_count == 2
    assert len(tirion.requests) == 3
    vruns = (
        (
            await sqlite_async_session.execute(
                select(VerificationRun).where(VerificationRun.remediation_id == rem.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(vruns) == 3
    assert all(v.status == VerificationStatus.FAILED.value for v in vruns)
    assert len(provider.created_prs) == 0


@pytest.mark.asyncio
async def test_at12_incomplete_checkout_reports_incomplete_honestly(sqlite_async_session) -> None:
    """AT-12: Unrunnable checkout/tests mark verification INCOMPLETE, never PASSED."""
    ws, _inst, repo, finding, _ar, rem = await _seed_remediation_fixture(sqlite_async_session)
    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=7100, account_login="acme")
    provider.seed_repository(
        github_repo_id=8100, owner="acme", name="billing", head_commit_sha="a" * 40
    )

    sandbox = MockSandboxAdapter()
    # Note: commit NOT seeded in sandbox -> checkout fails
    runner = VerificationRunner(
        sandbox_adapter=sandbox,
        provider=provider,
        settings=make_test_settings(sandbox_provider="mock"),
    )
    diff_text = (
        f"diff --git a/{finding.file_path} b/{finding.file_path}\n"
        f"--- a/{finding.file_path}\n"
        f"+++ b/{finding.file_path}\n"
        "@@ -1,1 +1,1 @@\n-old\n+new\n"
    )
    outcome = await runner.run_verification(
        session=sqlite_async_session,
        remediation_id=rem.id,
        attempt_number=0,
        workspace_id=ws.id,
        repository_id=repo.id,
        installation_id=7100,
        github_repo_id=8100,
        owner="acme",
        repo_name="billing",
        plan=_plan(finding.file_path),
        diff_text=diff_text,
        exclusion_globs=[],
    )
    assert outcome.status == VerificationStatus.INCOMPLETE


@pytest.mark.asyncio
async def test_at16_failed_sonarqube_quality_gate_blocks_pr_promotion(
    sqlite_async_session,
) -> None:
    """AT-16: SONAR_QUALITY_GATE == ERROR deterministically blocks PR publication."""
    _ws, _inst, _repo, finding, _ar, rem = await _seed_remediation_fixture(
        sqlite_async_session, sonar_project_key="acme_billing", max_retries=0
    )
    file_path = finding.file_path
    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=7100, account_login="acme")
    provider.seed_repository(
        github_repo_id=8100,
        owner="acme",
        name="billing",
        head_commit_sha="a" * 40,
        files={file_path: "class SubscriptionService {\n  void cancel() {}\n}\n"},
    )
    sandbox = MockSandboxAdapter()
    sandbox.seed_commit(
        "https://github.com/acme/billing.git",
        "a" * 40,
        {file_path: "class SubscriptionService {\n  void cancel() {}\n}\n"},
    )
    sandbox.set_command_handler(
        lambda label, argv, env: SandboxExecResult(
            command_label=label, exit_code=0, duration_ms=5, stdout="OK", stderr=""
        )
    )

    tirion = MockTirionWorker()
    tirion.default_diff = (
        f"diff --git a/{file_path} b/{file_path}\n"
        f"--- a/{file_path}\n"
        f"+++ b/{file_path}\n"
        "@@ -1,3 +1,3 @@\n"
        " class SubscriptionService {\n"
        "-  void cancel() {}\n"
        "+  void cancel() { if (true) return; }\n"
        " }\n"
    )

    def _sonar_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/qualitygates/project_status":
            return httpx.Response(
                200,
                json={
                    "projectStatus": {
                        "status": "ERROR",
                        "conditions": [
                            {"metricKey": "new_coverage", "status": "ERROR", "actualValue": "12.0"}
                        ],
                    }
                },
            )
        return httpx.Response(404)

    settings = make_test_settings(sandbox_provider="mock")
    sonar = SonarQubeClient(settings, transport=httpx.MockTransport(_sonar_handler))

    res = await execute_remediation_pipeline(
        sqlite_async_session,
        remediation_id=rem.id,
        settings=settings,
        provider=provider,
        sandbox_adapter=sandbox,
        tirion_worker=tirion,
        llm_gateway=None,
        sonar_client=sonar,
    )
    assert res.status == AgentRunStatus.FAILED.value
    assert len(provider.created_prs) == 0

    # Even direct PRPublisher invocation must block when SONAR_QUALITY_GATE failed
    with pytest.raises(PolicyBlockedError):
        await PRPublisher(provider).publish_remediation_pr(
            sqlite_async_session,
            remediation_id=rem.id,
            diff_text=tirion.default_diff,
        )

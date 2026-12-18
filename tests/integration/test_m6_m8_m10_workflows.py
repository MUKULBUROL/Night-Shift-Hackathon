"""Integration tests for M6-M10: AT-11, AT-14, AT-17, AT-18, and M8 REST APIs."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from apps.api.deps import get_db
from apps.api.main import create_app
from apps.worker.main import reconcile_interrupted_omega_runs
from apps.worker.night_shift_runner import run_night_shift_soak
from packages.agent_orchestrator.omega_client import InMemoryOmegaWorkflowClient
from packages.domain.db.models import (
    AgentRun,
    AutonomyPolicy,
    Finding,
    GitHubInstallation,
    Membership,
    Repository,
    RepositorySettings,
    User,
    Workspace,
)
from packages.domain.enums import (
    AgentRunStatus,
    AutonomyMode,
    FindingStatus,
    PullRequestState,
    WorkspaceRole,
)
from packages.domain.identity import hash_password, issue_session_token
from packages.domain.interfaces import SandboxExecResult, SandboxLimits
from packages.domain.night_shift import dispatch_scheduled_epoch_scans
from packages.github_integration.client import MockRepositoryProvider
from packages.github_integration.pr_publisher import PRPublisher, sync_pull_request_webhook
from packages.remediation.service import execute_remediation_pipeline, request_remediation
from packages.sandbox_adapter.mock_adapter import MockSandboxAdapter
from packages.sandbox_adapter.tirion_adapter import MockTirionWorker
from tests.conftest import make_test_settings, override_db_dependency


async def _seed_workspace_and_repo(session, *, cron_expr: str | None = None):
    ws = Workspace(name="M8 WS", slug=f"m8-ws-{uuid4().hex[:6]}", llm_consent_granted=True)
    session.add(ws)
    await session.flush()

    user = User(
        email=f"cto-{uuid4().hex[:6]}@acme.dev",
        display_name="CTO",
        password_hash=hash_password("TestPass123!"),
    )
    session.add(user)
    await session.flush()
    session.add(Membership(workspace_id=ws.id, user_id=user.id, role=WorkspaceRole.ADMIN.value))

    inst = GitHubInstallation(
        workspace_id=ws.id,
        installation_id=9100,
        account_login="acme-saas",
        account_type="Organization",
        granted_permissions={"contents": "write", "pull_requests": "write", "metadata": "read"},
    )
    session.add(inst)
    await session.flush()

    repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=918273645,
        owner="acme-saas",
        name="saas-subscription-billing-backend",
        default_branch="main",
        selected=True,
    )
    session.add(repo)
    await session.flush()
    session.add(
        RepositorySettings(
            repository_id=repo.id,
            scan_schedule_cron=cron_expr,
            manual_trigger_enabled=True,
            pr_trigger_enabled=True,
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
            max_retries=2,
        )
    )
    file_path = "src/main/java/com/acme/saas/SubscriptionService.java"
    finding = Finding(
        workspace_id=ws.id,
        repository_id=repo.id,
        fingerprint=uuid4().hex + uuid4().hex,
        rule_id="JAVA_STRUCT:UNGUARDED_NULL_DEREF",
        category="RELIABILITY",
        title="Guard nullable paymentMethodId",
        description="Null check required before calling getProviderId().",
        file_path=file_path,
        start_line=12,
        end_line=12,
        severity="HIGH",
        confidence=0.92,
        confidence_bucket="HIGH",
        priority_score=86.0,
        score_breakdown={"impact": 0.85, "confidence": 0.92},
        risk_tier="LOW",
        eligibility="ELIGIBLE",
        status="OPEN",
    )
    session.add(finding)
    await session.commit()
    return ws, user, inst, repo, finding


@pytest.mark.asyncio
async def test_at11_end_to_end_tirion_verify_pr_and_merge_webhook(sqlite_async_session) -> None:
    """AT-11: Verified remediation opens caretaker/* PR and merge webhook marks finding FIXED."""
    ws, user, _inst, repo, finding = await _seed_workspace_and_repo(sqlite_async_session)
    file_path = finding.file_path
    orig_source = "class SubscriptionService {\n  void cancel(String pm) { pm.trim(); }\n}\n"

    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=9100, account_login="acme-saas")
    provider.seed_repository(
        github_repo_id=918273645,
        owner="acme-saas",
        name="saas-subscription-billing-backend",
        default_branch="main",
        head_commit_sha="a" * 40,
        files={file_path: orig_source},
    )

    sandbox = MockSandboxAdapter()
    sandbox.seed_commit(
        "https://github.com/acme-saas/saas-subscription-billing-backend.git",
        "a" * 40,
        {file_path: orig_source},
    )
    sandbox.set_command_handler(
        lambda label, argv, env: SandboxExecResult(
            command_label=label, exit_code=0, duration_ms=12, stdout="PASSED", stderr=""
        )
    )

    tirion = MockTirionWorker()
    tirion.default_diff = (
        f"diff --git a/{file_path} b/{file_path}\n"
        f"--- a/{file_path}\n"
        f"+++ b/{file_path}\n"
        "@@ -1,3 +1,3 @@\n"
        " class SubscriptionService {\n"
        "-  void cancel(String pm) { pm.trim(); }\n"
        "+  void cancel(String pm) { "
        "if (pm == null) throw new IllegalArgumentException(); pm.trim(); }\n"
        " }\n"
    )

    from packages.domain.enums import ActorType

    rem, _ar = await request_remediation(
        sqlite_async_session,
        workspace_id=ws.id,
        finding_id=finding.id,
        source_commit_sha="a" * 40,
        actor_type=ActorType.USER,
        actor_id=str(user.id),
    )
    await sqlite_async_session.commit()

    settings = make_test_settings(sandbox_provider="mock")
    completed_rem = await execute_remediation_pipeline(
        sqlite_async_session,
        remediation_id=rem.id,
        settings=settings,
        provider=provider,
        sandbox_adapter=sandbox,
        tirion_worker=tirion,
        llm_gateway=None,
    )
    assert completed_rem.status == AgentRunStatus.COMPLETED.value
    assert len(provider.created_prs) == 1
    pr_info = provider.created_prs[0]
    assert "Codebase Caretaker Remediation" in provider.created_prs[0].url or pr_info.number == 1

    # Idempotent PRPublisher call does NOT create a second PR
    second_pr = await PRPublisher(provider).publish_remediation_pr(
        sqlite_async_session,
        remediation_id=rem.id,
        diff_text=tirion.default_diff,
    )
    assert len(provider.created_prs) == 1
    assert second_pr.github_pr_number == pr_info.number

    # Simulate GitHub pull_request merged webhook -> Finding transitions to FIXED
    synced = await sync_pull_request_webhook(
        sqlite_async_session,
        repository_id=repo.id,
        github_pr_number=pr_info.number,
        action="closed",
        merged=True,
    )
    await sqlite_async_session.commit()
    assert synced is not None
    assert synced.state == PullRequestState.MERGED.value
    await sqlite_async_session.refresh(finding)
    assert finding.status == FindingStatus.FIXED.value


@pytest.mark.asyncio
async def test_at14_omega_pull_the_plug_crash_recovery_reconciles_without_redo(
    sqlite_async_session, tmp_path: Path
) -> None:
    """AT-14: SIGKILL mid-step -> restart -> reap & lease recovery -> continue without redo."""
    ws, _user, _inst, repo, _finding = await _seed_workspace_and_repo(sqlite_async_session)

    omega = InMemoryOmegaWorkflowClient()
    handle = await omega.submit_workflow(
        graph_id="caretaker-scan-workflow",
        payload={
            "scan_id": "scan-1",
            "_steps": ["prepare_and_analyze", "sonar_ingest_and_triage", "complete_scan"],
        },
        idempotency_key="scan:scan-1",
        wait=False,
    )
    # Simulate SIGKILL during superstep 2 ("sonar_ingest_and_triage")
    await omega.advance_until(handle.run_id, crash_on_step="sonar_ingest_and_triage")
    assert omega.step_executions[handle.run_id] == [
        "prepare_and_analyze",
        "sonar_ingest_and_triage",
    ]

    ar = AgentRun(
        workspace_id=ws.id,
        repository_id=repo.id,
        status=AgentRunStatus.ANALYZING.value,
        omega_thread_id=handle.thread_id,
        omega_run_id=handle.run_id,
        policy_snapshot={},
    )
    sqlite_async_session.add(ar)
    await sqlite_async_session.commit()

    sandbox = MockSandboxAdapter()
    await sandbox.provision(str(ar.id), limits=SandboxLimits())

    class _SessionCtx:
        def __init__(self, s):
            self._s = s

        async def __aenter__(self):
            return self._s

        async def __aexit__(self, *args):
            return False

    resumed = await reconcile_interrupted_omega_runs(
        session_factory=lambda: _SessionCtx(sqlite_async_session),
        omega_client=omega,
        sandbox_adapter=sandbox,
        log_path=str(tmp_path / "night-shift.log"),
    )
    assert resumed == [handle.run_id]
    # Orphaned sandbox reaped on startup
    assert sandbox.active_sandbox_ids == []
    # Superstep 1 was NOT repeated; only interrupted step 2 + step 3 ran after crash
    assert omega.step_executions[handle.run_id] == [
        "prepare_and_analyze",
        "sonar_ingest_and_triage",
        "sonar_ingest_and_triage",
        "complete_scan",
    ]
    final_run = await omega.get_run(handle.run_id)
    assert final_run["status"] == "succeeded"

    # Idempotency-key deduplication returns exact same run_id
    dup = await omega.submit_workflow(
        graph_id="caretaker-scan-workflow",
        payload={"scan_id": "scan-1"},
        idempotency_key="scan:scan-1",
    )
    assert dup.run_id == handle.run_id


@pytest.mark.asyncio
async def test_at17_and_at18_epoch_dedupe_soak_and_morning_report(
    sqlite_async_session, tmp_path: Path
) -> None:
    """AT-17 & AT-18: Duplicate scheduler ticks never double-queue an epoch."""
    ws, _user, _inst, _repo, _finding = await _seed_workspace_and_repo(
        sqlite_async_session, cron_expr="*/5 * * * *"
    )
    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=9100, account_login="acme-saas")
    provider.seed_repository(
        github_repo_id=918273645,
        owner="acme-saas",
        name="saas-subscription-billing-backend",
        head_commit_sha="b" * 40,
    )

    settings = make_test_settings(
        sandbox_provider="mock",
        night_shift_log_path=str(tmp_path / "night-shift.log"),
    )
    tick_time = datetime(2026, 12, 18, 3, 10, 0, tzinfo=UTC)

    first = await dispatch_scheduled_epoch_scans(
        sqlite_async_session, provider=provider, settings=settings, now=tick_time
    )
    second = await dispatch_scheduled_epoch_scans(
        sqlite_async_session, provider=provider, settings=settings, now=tick_time
    )
    assert len(first) == 1
    assert len(second) == 0

    class _SessionCtx:
        def __init__(self, s):
            self._s = s

        async def __aenter__(self):
            return self._s

        async def __aexit__(self, *args):
            return False

    soak_res = await run_night_shift_soak(
        duration_hours=0.001,
        tick_interval_seconds=0.01,
        max_ticks=2,
        settings=settings,
        session_factory=lambda: _SessionCtx(sqlite_async_session),
        provider=provider,
        sandbox_adapter=MockSandboxAdapter(),
    )
    assert soak_res["ticks"] == 2
    assert soak_res["reports_generated"] >= 1
    assert (tmp_path / "night-shift.log").exists()
    assert (tmp_path / f"morning-report-{ws.slug}.md").exists()


@pytest.mark.asyncio
async def test_m8_product_apis_and_kill_switch_omega_cancel(sqlite_async_session) -> None:
    """Verify M8 REST APIs, HTTP Idempotency-Key, HITL approve, and Kill Switch."""
    ws, user, _inst, _repo, finding = await _seed_workspace_and_repo(sqlite_async_session)
    settings = make_test_settings(sandbox_provider="mock")
    token = issue_session_token(
        settings=settings,
        user_id=user.id,
        workspace_id=ws.id,
        role=WorkspaceRole.ADMIN,
    )

    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=9100, account_login="acme-saas")
    provider.seed_repository(
        github_repo_id=918273645,
        owner="acme-saas",
        name="saas-subscription-billing-backend",
        head_commit_sha="c" * 40,
    )

    class _FakePool:
        def __init__(self):
            self.jobs = []
            self.kv = {}

        async def enqueue_job(self, name, payload):
            self.jobs.append((name, payload))
            return type("Job", (), {"job_id": payload.get("job_id", "j1")})()

        async def get(self, k):
            return self.kv.get(k)

        async def set(self, k, v, ex=None, nx=False):
            if nx and k in self.kv:
                return False
            self.kv[k] = v
            return True

    fake_pool = _FakePool()
    omega = InMemoryOmegaWorkflowClient()
    app = create_app(
        settings,
        health_check_redis=False,
        repository_provider=provider,
        arq_pool=fake_pool,
    )
    app.state.omega_client = omega
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    headers = {"Authorization": f"Bearer {token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # GET /findings/{id} & PATCH /findings/{id}
        f_get = await client.get(f"/api/v1/findings/{finding.id}", headers=headers)
        assert f_get.status_code == 200
        assert f_get.json()["data"]["id"] == str(finding.id)

        f_patch = await client.patch(
            f"/api/v1/findings/{finding.id}",
            headers=headers,
            json={"status": "ACCEPTED"},
        )
        assert f_patch.status_code == 200
        assert f_patch.json()["data"]["status"] == "ACCEPTED"

        # Restore OPEN so remediation can be requested with Idempotency-Key
        await client.patch(
            f"/api/v1/findings/{finding.id}", headers=headers, json={"status": "OPEN"}
        )

        idem_headers = {**headers, "Idempotency-Key": "rem-req-1"}
        r1 = await client.post(
            f"/api/v1/findings/{finding.id}/remediations",
            headers=idem_headers,
            json={"source_commit_sha": "c" * 40},
        )
        r2 = await client.post(
            f"/api/v1/findings/{finding.id}/remediations",
            headers=idem_headers,
            json={"source_commit_sha": "c" * 40},
        )
        assert r1.status_code == 202
        assert r2.status_code == 202
        assert r1.json()["data"]["remediation_id"] == r2.json()["data"]["remediation_id"]
        rem_id = r1.json()["data"]["remediation_id"]
        run_id = r1.json()["data"]["agent_run_id"]

        # GET /remediations/{id}
        r_detail = await client.get(f"/api/v1/remediations/{rem_id}", headers=headers)
        assert r_detail.status_code == 200
        assert r_detail.json()["data"]["id"] == rem_id

        # Simulate NEEDS_REVIEW HITL approval -> POST /agent-runs/{id}/approve
        omega_handle = await omega.submit_workflow(
            graph_id="caretaker-remediation-workflow",
            payload={"remediation_id": rem_id},
            idempotency_key=f"hitl-{rem_id}",
        )
        omega._runs[omega_handle.run_id].interrupts.append(
            {"id": "intr-1", "status": "pending"}
        )
        ar_row = (
            await sqlite_async_session.execute(select(AgentRun).where(AgentRun.id == UUID(run_id)))
        ).scalar_one()
        ar_row.status = AgentRunStatus.NEEDS_REVIEW.value
        ar_row.omega_run_id = omega_handle.run_id
        await sqlite_async_session.commit()

        approve_resp = await client.post(
            f"/api/v1/agent-runs/{run_id}/approve",
            headers=headers,
            json={"approved": True, "note": "Looks safe"},
        )
        assert approve_resp.status_code == 200
        assert approve_resp.json()["data"]["status"] == "QUEUED"
        assert await omega.list_pending_interrupts(omega_handle.run_id) == []

        # Kill switch cancels active AgentRuns and propagates to omega_client.cancel_run
        ks_resp = await client.post(
            f"/api/v1/workspaces/{ws.id}/kill-switch",
            headers=headers,
            json={"active": True, "reason": "Safety test"},
        )
        assert ks_resp.status_code == 200
        assert omega_handle.run_id in omega.cancelled_run_ids

        # Morning Report endpoint
        mr_resp = await client.get(f"/api/v1/workspaces/{ws.id}/morning-report", headers=headers)
        assert mr_resp.status_code == 200
        assert "Codebase Caretaker Morning Report" in mr_resp.json()["data"]["markdown_summary"]

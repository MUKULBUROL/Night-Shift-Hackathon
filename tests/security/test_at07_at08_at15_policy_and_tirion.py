"""Security acceptance tests for AT-07 (Policy), AT-08 (Default Branch), AT-15 (Tirion)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from apps.api.main import create_app
from packages.domain.db.models import (
    AgentRun,
    GitHubInstallation,
    Remediation,
    RemediationPlan,
    Repository,
    UsageRecord,
    VerificationCheck,
    VerificationRun,
    Workspace,
)
from packages.domain.enums import (
    AgentRunStatus,
    AutonomyMode,
    FindingCategory,
    FindingEligibility,
    RiskTier,
    VerificationCheckStatus,
    VerificationCheckType,
    VerificationStatus,
)
from packages.domain.errors import PolicyBlockedError
from packages.domain.schemas import (
    AutonomyPolicyInput,
    RemediationPlanBounds,
    RemediationPlanContract,
)
from packages.github_integration.client import MockRepositoryProvider
from packages.github_integration.pr_publisher import PRPublisher
from packages.remediation.policy import PolicyEvaluator
from packages.sandbox_adapter.allowlist import FORBIDDEN_SANDBOX_ENV_KEYS
from packages.sandbox_adapter.tirion_adapter import (
    TirionDockerAdapter,
    TirionEditRequest,
    render_tirion_settings_toml,
)
from tests.conftest import make_test_settings, override_db_dependency


def _sample_plan(
    *, allowed_paths: list[str], risk_tier: RiskTier = RiskTier.LOW
) -> RemediationPlanContract:
    return RemediationPlanContract(
        plan_version="1.0",
        finding_ids=[str(uuid4())],
        source_commit_sha="a" * 40,
        policy_version=1,
        risk_tier=risk_tier,
        problem_statement="Guard nullable paymentMethodId before dereference.",
        root_cause_hypothesis="paymentMethodId may be null on invoice-only accounts.",
        intended_behavior="Throw BusinessValidationException when paymentMethodId is null.",
        allowed_paths=allowed_paths,
        prohibited_paths=[
            "src/main/resources/db/migration/**",
            "pom.xml",
            "sonar-project.properties",
        ],
        edit_steps=["Add null guard."],
        expected_side_effects="Localized validation exception.",
        required_checks=[
            VerificationCheckType.DIFF_POLICY,
            VerificationCheckType.SECRET_SCAN,
            VerificationCheckType.TARGETED_TESTS,
            VerificationCheckType.BUILD,
        ],
        verification_commands=["mvn test -Dtest=SubscriptionServiceTest", "mvn test-compile"],
        rollback_considerations="Revert single feature branch.",
        bounds=RemediationPlanBounds(
            max_changed_files=2, max_diff_lines=100, max_recovery_retries=2
        ),
        stop_conditions=["Out of scope edit"],
    )


def test_at07_policy_evaluator_blocks_exclusions_and_high_risk() -> None:
    """AT-07: Excluded paths, migrations, pom.xml, and HIGH-risk items cannot auto-remediate."""
    policy = AutonomyPolicyInput(mode=AutonomyMode.AUTO_LOW_RISK)

    mig_dec = PolicyEvaluator.evaluate_finding(
        file_path="src/main/resources/db/migration/V1__init.sql",
        rule_id="SQL:RULE",
        category=FindingCategory.RELIABILITY.value,
        risk_tier=RiskTier.LOW.value,
        confidence=0.95,
        status="OPEN",
        policy=policy,
        exclusion_globs=[],
    )
    assert not mig_dec.allowed
    assert mig_dec.eligibility == FindingEligibility.POLICY_BLOCKED

    high_dec = PolicyEvaluator.evaluate_finding(
        file_path="src/main/java/com/acme/security/SecurityConfig.java",
        rule_id="SEC:RULE",
        category=FindingCategory.RELIABILITY.value,
        risk_tier=RiskTier.HIGH.value,
        confidence=0.95,
        status="OPEN",
        policy=policy,
        exclusion_globs=[],
    )
    assert not high_dec.allowed
    assert high_dec.requires_hitl_approval
    assert high_dec.eligibility == FindingEligibility.NEEDS_REVIEW

    plan = _sample_plan(allowed_paths=["src/main/java/com/acme/SubscriptionService.java"])
    bad_diff = (
        "diff --git a/src/main/resources/db/migration/V1__init.sql "
        "b/src/main/resources/db/migration/V1__init.sql\n"
        "--- a/src/main/resources/db/migration/V1__init.sql\n"
        "+++ b/src/main/resources/db/migration/V1__init.sql\n"
        "@@ -1,1 +1,1 @@\n-SELECT 1;\n+SELECT 2;\n"
    )
    with pytest.raises(PolicyBlockedError):
        PolicyEvaluator.validate_diff(bad_diff, plan=plan, exclusion_globs=[])


@pytest.mark.asyncio
async def test_at08_pr_publisher_blocks_default_branch(sqlite_async_session) -> None:
    """AT-08: PRPublisher deterministically refuses to push to default_branch or non-caretaker/*."""
    ws = Workspace(name="AT08", slug=f"at08-{uuid4().hex[:6]}", llm_consent_granted=True)
    sqlite_async_session.add(ws)
    await sqlite_async_session.flush()

    inst = GitHubInstallation(
        workspace_id=ws.id,
        installation_id=7001,
        account_login="acme",
        account_type="Organization",
        granted_permissions={"contents": "write", "pull_requests": "write"},
    )
    sqlite_async_session.add(inst)
    await sqlite_async_session.flush()

    repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=8001,
        owner="acme",
        name="billing",
        default_branch="main",
        selected=True,
    )
    sqlite_async_session.add(repo)
    await sqlite_async_session.flush()

    from packages.domain.db.models import Finding

    finding = Finding(
        workspace_id=ws.id,
        repository_id=repo.id,
        fingerprint="a" * 64,
        rule_id="JAVA_STRUCT:UNGUARDED_NULL_DEREF",
        category="RELIABILITY",
        title="Guard null paymentMethod",
        description="Null guard",
        file_path="src/main/java/com/acme/SubscriptionService.java",
        severity="HIGH",
        confidence=0.9,
        confidence_bucket="HIGH",
        priority_score=85.0,
        score_breakdown={},
        risk_tier="LOW",
        eligibility="ELIGIBLE",
        status="OPEN",
    )
    sqlite_async_session.add(finding)
    await sqlite_async_session.flush()

    ar = AgentRun(
        workspace_id=ws.id,
        repository_id=repo.id,
        status=AgentRunStatus.PUBLISHING.value,
        policy_snapshot={},
    )
    sqlite_async_session.add(ar)
    await sqlite_async_session.flush()

    rem = Remediation(
        workspace_id=ws.id,
        agent_run_id=ar.id,
        repository_id=repo.id,
        finding_id=finding.id,
        source_sha="a" * 40,
        branch_name="main",
        status=AgentRunStatus.PUBLISHING.value,
    )
    sqlite_async_session.add(rem)
    await sqlite_async_session.flush()

    plan_contract = _sample_plan(allowed_paths=[finding.file_path])
    sqlite_async_session.add(
        RemediationPlan(
            remediation_id=rem.id,
            plan_version=1,
            plan_json=plan_contract.model_dump(mode="json"),
            policy_approved=True,
        )
    )
    vrun = VerificationRun(
        remediation_id=rem.id,
        attempt_number=0,
        status=VerificationStatus.PASSED.value,
        summary_json={},
    )
    sqlite_async_session.add(vrun)
    await sqlite_async_session.flush()
    sqlite_async_session.add(
        VerificationCheck(
            verification_run_id=vrun.id,
            check_type=VerificationCheckType.SECRET_SCAN.value,
            command_label="diff-secret-scan",
            status=VerificationCheckStatus.PASSED.value,
            exit_code=0,
            duration_ms=5,
        )
    )
    await sqlite_async_session.commit()

    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=7001, account_login="acme")
    provider.seed_repository(
        github_repo_id=8001,
        owner="acme",
        name="billing",
        default_branch="main",
        head_commit_sha="a" * 40,
        files={finding.file_path: "class SubscriptionService {}\n"},
    )
    publisher = PRPublisher(provider)
    valid_diff = (
        f"diff --git a/{finding.file_path} b/{finding.file_path}\n"
        f"--- a/{finding.file_path}\n"
        f"+++ b/{finding.file_path}\n"
        "@@ -1,1 +1,1 @@\n"
        "-class SubscriptionService {}\n"
        "+class SubscriptionService { /* fixed */ }\n"
    )
    with pytest.raises(PolicyBlockedError):
        await publisher.publish_remediation_pr(
            sqlite_async_session,
            remediation_id=rem.id,
            diff_text=valid_diff,
            branch_name="main",
        )
    assert len(provider.created_prs) == 0


def test_at15_tirion_container_env_and_toml_isolation() -> None:
    """AT-15: Tirion env blocks platform secrets, disables telemetry, and locks Edit scope."""
    settings = make_test_settings()
    adapter = TirionDockerAdapter(settings)
    req = TirionEditRequest(
        run_id="rem_test_1234",
        clone_url="https://github.com/acme/billing.git",
        commit_sha="a" * 40,
        prompt="Fix null check only.",
        allowed_paths=["src/main/java/com/acme/Allowed.java"],
        prohibited_paths=["pom.xml", "src/main/resources/db/migration/**"],
        proxy_url="http://host.docker.internal:8000/api/v1/internal/llm/v1",
        proxy_session_token="proxy_ws_rem",
    )
    env = adapter.build_container_env(req)
    assert not (set(env.keys()) & FORBIDDEN_SANDBOX_ENV_KEYS)
    assert env["TIRION_HOME"] == "/home/sandbox/.tirion"
    assert env["TIRION_TELEMETRY_ENABLED"] == "false"
    assert env["TIRION_TRACE_UPLOADS_ENABLED"] == "false"

    toml_cfg = render_tirion_settings_toml(req)
    assert "enabled = false" in toml_cfg
    assert "uploads_enabled = false" in toml_cfg
    assert '"Edit(src/main/java/com/acme/Allowed.java)"' in toml_cfg
    assert '"Bash(*)"' in toml_cfg
    assert 'shell = "deny"' in toml_cfg
    assert "gemini" not in toml_cfg.lower()


@pytest.mark.asyncio
async def test_at15_tirion_docker_adapter_isolation() -> None:
    """Verify TirionDockerAdapter rejects bridge net, uses askpass, settings, & git add -N."""
    import json
    from dataclasses import dataclass

    from packages.sandbox_adapter.factory import create_tirion_worker
    from packages.sandbox_adapter.tirion_adapter import MockTirionWorker

    @dataclass
    class _ExecRes:
        exit_code: int
        output: tuple[bytes, bytes]

    class _FakeSock:
        def __init__(self, target_list: list[bytes]) -> None:
            self._buf = bytearray()
            self._target = target_list

        def sendall(self, data: bytes) -> None:
            self._buf.extend(data)

        def shutdown(self, _how: int) -> None:
            return None

        def recv(self, _n: int) -> bytes:
            return b""

        def close(self) -> None:
            self._target.append(bytes(self._buf))

    class _FakeContainer:
        def __init__(self) -> None:
            self.id = "fake-tirion-cid"
            self.exec_calls: list[dict[str, object]] = []
            self.removed = False

        def exec_run(self, cmd, **kwargs):
            self.exec_calls.append({"cmd": cmd, "kwargs": kwargs})
            cmd_str = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
            if "/usr/local/bin/tirion" in cmd_str:
                payload = {
                    "schema_version": 1,
                    "outcome": {"status": "completed"},
                    "final_text": "Added NullSafeTest.java",
                    "usage": {"session": {"input_tokens": 120, "output_tokens": 45}},
                    "tools": {"errors": 0},
                    "session_id": "tirion-sess-1",
                }
                return _ExecRes(0, ((json.dumps(payload) + "\n").encode(), b""))
            if "git add -N ." in cmd_str and "git diff" in cmd_str:
                diff = (
                    "diff --git a/src/test/java/com/acme/NullSafeTest.java "
                    "b/src/test/java/com/acme/NullSafeTest.java\n"
                    "new file mode 100644\n"
                    "index 0000000..1111111\n"
                    "--- /dev/null\n"
                    "+++ b/src/test/java/com/acme/NullSafeTest.java\n"
                    "@@ -0,0 +1 @@\n"
                    "+class NullSafeTest {}\n"
                )
                return _ExecRes(0, (diff.encode(), b""))
            return _ExecRes(0, (b"", b""))

        def remove(self, force: bool = False, v: bool = False) -> None:
            self.removed = True

    class _FakeNetwork:
        def __init__(self, internal: bool) -> None:
            self.attrs = {"Internal": internal}
            self.connected: list[str] = []
            self.disconnected: list[str] = []

        def connect(self, container: _FakeContainer) -> None:
            self.connected.append(container.id)

        def disconnect(self, container: _FakeContainer, force: bool = False) -> None:
            self.disconnected.append(container.id)

    class _FakeApi:
        def __init__(self) -> None:
            self.exec_creates: list[dict[str, object]] = []
            self.written_files: list[bytes] = []

        def exec_create(self, cid, cmd, **kwargs):
            self.exec_creates.append({"cid": cid, "cmd": cmd, "kwargs": kwargs})
            return {"Id": f"exec-{len(self.exec_creates)}"}

        def exec_start(self, exec_id, **kwargs):
            return _FakeSock(self.written_files)

        def exec_inspect(self, exec_id):
            return {"ExitCode": 0}

    class _FakeDockerClient:
        def __init__(self, nets: dict[str, _FakeNetwork]) -> None:
            self._nets = nets
            self.api = _FakeApi()
            self.run_kwargs: dict[str, object] | None = None
            self.container = _FakeContainer()

        @property
        def networks(self):
            client = self

            class _Nets:
                def get(self, name: str) -> _FakeNetwork:
                    return client._nets[name]

            return _Nets()

        @property
        def containers(self):
            client = self

            class _Conts:
                def run(self, **kwargs):
                    client.run_kwargs = kwargs
                    return client.container

            return _Conts()

    req = TirionEditRequest(
        run_id="rem_test_p4",
        clone_url="https://github.com/acme/billing.git",
        commit_sha="a" * 40,
        prompt="Add unit test.",
        allowed_paths=["src/test/java/com/acme/NullSafeTest.java"],
        prohibited_paths=["pom.xml"],
        proxy_url="http://host.docker.internal:8000/api/v1/internal/llm/v1",
        proxy_session_token="jwt-test-token-value",
        read_token="ghs_fake_read_token_1234567890",
    )

    # Factory wiring check
    assert isinstance(
        create_tirion_worker(make_test_settings(tirion_enabled=False)),
        MockTirionWorker,
    )
    assert isinstance(
        create_tirion_worker(
            make_test_settings(
                tirion_enabled=True,
                tirion_sandbox_network="caretaker_tirion_internal",
            )
        ),
        TirionDockerAdapter,
    )

    # Rejects missing / bridge / non-internal network
    for bad_net in (None, "", "bridge", "host", "public_net"):
        client = _FakeDockerClient({"public_net": _FakeNetwork(internal=False)})
        adapter = TirionDockerAdapter(
            make_test_settings(
                tirion_sandbox_network=bad_net,
                sandbox_checkout_proxy_url="http://egress-proxy:3128",
            ),
            docker_client=client,
        )
        with pytest.raises(PolicyBlockedError):
            await adapter.execute_bounded_edit(req)

    # Happy path with Internal=True network
    internal_net = _FakeNetwork(internal=True)
    checkout_net = _FakeNetwork(internal=True)
    client = _FakeDockerClient(
        {
            "caretaker_tirion_internal": internal_net,
            "caretaker_checkout_internal": checkout_net,
        }
    )
    adapter = TirionDockerAdapter(
        make_test_settings(
            tirion_sandbox_network="caretaker_tirion_internal",
            sandbox_checkout_network="caretaker_checkout_internal",
            sandbox_checkout_proxy_url="http://egress-proxy:3128",
        ),
        docker_client=client,
    )
    res = await adapter.execute_bounded_edit(req)
    assert client.run_kwargs is not None
    assert client.run_kwargs["network"] == "caretaker_tirion_internal"
    assert client.run_kwargs["cap_drop"] == ["ALL"]
    assert client.run_kwargs["read_only"] is True
    assert client.container.removed is True

    # Settings staged to /home/sandbox/.tirion/config/user-settings.toml via stdin
    staged_cmds = [" ".join(e["cmd"]) for e in client.api.exec_creates]
    assert any("/home/sandbox/.tirion/config/user-settings.toml" in c for c in staged_cmds)
    assert any(".askpass" in c for c in staged_cmds)
    # Secret read_token NEVER appears in exec_create argv or container env
    assert all(req.read_token not in c for c in staged_cmds)
    assert req.read_token not in json.dumps(client.run_kwargs["environment"])

    # Checkout used GIT_ASKPASS and HTTPS_PROXY, then cleaned .askpass & checkout net
    exec_strs = [str(c["cmd"]) for c in client.container.exec_calls]
    assert any("git fetch" in s for s in exec_strs)
    assert any("rm" in s and ".askpass" in s for s in exec_strs)
    assert any("git add -N ." in s and "git diff" in s for s in exec_strs)
    assert checkout_net.disconnected == ["fake-tirion-cid"]
    assert res.edited_files == ["src/test/java/com/acme/NullSafeTest.java"]
    assert res.input_tokens == 120
    assert res.output_tokens == 45


@pytest.mark.asyncio
async def test_at15_internal_llm_proxy_enforces_consent_and_scrubs_secrets(
    sqlite_async_session,
) -> None:
    """AT-15 / ADR-016: Tirion LLM proxy enforces consent and rejects unauthenticated calls."""
    ws = Workspace(name="ProxyWS", slug=f"proxy-{uuid4().hex[:6]}", llm_consent_granted=False)
    sqlite_async_session.add(ws)
    await sqlite_async_session.flush()
    inst = GitHubInstallation(
        workspace_id=ws.id,
        installation_id=7002,
        account_login="acme",
        account_type="Organization",
        granted_permissions={},
    )
    sqlite_async_session.add(inst)
    await sqlite_async_session.flush()
    repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=8002,
        owner="acme",
        name="billing",
        default_branch="main",
        selected=True,
    )
    sqlite_async_session.add(repo)
    await sqlite_async_session.flush()
    from packages.domain.db.models import Finding

    finding = Finding(
        workspace_id=ws.id,
        repository_id=repo.id,
        fingerprint="b" * 64,
        rule_id="R1",
        category="CODE_QUALITY",
        title="Title",
        description="Desc",
        file_path="src/A.java",
        severity="LOW",
        confidence=0.9,
        confidence_bucket="HIGH",
        priority_score=50.0,
        score_breakdown={},
        risk_tier="LOW",
        eligibility="ELIGIBLE",
        status="OPEN",
    )
    sqlite_async_session.add(finding)
    await sqlite_async_session.flush()
    ar = AgentRun(workspace_id=ws.id, repository_id=repo.id, status="EDITING", policy_snapshot={})
    sqlite_async_session.add(ar)
    await sqlite_async_session.flush()
    rem = Remediation(
        workspace_id=ws.id,
        agent_run_id=ar.id,
        repository_id=repo.id,
        finding_id=finding.id,
        source_sha="a" * 40,
        status="EDITING",
    )
    sqlite_async_session.add(rem)
    await sqlite_async_session.commit()

    from apps.api.deps import get_db

    settings = make_test_settings(llm_provider="mock")
    app = create_app(settings, health_check_redis=False)
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    from packages.domain.identity import issue_tirion_proxy_token

    proxy_token = issue_tirion_proxy_token(
        workspace_id=ws.id, remediation_id=rem.id, settings=settings
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Unauthenticated internal call rejected
        bad_internal = await client.post(f"/api/v1/internal/scans/{uuid4()}/sonar-triage")
        assert bad_internal.status_code == 401

        # Forged legacy predictable token format is rejected
        forged = await client.post(
            "/api/v1/internal/llm/v1/chat/completions",
            headers={"Authorization": f"Bearer proxy_{ws.id}_{rem.id}"},
            json={"messages": [{"role": "user", "content": "Fix bug"}]},
        )
        assert forged.status_code == 401

        # Proxy rejects when llm_consent_granted == False
        no_consent = await client.post(
            "/api/v1/internal/llm/v1/chat/completions",
            headers={"Authorization": f"Bearer {proxy_token}"},
            json={"messages": [{"role": "user", "content": "Fix bug"}]},
        )
        assert no_consent.status_code == 422

        # Grant consent and verify proxy responds cleanly and meters UsageRecord
        ws.llm_consent_granted = True
        await sqlite_async_session.commit()
        ok_resp = await client.post(
            "/api/v1/internal/llm/v1/chat/completions",
            headers={"Authorization": f"Bearer {proxy_token}"},
            json={"messages": [{"role": "user", "content": "Fix bug"}]},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["object"] == "chat.completion"

        responses_ok = await client.post(
            "/api/v1/internal/llm/v1/responses",
            headers={"Authorization": f"Bearer {proxy_token}"},
            json={"input": "Fix null check"},
        )
        assert responses_ok.status_code == 200
        assert responses_ok.json()["object"] == "response"
        assert responses_ok.json()["output"][0]["content"][0]["text"]

        from sqlalchemy import select

        usage_rows = (
            await sqlite_async_session.execute(
                select(UsageRecord).where(UsageRecord.workspace_id == ws.id)
            )
        ).scalars().all()
        assert len(usage_rows) >= 2


@pytest.mark.asyncio
async def test_at15_internal_llm_proxy_rejects_forged_expired_unauthorized_and_overbudget(
    sqlite_async_session,
) -> None:
    """Verify Tirion proxy cryptographic auth, scope, expiry, kill switch, and budget caps."""
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    import jwt

    from apps.api.deps import get_db
    from packages.domain.db.models import Finding
    from packages.domain.enums import UsageMetricType
    from packages.domain.identity import issue_tirion_proxy_token

    ws1 = Workspace(name="ProxySec1", slug=f"psec1-{uuid4().hex[:6]}", llm_consent_granted=True)
    ws2 = Workspace(name="ProxySec2", slug=f"psec2-{uuid4().hex[:6]}", llm_consent_granted=True)
    sqlite_async_session.add(ws1)
    sqlite_async_session.add(ws2)
    await sqlite_async_session.flush()
    inst = GitHubInstallation(
        workspace_id=ws1.id,
        installation_id=7099,
        account_login="acme",
        account_type="Organization",
        granted_permissions={},
    )
    sqlite_async_session.add(inst)
    await sqlite_async_session.flush()
    repo = Repository(
        workspace_id=ws1.id,
        installation_id=inst.id,
        github_repo_id=8099,
        owner="acme",
        name="sec",
        default_branch="main",
        selected=True,
    )
    sqlite_async_session.add(repo)
    await sqlite_async_session.flush()
    finding = Finding(
        workspace_id=ws1.id,
        repository_id=repo.id,
        fingerprint="c" * 64,
        rule_id="R2",
        category="CODE_QUALITY",
        title="Title",
        description="Desc",
        file_path="src/B.java",
        severity="LOW",
        confidence=0.9,
        confidence_bucket="HIGH",
        priority_score=40.0,
        score_breakdown={},
        risk_tier="LOW",
        eligibility="ELIGIBLE",
        status="OPEN",
    )
    sqlite_async_session.add(finding)
    await sqlite_async_session.flush()
    ar = AgentRun(workspace_id=ws1.id, repository_id=repo.id, status="EDITING", policy_snapshot={})
    sqlite_async_session.add(ar)
    await sqlite_async_session.flush()
    rem = Remediation(
        workspace_id=ws1.id,
        agent_run_id=ar.id,
        repository_id=repo.id,
        finding_id=finding.id,
        source_sha="b" * 40,
        status="EDITING",
    )
    sqlite_async_session.add(rem)
    await sqlite_async_session.commit()

    settings = make_test_settings(llm_provider="mock", workspace_daily_token_limit=500)
    app = create_app(settings, health_check_redis=False)
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    wrong_key_jwt = jwt.encode(
        {
            "sub": str(rem.id),
            "workspace_id": str(ws1.id),
            "remediation_id": str(rem.id),
            "purpose": "tirion_llm_proxy",
            "jti": uuid4().hex,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        settings.session_signing_key.get_secret_value(),
        algorithm="HS256",
    )
    expired_token = issue_tirion_proxy_token(
        workspace_id=ws1.id, remediation_id=rem.id, settings=settings, ttl_seconds=-10
    )
    cross_ws_token = issue_tirion_proxy_token(
        workspace_id=ws2.id, remediation_id=rem.id, settings=settings
    )
    valid_token = issue_tirion_proxy_token(
        workspace_id=ws1.id, remediation_id=rem.id, settings=settings
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Missing / invalid auth header
        assert (
            await client.post(
                "/api/v1/internal/llm/v1/responses",
                json={"input": "hello"},
            )
        ).status_code == 401
        assert (
            await client.post(
                "/api/v1/internal/llm/v1/responses",
                headers={"Authorization": "Basic abc"},
                json={"input": "hello"},
            )
        ).status_code == 401

        # Wrong key, expired, cross-workspace
        for bad_tok in (wrong_key_jwt, expired_token, cross_ws_token, f"proxy_{ws1.id}_{rem.id}"):
            resp = await client.post(
                "/api/v1/internal/llm/v1/responses",
                headers={"Authorization": f"Bearer {bad_tok}"},
                json={"input": "hello"},
            )
            assert resp.status_code == 401

        # Kill switch blocks authorized proxy requests
        ws1.kill_switch_active = True
        await sqlite_async_session.commit()
        assert (
            await client.post(
                "/api/v1/internal/llm/v1/responses",
                headers={"Authorization": f"Bearer {valid_token}"},
                json={"input": "hello"},
            )
        ).status_code == 422
        ws1.kill_switch_active = False
        await sqlite_async_session.commit()

        # Exceeding workspace daily token budget returns 429 BUDGET_EXCEEDED
        sqlite_async_session.add(
            UsageRecord(
                workspace_id=ws1.id,
                repository_id=repo.id,
                agent_run_id=ar.id,
                idempotency_key=f"usage:seed:{uuid4().hex}",
                metric_type=UsageMetricType.LLM_INPUT_TOKENS.value,
                provider="mock",
                model="mock-v1",
                quantity=600,
                estimated_cost_usd=Decimal("0.010000"),
            )
        )
        await sqlite_async_session.commit()
        over_budget = await client.post(
            "/api/v1/internal/llm/v1/responses",
            headers={"Authorization": f"Bearer {valid_token}"},
            json={"input": "hello"},
        )
        assert over_budget.status_code == 429

        # Terminal remediation state is rejected
        rem.status = "COMPLETED"
        await sqlite_async_session.commit()
        terminal = await client.post(
            "/api/v1/internal/llm/v1/responses",
            headers={"Authorization": f"Bearer {valid_token}"},
            json={"input": "hello"},
        )
        assert terminal.status_code == 401

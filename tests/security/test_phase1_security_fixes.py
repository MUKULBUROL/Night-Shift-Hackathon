"""Phase 1 M5-blocking security and reliability regression tests."""

from __future__ import annotations

import hashlib
import hmac
import json
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from apps.api.deps import get_db
from apps.api.main import create_app
from packages.domain.config import Settings
from packages.domain.db.models import (
    GitHubInstallation,
    Membership,
    Repository,
    User,
    WebhookDelivery,
    Workspace,
)
from packages.domain.enums import InstallationStatus, WorkspaceRole
from packages.domain.errors import CaretakerError, ErrorCode, PolicyBlockedError
from packages.domain.identity import hash_password, issue_session_token
from packages.domain.interfaces import SandboxLimits
from packages.github_integration.client import GitHubRepositoryProvider, MockRepositoryProvider
from packages.sandbox_adapter.allowlist import validate_checkout_proxy_url, validate_egress_ip
from packages.sandbox_adapter.docker_adapter import DockerSandboxAdapter
from tests.conftest import make_test_settings, override_db_dependency


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _generate_rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


@pytest.mark.asyncio
async def test_callback_state_mandatory_and_single_use(sqlite_async_session) -> None:
    ws = Workspace(name="Acme", slug="acme-state")
    user = User(
        email="owner@acme.io",
        display_name="Owner",
        password_hash=hash_password("strong-pass-123"),
    )
    sqlite_async_session.add(ws)
    sqlite_async_session.add(user)
    await sqlite_async_session.flush()
    sqlite_async_session.add(
        Membership(workspace_id=ws.id, user_id=user.id, role=WorkspaceRole.ADMIN.value)
    )
    await sqlite_async_session.commit()

    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=1001, account_login="acme")
    settings = make_test_settings()
    app = create_app(settings=settings, health_check_redis=False, repository_provider=provider)
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)
    token = issue_session_token(
        user_id=user.id, workspace_id=ws.id, role=WorkspaceRole.ADMIN, settings=settings
    )
    headers = {"Authorization": f"Bearer {token}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Missing state must be rejected cleanly
        missing = await client.post(
            "/api/v1/github/installations/callback",
            json={"installation_id": 1001},
            headers=headers,
        )
        assert missing.status_code == 422

        # 2. Wrong purpose token rejected
        wrong_purpose = jwt.encode(
            {
                "purpose": "other_purpose",
                "workspace_id": str(ws.id),
                "user_id": str(user.id),
                "jti": "j1",
                "exp": 4102444800,
            },
            settings.session_signing_key.get_secret_value(),
            algorithm="HS256",
        )
        wrong = await client.post(
            "/api/v1/github/installations/callback",
            json={"installation_id": 1001, "state": wrong_purpose},
            headers=headers,
        )
        assert wrong.status_code == 403

        # 3. Valid state succeeds once, replay rejected with 403
        st_resp = await client.get("/api/v1/github/installations/state", headers=headers)
        state = st_resp.json()["data"]["state"]
        ok = await client.post(
            "/api/v1/github/installations/callback",
            json={"installation_id": 1001, "state": state},
            headers=headers,
        )
        assert ok.status_code == 200

        replayed = await client.post(
            "/api/v1/github/installations/callback",
            json={"installation_id": 1001, "state": state},
            headers=headers,
        )
        assert replayed.status_code == 403


@pytest.mark.asyncio
async def test_github_client_single_repo_token_scoping_and_transport_errors(tmp_path) -> None:
    pem_file = tmp_path / "app.pem"
    pem_file.write_text(_generate_rsa_pem(), encoding="utf-8")
    settings = make_test_settings(
        github_app_id=4242,
        github_app_private_key_path=str(pem_file),
    )

    token_bodies: list[dict[str, object]] = []
    sha = "a" * 40

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/77/access_tokens":
            token_bodies.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(201, json={"token": "ghs_single_repo_123"})
        if request.url.path == "/repos/acme/demo/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": sha}})
        if request.url.path == f"/repos/acme/demo/commits/{sha}":
            return httpx.Response(
                200,
                json={"sha": sha, "commit": {"message": "init", "author": {"name": "dev"}}},
            )
        return httpx.Response(404)

    provider = GitHubRepositoryProvider(settings, transport=httpx.MockTransport(handler))
    head = await provider.get_branch_head_sha(77, 100, "acme", "demo", "main")
    assert head == sha
    assert token_bodies[-1]["repository_ids"] == [100]

    commit = await provider.get_commit(77, 100, "acme", "demo", sha)
    assert commit.sha == sha
    assert token_bodies[-1]["repository_ids"] == [100]

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection reset", request=request)

    broken = GitHubRepositoryProvider(settings, transport=httpx.MockTransport(failing_handler))
    with pytest.raises(CaretakerError) as exc_info:
        await broken.get_installation(77)
    assert exc_info.value.code == ErrorCode.SERVICE_UNAVAILABLE


@pytest.mark.asyncio
async def test_webhook_requires_real_queue_and_handles_installation_events(
    sqlite_async_session,
) -> None:
    ws = Workspace(name="Acme", slug="acme-wh")
    sqlite_async_session.add(ws)
    await sqlite_async_session.flush()
    inst = GitHubInstallation(
        workspace_id=ws.id,
        installation_id=1001,
        account_login="acme",
        account_type="Organization",
    )
    sqlite_async_session.add(inst)
    await sqlite_async_session.flush()
    repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=9001,
        owner="acme",
        name="service",
        default_branch="main",
        selected=True,
    )
    sqlite_async_session.add(repo)
    await sqlite_async_session.commit()

    class _DownPool:
        async def enqueue_job(self, _fn: str, _payload: dict) -> object:
            raise ConnectionError("redis down")

    class _UpPool:
        def __init__(self) -> None:
            self.jobs: list[tuple[str, dict]] = []

        async def enqueue_job(self, fn: str, payload: dict) -> object:
            self.jobs.append((fn, payload))
            return SimpleNamespace(job_id="arq_job_1")

    secret = "super-secret-webhook-key"
    settings = make_test_settings(github_webhook_secret=secret)

    # 1. Queue failure must return 503 and MUST NOT mark delivery PROCESSED
    down_app = create_app(
        settings=settings,
        health_check_redis=False,
        repository_provider=MockRepositoryProvider(),
        arq_pool=_DownPool(),
    )
    down_app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    pr_body = json.dumps(
        {
            "action": "opened",
            "installation": {"id": 1001},
            "repository": {"id": 9001},
            "pull_request": {"number": 12, "head": {"sha": "b" * 40}},
        }
    ).encode("utf-8")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=down_app), base_url="http://test"
    ) as client:
        fail_resp = await client.post(
            "/api/v1/webhooks/github",
            content=pr_body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-retryable-1",
                "X-Hub-Signature-256": _sign(pr_body, secret),
            },
        )
        assert fail_resp.status_code == 503
        deliveries = (
            await sqlite_async_session.execute(WebhookDelivery.__table__.select())
        ).all()
        assert len(deliveries) == 0

    # 2. Retry same delivery when Redis is healthy -> succeeds and enqueues
    up_pool = _UpPool()
    up_app = create_app(
        settings=settings,
        health_check_redis=False,
        repository_provider=MockRepositoryProvider(),
        arq_pool=up_pool,
    )
    up_app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=up_app), base_url="http://test"
    ) as client:
        ok_resp = await client.post(
            "/api/v1/webhooks/github",
            content=pr_body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-retryable-1",
                "X-Hub-Signature-256": _sign(pr_body, secret),
            },
        )
        assert ok_resp.status_code == 202
        assert ok_resp.json()["job_id"] == "arq_job_1"
        assert len(up_pool.jobs) == 1

        # 3. Unsupported event is safely ignored with 200
        star_body = json.dumps({"action": "created", "repository": {"id": 9001}}).encode("utf-8")
        unsup = await client.post(
            "/api/v1/webhooks/github",
            content=star_body,
            headers={
                "X-GitHub-Event": "star",
                "X-GitHub-Delivery": "deliv-star-1",
                "X-Hub-Signature-256": _sign(star_body, secret),
            },
        )
        assert unsup.status_code == 200
        assert unsup.json()["status"] == "ignored_unsupported_event"

        # 4. Suspended installation webhook flips DB state and blocks subsequent deliveries
        susp_body = json.dumps(
            {"action": "suspend", "installation": {"id": 1001}}
        ).encode("utf-8")
        susp = await client.post(
            "/api/v1/webhooks/github",
            content=susp_body,
            headers={
                "X-GitHub-Event": "installation",
                "X-GitHub-Delivery": "deliv-inst-suspend",
                "X-Hub-Signature-256": _sign(susp_body, secret),
            },
        )
        assert susp.status_code == 200
        await sqlite_async_session.refresh(inst)
        assert inst.status == InstallationStatus.SUSPENDED.value


def test_egress_ip_and_proxy_restrictions() -> None:
    assert validate_egress_ip("140.82.121.4") == "140.82.121.4"
    for bad_ip in (
        "127.0.0.1",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "::ffff:169.254.169.254",
    ):
        with pytest.raises(PolicyBlockedError):
            validate_egress_ip(bad_ip)

    assert validate_checkout_proxy_url("http://egress-proxy:3128") == "http://egress-proxy:3128"
    for bad_proxy in (
        None,
        "",
        "http://127.0.0.1:3128",
        "http://169.254.169.254:3128",
        "http://user:pass@egress-proxy:3128",
        "ftp://egress-proxy:3128",
    ):
        with pytest.raises(PolicyBlockedError):
            validate_checkout_proxy_url(bad_proxy)


@pytest.mark.asyncio
async def test_docker_adapter_rejects_non_internal_checkout_network() -> None:
    class _NonInternalNet:
        def __init__(self) -> None:
            self.attrs = {"Internal": False}

        def connect(self, _c: object) -> None:
            raise AssertionError("must not connect to non-internal network")

        def disconnect(self, _c: object, force: bool = False) -> None:
            return None

    fake_container = SimpleNamespace(id="cid_1", started=False)
    fake_client = SimpleNamespace(
        containers=SimpleNamespace(create=lambda **_kw: fake_container, list=lambda **_kw: []),
        networks=SimpleNamespace(get=lambda _name: _NonInternalNet()),
        api=SimpleNamespace(),
    )
    fake_container.start = lambda: None  # type: ignore[attr-defined]
    fake_container.remove = lambda **_kw: None  # type: ignore[attr-defined]

    settings = make_test_settings(
        sandbox_provider="docker",
        sandbox_checkout_network="unsafe-bridge",
        sandbox_checkout_proxy_url="http://egress-proxy:3128",
    )
    adapter = DockerSandboxAdapter(settings, docker_client=fake_client)
    sbx_id = await adapter.provision("run_sec", SandboxLimits())
    with pytest.raises(PolicyBlockedError, match="Internal=True"):
        await adapter.checkout_pinned_commit(
            sbx_id, "https://github.com/acme/demo.git", "a" * 40
        )


def test_settings_reject_placeholder_secrets_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify staging/prod settings reject placeholder/empty secrets without reading host .env."""
    for var in (
        "SESSION_SIGNING_KEY",
        "GITHUB_WEBHOOK_SECRET",
        "CARETAKER_INTERNAL_TOKEN",
        "OMEGA_BEARER_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)

    with pytest.raises(ValueError, match="session_signing_key"):
        Settings(_env_file=None, app_env="prod")  # type: ignore[call-arg]

    valid_signing = "prod-signing-key-at-least-32-chars-ok"
    valid_webhook = "prod-webhook-secret-configured-ok"
    valid_internal = "prod-internal-bridge-token-at-least-32ch"
    valid_omega = "A" * 43

    # Rejects missing or placeholder internal token in prod/staging
    with pytest.raises(ValueError, match="caretaker_internal_token"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            app_env="prod",
            session_signing_key=valid_signing,
            github_webhook_secret=valid_webhook,
            caretaker_internal_token="replace-with-internal-bridge-token-min-32-chars",
            omega_bearer_token=valid_omega,
        )

    # Rejects empty or invalid Omega token in staging/prod
    with pytest.raises(ValueError, match="omega_bearer_token"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            app_env="staging",
            session_signing_key=valid_signing,
            github_webhook_secret=valid_webhook,
            caretaker_internal_token=valid_internal,
            omega_bearer_token="",
        )

    ok_prod = Settings(  # type: ignore[call-arg]
        _env_file=None,
        app_env="prod",
        session_signing_key=valid_signing,
        github_webhook_secret=valid_webhook,
        caretaker_internal_token=valid_internal,
        omega_bearer_token=valid_omega,
    )
    assert ok_prod.app_env == "prod"


def test_runtime_log_redaction_strips_omega_internal_and_sonar_secrets(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify actual structured JSON log output configured by API/worker strips all secrets."""
    import logging

    omega_secret = "OmegaTok_" + "x" * 34
    internal_secret = "internal-bridge-secret-literal-32chars"
    sonar_secret = "squ_custom_sonar_token_value_998877"
    settings = make_test_settings(
        omega_bearer_token=omega_secret,
        caretaker_internal_token=internal_secret,
        sonar_token=sonar_secret,
    )
    create_app(settings, health_check_redis=False)
    capsys.readouterr()

    test_logger = logging.getLogger("security.audit.redaction")
    test_logger.info(
        f"Leaked secrets omega={omega_secret} internal={internal_secret} sonar={sonar_secret}",
        extra={
            "event_name": "security.redaction_probe",
            "extra_data": {
                "omega_bearer_token": omega_secret,
                "nested": {"note": f"raw {internal_secret} and {sonar_secret}"},
            },
        },
    )
    captured = capsys.readouterr()
    log_text = captured.out + captured.err
    assert "security.redaction_probe" in log_text
    assert omega_secret not in log_text
    assert internal_secret not in log_text
    assert sonar_secret not in log_text

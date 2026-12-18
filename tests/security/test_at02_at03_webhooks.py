"""Security Acceptance Tests AT-02 (Forged Webhook) & AT-03 (Replay Idempotency)."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from apps.api.deps import get_db
from apps.api.main import create_app
from packages.domain.db.models import GitHubInstallation, Repository, WebhookDelivery, Workspace
from packages.github_integration.client import MockRepositoryProvider
from tests.conftest import make_test_settings, override_db_dependency


def _sign_payload(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@pytest.mark.asyncio
async def test_at02_forged_webhook_rejected_with_401(sqlite_async_session) -> None:
    """AT-02: Invalid X-Hub-Signature-256 returns 401 and persists zero deliveries."""
    settings = make_test_settings(github_webhook_secret="super-secret-webhook-key")
    app = create_app(
        settings=settings,
        health_check_redis=False,
        repository_provider=MockRepositoryProvider(),
    )
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    body = json.dumps({"action": "opened", "repository": {"id": 918273645}}).encode("utf-8")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/github",
            content=body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-forged-1",
                "X-Hub-Signature-256": "sha256=00000000000000000000000000000000",
                "Content-Type": "application/json",
            },
        )

    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "INVALID_WEBHOOK_SIGNATURE"

    rows = (await sqlite_async_session.execute(WebhookDelivery.__table__.select())).all()
    assert len(rows) == 0


@pytest.mark.asyncio
async def test_at03_webhook_replay_deduplicated_and_unselected_ignored(
    sqlite_async_session,
) -> None:
    """AT-03: Duplicate X-GitHub-Delivery is deduplicated; unselected repos are ignored."""
    ws = Workspace(name="Acme", slug="acme", llm_consent_granted=True)
    sqlite_async_session.add(ws)
    await sqlite_async_session.flush()

    inst = GitHubInstallation(
        workspace_id=ws.id,
        installation_id=1001,
        account_login="acme-saas",
        account_type="Organization",
    )
    sqlite_async_session.add(inst)
    await sqlite_async_session.flush()

    selected_repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=918273645,
        owner="acme-saas",
        name="saas-subscription-billing-backend",
        default_branch="main",
        selected=True,
        onboarding_completed=True,
    )
    unselected_repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=111222333,
        owner="acme-saas",
        name="marketing-site",
        default_branch="main",
        selected=False,
        onboarding_completed=False,
    )
    sqlite_async_session.add(selected_repo)
    sqlite_async_session.add(unselected_repo)
    await sqlite_async_session.commit()

    class _FakeArqPool:
        def __init__(self) -> None:
            self.jobs: list[tuple[str, dict]] = []

        async def enqueue_job(self, function_name: str, payload: dict) -> object:
            self.jobs.append((function_name, payload))
            return SimpleNamespace(job_id=str(payload.get("job_id", "job_1")))

    fake_pool = _FakeArqPool()
    secret = "super-secret-webhook-key"
    settings = make_test_settings(github_webhook_secret=secret)
    app = create_app(
        settings=settings,
        health_check_redis=False,
        repository_provider=MockRepositoryProvider(),
        arq_pool=fake_pool,
    )
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    selected_body = json.dumps(
        {
            "action": "opened",
            "installation": {"id": 1001},
            "repository": {"id": 918273645},
            "pull_request": {"number": 7, "head": {"sha": "a" * 40}},
        }
    ).encode("utf-8")
    unselected_body = json.dumps(
        {
            "action": "opened",
            "installation": {"id": 1001},
            "repository": {"id": 111222333},
            "pull_request": {"number": 2, "head": {"sha": "b" * 40}},
        }
    ).encode("utf-8")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # First delivery for selected repo -> 202 enqueued
        first = await client.post(
            "/api/v1/webhooks/github",
            content=selected_body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-100",
                "X-Hub-Signature-256": _sign_payload(selected_body, secret),
                "Content-Type": "application/json",
            },
        )
        assert first.status_code == 202
        assert first.json()["status"] == "enqueued"
        assert len(fake_pool.jobs) == 1
        assert fake_pool.jobs[0][0] == "github_webhook_event_job"

        # Replay same delivery ID -> 200 duplicate
        replay = await client.post(
            "/api/v1/webhooks/github",
            content=selected_body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-100",
                "X-Hub-Signature-256": _sign_payload(selected_body, secret),
                "Content-Type": "application/json",
            },
        )
        assert replay.status_code == 200
        assert replay.json()["status"] == "duplicate"

        # Unselected repo -> 200 ignored_unselected_repo
        ignored = await client.post(
            "/api/v1/webhooks/github",
            content=unselected_body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "deliv-101",
                "X-Hub-Signature-256": _sign_payload(unselected_body, secret),
                "Content-Type": "application/json",
            },
        )
        assert ignored.status_code == 200
        assert ignored.json()["status"] == "ignored_unselected_repo"

    assert datetime.now(UTC).year >= 2026

"""API integration tests for GitHub connection, repo selection, inspection, and settings."""

from __future__ import annotations

import httpx
import pytest

from apps.api.deps import get_db
from apps.api.main import create_app
from packages.domain.db.models import Membership, User, Workspace
from packages.domain.enums import WorkspaceRole
from packages.domain.identity import hash_password, issue_session_token
from packages.github_integration.client import MockRepositoryProvider
from tests.conftest import make_test_settings, override_db_dependency


@pytest.mark.asyncio
async def test_github_installation_repo_selection_inspection_and_settings(
    sqlite_async_session,
) -> None:
    # Seed two workspaces to verify AT-01 isolation on repositories too
    ws_a = Workspace(name="Acme", slug="acme")
    ws_b = Workspace(name="Other", slug="other")
    user_a = User(
        email="cto@acme.io",
        display_name="CTO Acme",
        password_hash=hash_password("strong-pass-123"),
    )
    user_b = User(
        email="cto@other.io",
        display_name="CTO Other",
        password_hash=hash_password("strong-pass-456"),
    )
    sqlite_async_session.add(ws_a)
    sqlite_async_session.add(ws_b)
    sqlite_async_session.add(user_a)
    sqlite_async_session.add(user_b)
    await sqlite_async_session.flush()

    sqlite_async_session.add(
        Membership(workspace_id=ws_a.id, user_id=user_a.id, role=WorkspaceRole.ADMIN.value)
    )
    sqlite_async_session.add(
        Membership(workspace_id=ws_b.id, user_id=user_b.id, role=WorkspaceRole.ADMIN.value)
    )
    await sqlite_async_session.commit()

    provider = MockRepositoryProvider()
    provider.seed_installation(installation_id=1001, account_login="acme-saas")
    provider.seed_repository(
        github_repo_id=918273645,
        owner="acme-saas",
        name="saas-subscription-billing-backend",
        default_branch="main",
        primary_language="Java",
        head_commit_sha="7237fa2000000000000000000000000000000000",
        files={
            "pom.xml": "<project><artifactId>subscription-billing-backend</artifactId></project>",
            "src/main/java/com/acme/saas/SubscriptionApplication.java": (
                "class SubscriptionApplication {}"
            ),
            ".env": "SECRET_KEY=should-never-be-readable",
        },
    )
    provider.seed_repository(
        github_repo_id=555555,
        owner="acme-saas",
        name="unselected-repo",
        default_branch="main",
        primary_language="Java",
    )

    settings = make_test_settings()
    app = create_app(
        settings=settings,
        health_check_redis=False,
        repository_provider=provider,
    )
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    token_a = issue_session_token(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        role=WorkspaceRole.ADMIN,
        settings=settings,
    )
    token_b = issue_session_token(
        user_id=user_b.id,
        workspace_id=ws_b.id,
        role=WorkspaceRole.ADMIN,
        settings=settings,
    )
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Get state token & test tampered state rejection (FR-01)
        state_resp = await client.get("/api/v1/github/installations/state", headers=headers_a)
        assert state_resp.status_code == 200
        state_token = state_resp.json()["data"]["state"]

        tampered_cb = await client.post(
            "/api/v1/github/installations/callback",
            json={"installation_id": 1001, "state": "invalid.state.token"},
            headers=headers_a,
        )
        assert tampered_cb.status_code == 403

        # 2. Valid installation callback
        cb_resp = await client.post(
            "/api/v1/github/installations/callback",
            json={"installation_id": 1001, "state": state_token},
            headers=headers_a,
        )
        assert cb_resp.status_code == 200
        inst_uuid = cb_resp.json()["data"]["id"]

        # 3. Discover available repos on installation
        avail_resp = await client.get(
            f"/api/v1/github/installations/{inst_uuid}/repositories",
            headers=headers_a,
        )
        assert avail_resp.status_code == 200
        assert len(avail_resp.json()["data"]) == 2

        # 4. LLM consent required before selecting repo
        no_consent = await client.post(
            "/api/v1/repositories",
            json={
                "installation_id": inst_uuid,
                "github_repo_id": 918273645,
                "confirm_llm_data_consent": False,
            },
            headers=headers_a,
        )
        assert no_consent.status_code == 422

        # 5. Explicitly select only 1 repo (FR-02)
        select_resp = await client.post(
            "/api/v1/repositories",
            json={
                "installation_id": inst_uuid,
                "github_repo_id": 918273645,
                "confirm_llm_data_consent": True,
            },
            headers=headers_a,
        )
        assert select_resp.status_code == 201
        repo_id = select_resp.json()["data"]["id"]
        assert select_resp.json()["data"]["default_branch"] == "main"

        # List repositories only returns the 1 selected repo
        list_resp = await client.get("/api/v1/repositories", headers=headers_a)
        assert list_resp.status_code == 200
        assert len(list_resp.json()["data"]) == 1

        # 6. Inspect repository metadata, tree, and safe file reads
        inspect_resp = await client.get(f"/api/v1/repositories/{repo_id}", headers=headers_a)
        assert inspect_resp.status_code == 200
        assert inspect_resp.json()["data"]["head_commit_sha"] == (
            "7237fa2000000000000000000000000000000000"
        )

        tree_resp = await client.get(f"/api/v1/repositories/{repo_id}/tree", headers=headers_a)
        assert tree_resp.status_code == 200
        assert ".env" not in tree_resp.json()["data"]["paths"]
        assert "pom.xml" in tree_resp.json()["data"]["paths"]

        file_resp = await client.get(
            f"/api/v1/repositories/{repo_id}/files",
            params={"path": "pom.xml"},
            headers=headers_a,
        )
        assert file_resp.status_code == 200
        assert "subscription-billing-backend" in file_resp.json()["data"]["content"]

        blocked_file = await client.get(
            f"/api/v1/repositories/{repo_id}/files",
            params={"path": ".env"},
            headers=headers_a,
        )
        assert blocked_file.status_code == 422
        assert blocked_file.json()["error"]["code"] == "POLICY_BLOCKED"

        # 7. Settings + optimistic locking (409 CONFLICT on stale version)
        patch_ok = await client.patch(
            f"/api/v1/repositories/{repo_id}/settings",
            json={
                "version": 1,
                "pr_trigger_enabled": True,
                "retention_days": 30,
                "autonomy_policy": {
                    "mode": "AUTO_LOW_RISK",
                    "allowed_categories": ["CODE_QUALITY", "RELIABILITY", "TESTING"],
                    "max_files_per_pr": 3,
                    "max_diff_lines": 150,
                    "max_retries": 2,
                    "max_concurrent_runs": 1,
                },
                "exclusion_rules": [
                    {
                        "rule_type": "PATH_GLOB",
                        "pattern": "src/main/resources/db/migration/**",
                        "reason": "Manual migration review required",
                    }
                ],
            },
            headers=headers_a,
        )
        assert patch_ok.status_code == 200
        assert patch_ok.json()["data"]["version"] == 2
        assert patch_ok.json()["data"]["onboarding_completed"] is True

        patch_stale = await client.patch(
            f"/api/v1/repositories/{repo_id}/settings",
            json={
                "version": 1,
                "pr_trigger_enabled": False,
                "retention_days": 30,
                "autonomy_policy": {"mode": "ANALYZE_ONLY"},
                "exclusion_rules": [],
            },
            headers=headers_a,
        )
        assert patch_stale.status_code == 409
        assert patch_stale.json()["error"]["code"] == "CONFLICT"

        # 8. Cross-workspace denial (AT-01) on Workspace B admin
        cross_repo = await client.get(f"/api/v1/repositories/{repo_id}", headers=headers_b)
        assert cross_repo.status_code == 404

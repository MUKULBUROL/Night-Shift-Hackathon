"""Integration tests for Milestone 3 repository onboarding reconnaissance & scan APIs."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from apps.api.deps import get_db
from apps.api.main import create_app
from apps.worker.main import JobEnvelope, repository_reconnaissance_job
from packages.analysis_engine.reader import LocalReadOnlyTreeReader
from packages.domain.db.models import (
    AuditEvent,
    ExclusionRule,
    Membership,
    Repository,
    RepositorySettings,
    ScanRun,
    User,
    Workspace,
)
from packages.domain.enums import WorkspaceRole
from packages.domain.identity import hash_password, issue_session_token
from packages.github_integration.client import MockRepositoryProvider
from tests.conftest import make_test_settings, override_db_dependency

SAMPLE_REPO_DIR = Path("/home/devcontainers/Projects/Active/saas-subscription-billing-backend")
SAMPLE_COMMIT_SHA = "7237fa2088a63cdafd213f219d65cecc1db15e87"


class _AsyncSessionCtx:
    def __init__(self, session: object) -> None:
        self._session = session

    async def __aenter__(self) -> object:
        return self._session

    async def __aexit__(self, *args: object) -> None:
        return None


async def _load_sample_or_fixture_files() -> tuple[dict[str, str], bool]:
    """Load real sample repo read-only if available locally, else return representative fixture."""
    if SAMPLE_REPO_DIR.is_dir():
        reader = LocalReadOnlyTreeReader(SAMPLE_REPO_DIR)
        paths = await reader.list_files()
        files = {p: await reader.read_file(p) for p in paths}
        return files, True

    return (
        {
            "pom.xml": """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-parent</artifactId>
    <version>3.4.0</version>
  </parent>
  <properties><java.version>21</java.version></properties>
  <dependencies>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-data-jpa</artifactId></dependency>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-security</artifactId></dependency>
  </dependencies>
  <build>
    <plugins>
      <plugin>
        <groupId>org.jacoco</groupId>
        <artifactId>jacoco-maven-plugin</artifactId>
        <version>0.8.12</version>
      </plugin>
    </plugins>
  </build>
</project>
""",
            "src/main/resources/db/migration/V1__init.sql": (
                "CREATE TABLE users (id UUID PRIMARY KEY);"
            ),
            "src/main/java/com/acme/saas/SubscriptionApplication.java": (
                "package com.acme.saas;\n"
                "import org.springframework.boot.autoconfigure.SpringBootApplication;\n"
                "@SpringBootApplication\n"
                "public class SubscriptionApplication {}\n"
            ),
            "src/main/java/com/acme/saas/controller/SubscriptionController.java": (
                "package com.acme.saas.controller;\n"
                "import org.springframework.web.bind.annotation.RestController;\n"
                "@RestController\n"
                "public class SubscriptionController {}\n"
            ),
            "src/main/java/com/acme/saas/service/SubscriptionService.java": (
                "package com.acme.saas.service;\n"
                "import org.springframework.stereotype.Service;\n"
                "@Service\n"
                "public class SubscriptionService {}\n"
            ),
            "src/main/java/com/acme/saas/repository/SubscriptionRepository.java": (
                "package com.acme.saas.repository;\n"
                "import org.springframework.data.jpa.repository.JpaRepository;\n"
                "public interface SubscriptionRepository extends JpaRepository<Object, String> {}\n"
            ),
            "src/main/java/com/acme/saas/security/SecurityConfig.java": (
                "package com.acme.saas.security;\n"
                "import org.springframework.context.annotation.Configuration;\n"
                "@Configuration\n"
                "public class SecurityConfig {}\n"
            ),
        },
        False,
    )


def _git_status(repo_dir: Path) -> str:
    git_bin = shutil.which("git") or "git"
    return subprocess.run(  # noqa: S603
        [git_bin, "status", "--porcelain"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.mark.asyncio
async def test_repository_reconnaissance_api_persistence_isolation_and_worker(
    sqlite_async_session,
) -> None:
    sample_files, using_real_repo = await _load_sample_or_fixture_files()
    if using_real_repo:
        assert _git_status(SAMPLE_REPO_DIR) == ""

    ws_a = Workspace(name="Acme", slug="acme")
    ws_b = Workspace(name="Other", slug="other")
    admin_a = User(
        email="admin@acme.io",
        display_name="Admin A",
        password_hash=hash_password("strong-pass-123"),
    )
    viewer_a = User(
        email="viewer@acme.io",
        display_name="Viewer A",
        password_hash=hash_password("strong-pass-234"),
    )
    admin_b = User(
        email="admin@other.io",
        display_name="Admin B",
        password_hash=hash_password("strong-pass-456"),
    )
    for row in (ws_a, ws_b, admin_a, viewer_a, admin_b):
        sqlite_async_session.add(row)
    await sqlite_async_session.flush()

    sqlite_async_session.add(
        Membership(workspace_id=ws_a.id, user_id=admin_a.id, role=WorkspaceRole.ADMIN.value)
    )
    sqlite_async_session.add(
        Membership(workspace_id=ws_a.id, user_id=viewer_a.id, role=WorkspaceRole.VIEWER.value)
    )
    sqlite_async_session.add(
        Membership(workspace_id=ws_b.id, user_id=admin_b.id, role=WorkspaceRole.ADMIN.value)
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
        head_commit_sha=SAMPLE_COMMIT_SHA,
        files=sample_files,
    )
    provider.seed_repository(
        github_repo_id=999000111,
        owner="acme-saas",
        name="python-ml-service",
        default_branch="main",
        primary_language="Python",
        head_commit_sha="d" * 40,
        files={
            "pyproject.toml": "[project]\nname='ml'\n",
            "src/service.py": "def predict():\n    return 1\n",
        },
    )

    settings = make_test_settings()
    app = create_app(settings=settings, health_check_redis=False, repository_provider=provider)
    app.dependency_overrides[get_db] = override_db_dependency(sqlite_async_session)

    token_admin_a = issue_session_token(
        user_id=admin_a.id,
        workspace_id=ws_a.id,
        role=WorkspaceRole.ADMIN,
        settings=settings,
    )
    token_viewer_a = issue_session_token(
        user_id=viewer_a.id,
        workspace_id=ws_a.id,
        role=WorkspaceRole.VIEWER,
        settings=settings,
    )
    token_admin_b = issue_session_token(
        user_id=admin_b.id,
        workspace_id=ws_b.id,
        role=WorkspaceRole.ADMIN,
        settings=settings,
    )
    headers_admin_a = {"Authorization": f"Bearer {token_admin_a}"}
    headers_viewer_a = {"Authorization": f"Bearer {token_viewer_a}"}
    headers_admin_b = {"Authorization": f"Bearer {token_admin_b}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        state_resp = await client.get(
            "/api/v1/github/installations/state", headers=headers_admin_a
        )
        assert state_resp.status_code == 200
        cb = await client.post(
            "/api/v1/github/installations/callback",
            json={"installation_id": 1001, "state": state_resp.json()["data"]["state"]},
            headers=headers_admin_a,
        )
        assert cb.status_code == 200
        inst_uuid = cb.json()["data"]["id"]

        sel_java = await client.post(
            "/api/v1/repositories",
            json={
                "installation_id": inst_uuid,
                "github_repo_id": 918273645,
                "confirm_llm_data_consent": True,
            },
            headers=headers_admin_a,
        )
        assert sel_java.status_code == 201
        java_repo_id = sel_java.json()["data"]["id"]

        sel_py = await client.post(
            "/api/v1/repositories",
            json={
                "installation_id": inst_uuid,
                "github_repo_id": 999000111,
                "confirm_llm_data_consent": True,
            },
            headers=headers_admin_a,
        )
        assert sel_py.status_code == 201
        py_repo_id = sel_py.json()["data"]["id"]

        # GET profile before generation returns 404
        missing_profile = await client.get(
            f"/api/v1/repositories/{java_repo_id}/profile",
            headers=headers_viewer_a,
        )
        assert missing_profile.status_code == 404

        # VIEWER cannot trigger reconnaissance
        viewer_trigger = await client.post(
            f"/api/v1/repositories/{java_repo_id}/profile",
            headers=headers_viewer_a,
        )
        assert viewer_trigger.status_code == 403

        # ADMIN triggers read-only reconnaissance
        gen_resp = await client.post(
            f"/api/v1/repositories/{java_repo_id}/profile",
            json={},
            headers=headers_admin_a,
        )
        assert gen_resp.status_code == 200
        data = gen_resp.json()["data"]
        assert data["commit_sha"] == SAMPLE_COMMIT_SHA
        assert data["scan_profile"] == "repo_onboarding_v1"
        profile = data["profile"]
        assert profile["primary_language"] == "Java"
        assert profile.get("build_system") == "maven"
        assert profile["jdk_version"] == "21"
        assert profile["coverage_tool"] == "jacoco-maven-plugin:0.8.12"
        assert "Spring Boot" in profile["frameworks"]
        assert "Spring Web" in profile["frameworks"]
        assert "Spring Data JPA" in profile["frameworks"]
        assert "Spring Security" in profile["frameworks"]
        assert "Flyway" in profile["frameworks"]
        assert "mvn test" in profile["test_commands"]

        scan_run_id = data["scan_run_id"]

        # GET /profile returns persisted RepoProfile
        get_prof = await client.get(
            f"/api/v1/repositories/{java_repo_id}/profile",
            headers=headers_viewer_a,
        )
        assert get_prof.status_code == 200
        assert get_prof.json()["data"]["profile"]["commit_sha"] == SAMPLE_COMMIT_SHA

        # Idempotent re-call on same commit_sha reuses existing completed scan
        repeat_resp = await client.post(
            f"/api/v1/repositories/{java_repo_id}/profile",
            json={},
            headers=headers_admin_a,
        )
        assert repeat_resp.status_code == 200
        assert repeat_resp.json()["data"]["scan_run_id"] == scan_run_id

        # Scan list & status endpoints work and return summary without raw source code
        scans_resp = await client.get(
            f"/api/v1/repositories/{java_repo_id}/scans",
            headers=headers_viewer_a,
        )
        assert scans_resp.status_code == 200
        assert scans_resp.json()["pagination"]["total_estimate"] == 1
        assert scans_resp.json()["data"][0]["status"] == "COMPLETED"

        scan_detail = await client.get(
            f"/api/v1/scans/{scan_run_id}",
            headers=headers_viewer_a,
        )
        assert scan_detail.status_code == 200
        assert scan_detail.json()["data"]["commit_sha"] == SAMPLE_COMMIT_SHA

        # AT-01 cross-workspace isolation on profile & scan endpoints
        assert (
            await client.get(
                f"/api/v1/repositories/{java_repo_id}/profile", headers=headers_admin_b
            )
        ).status_code == 404
        assert (
            await client.get(
                f"/api/v1/repositories/{java_repo_id}/scans", headers=headers_admin_b
            )
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/scans/{scan_run_id}", headers=headers_admin_b)
        ).status_code == 404

        # Apply recommended exclusions explicitly
        ex_resp = await client.post(
            f"/api/v1/repositories/{java_repo_id}/profile",
            json={"apply_recommended_exclusions": True},
            headers=headers_admin_a,
        )
        assert ex_resp.status_code == 200

        # Negative case: unsupported Python repo returns 422 REPOSITORY_UNSUPPORTED
        py_resp = await client.post(
            f"/api/v1/repositories/{py_repo_id}/profile",
            json={},
            headers=headers_admin_a,
        )
        assert py_resp.status_code == 422
        assert py_resp.json()["error"]["code"] == "REPOSITORY_UNSUPPORTED"

    # Verify DB persistence & retention (no raw source code persisted)
    settings_row = (
        await sqlite_async_session.execute(
            select(RepositorySettings).where(RepositorySettings.repository_id == UUID(java_repo_id))
        )
    ).scalar_one()
    serialized_cfg = json.dumps(settings_row.language_config)
    assert "SubscriptionApplication" in serialized_cfg
    assert "SpringApplication.run" not in serialized_cfg
    assert "estimateUpgradeQuoteCents" not in serialized_cfg
    assert settings_row.version == 2

    ex_rules = (
        await sqlite_async_session.execute(
            select(ExclusionRule).where(ExclusionRule.repository_id == UUID(java_repo_id))
        )
    ).scalars().all()
    assert any(r.pattern == "src/main/resources/db/migration/**" for r in ex_rules)

    py_scans = (
        await sqlite_async_session.execute(
            select(ScanRun).where(ScanRun.repository_id == UUID(py_repo_id))
        )
    ).scalars().all()
    assert len(py_scans) == 1
    assert py_scans[0].status == "FAILED"
    assert py_scans[0].error_code == "REPOSITORY_UNSUPPORTED"

    audit_rows = (
        await sqlite_async_session.execute(
            select(AuditEvent).where(AuditEvent.workspace_id == ws_a.id)
        )
    ).scalars().all()
    actions = {row.action for row in audit_rows}
    assert "repository.profiled" in actions
    assert "repository.profile.unsupported" in actions

    # Worker job verification (supported + unsupported + kill switch)
    worker_ctx = {
        "settings": settings,
        "session_factory": lambda: _AsyncSessionCtx(sqlite_async_session),
        "repository_provider": provider,
    }
    ok_env = JobEnvelope(
        workspace_id=ws_a.id,
        request_id="req_recon_worker_ok",
        payload={"repository_id": java_repo_id, "force_refresh": True},
    )
    ok_job_res = await repository_reconnaissance_job(worker_ctx, ok_env.model_dump(mode="json"))
    assert ok_job_res["status"] == "completed"
    assert ok_job_res["primary_language"] == "Java"

    bad_env = JobEnvelope(
        workspace_id=ws_a.id,
        request_id="req_recon_worker_bad",
        payload={"repository_id": py_repo_id},
    )
    bad_job_res = await repository_reconnaissance_job(worker_ctx, bad_env.model_dump(mode="json"))
    assert bad_job_res["status"] == "failed"
    assert bad_job_res["error_code"] == "REPOSITORY_UNSUPPORTED"

    # Kill switch blocks reconnaissance
    ws_row = (
        await sqlite_async_session.execute(select(Workspace).where(Workspace.id == ws_a.id))
    ).scalar_one()
    ws_row.kill_switch_active = True
    await sqlite_async_session.commit()

    ks_env = JobEnvelope(
        workspace_id=ws_a.id,
        request_id="req_recon_worker_ks",
        payload={"repository_id": java_repo_id, "force_refresh": True},
    )
    ks_job_res = await repository_reconnaissance_job(worker_ctx, ks_env.model_dump(mode="json"))
    assert ks_job_res["status"] == "failed"
    assert ks_job_res["error_code"] == "POLICY_BLOCKED"

    # Verify Repository primary_language updated cleanly
    repo_row = (
        await sqlite_async_session.execute(
            select(Repository).where(Repository.id == UUID(java_repo_id))
        )
    ).scalar_one()
    assert repo_row.primary_language == "Java"

    if using_real_repo:
        assert _git_status(SAMPLE_REPO_DIR) == ""

"""Security Acceptance Test AT-01: Cross-workspace denial & RBAC enforcement."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from apps.api.deps import get_db
from apps.api.main import create_app
from packages.domain.enums import WorkspaceRole
from packages.domain.identity import issue_session_token
from tests.conftest import make_test_settings


class _FakeQueryResult:
    def __init__(self, row: object | None) -> None:
        self._row = row

    def first(self) -> object | None:
        return self._row

    def scalar_one_or_none(self) -> object | None:
        return self._row

    def scalar_one(self) -> int:
        return 0


class _InMemoryAuthDB:
    """In-memory DB double storing users, workspaces, and memberships."""

    def __init__(self) -> None:
        self.ws_a = SimpleNamespace(
            id=uuid4(),
            name="Workspace A",
            slug="ws-a",
            plan="mvp",
            llm_consent_granted=True,
            kill_switch_active=False,
            created_at=datetime.now(UTC),
        )
        self.ws_b = SimpleNamespace(
            id=uuid4(),
            name="Workspace B",
            slug="ws-b",
            plan="mvp",
            llm_consent_granted=True,
            kill_switch_active=False,
            created_at=datetime.now(UTC),
        )
        self.user_a_admin = SimpleNamespace(
            id=uuid4(), email="admin-a@example.com", display_name="Admin A"
        )
        self.user_a_viewer = SimpleNamespace(
            id=uuid4(), email="viewer-a@example.com", display_name="Viewer A"
        )
        self.memberships: dict[tuple[UUID, UUID], tuple[object, object, object]] = {
            (self.user_a_admin.id, self.ws_a.id): (
                self.user_a_admin,
                SimpleNamespace(role=WorkspaceRole.ADMIN.value),
                self.ws_a,
            ),
            (self.user_a_viewer.id, self.ws_a.id): (
                self.user_a_viewer,
                SimpleNamespace(role=WorkspaceRole.VIEWER.value),
                self.ws_a,
            ),
        }
        self._last_params: dict[str, object] = {}

    async def execute(self, statement: object) -> _FakeQueryResult:
        compiled = statement.compile()  # type: ignore[attr-defined]
        params = compiled.params
        # Match authorize_workspace query (User.id, Membership.workspace_id)
        uuid_vals = [v for v in params.values() if isinstance(v, UUID)]
        if len(uuid_vals) == 2:
            key = (uuid_vals[0], uuid_vals[1])
            return _FakeQueryResult(self.memberships.get(key))
        if len(uuid_vals) == 1:
            ws_id = uuid_vals[0]
            if ws_id == self.ws_a.id:
                return _FakeQueryResult(self.ws_a)
            if ws_id == self.ws_b.id:
                return _FakeQueryResult(self.ws_b)
        return _FakeQueryResult(None)

    def add(self, obj: object) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def refresh(self, obj: object) -> None:
        return None


@pytest.mark.asyncio
async def test_at01_cross_workspace_access_denied() -> None:
    """User in Workspace A must be denied access to Workspace B (403)."""
    settings = make_test_settings()
    db = _InMemoryAuthDB()
    app = create_app(settings=settings, health_check_redis=False)

    async def _get_db():
        yield db

    app.dependency_overrides[get_db] = _get_db

    token_admin_a = issue_session_token(
        user_id=db.user_a_admin.id,
        workspace_id=db.ws_a.id,
        role=WorkspaceRole.ADMIN,
        settings=settings,
    )
    token_viewer_a = issue_session_token(
        user_id=db.user_a_viewer.id,
        workspace_id=db.ws_a.id,
        role=WorkspaceRole.VIEWER,
        settings=settings,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated rejected
        unauth = await client.get(f"/api/v1/workspaces/{db.ws_a.id}")
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

        # Workspace A admin can read Workspace A
        ok_resp = await client.get(
            f"/api/v1/workspaces/{db.ws_a.id}",
            headers={"Authorization": f"Bearer {token_admin_a}"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["data"]["id"] == str(db.ws_a.id)

        # AT-01: Workspace A admin cannot read Workspace B
        cross_read = await client.get(
            f"/api/v1/workspaces/{db.ws_b.id}",
            headers={"Authorization": f"Bearer {token_admin_a}"},
        )
        assert cross_read.status_code == 403
        assert cross_read.json()["error"]["code"] == "FORBIDDEN"

        # AT-01: Workspace A admin cannot mutate Workspace B kill switch
        cross_mutate = await client.post(
            f"/api/v1/workspaces/{db.ws_b.id}/kill-switch",
            json={"active": True},
            headers={"Authorization": f"Bearer {token_admin_a}"},
        )
        assert cross_mutate.status_code == 403

        # RBAC: Workspace A VIEWER cannot toggle Workspace A kill switch
        viewer_mutate = await client.post(
            f"/api/v1/workspaces/{db.ws_a.id}/kill-switch",
            json={"active": True},
            headers={"Authorization": f"Bearer {token_viewer_a}"},
        )
        assert viewer_mutate.status_code == 403

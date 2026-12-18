"""Authentication, password hashing, JWT session handling, and workspace RBAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.domain.config import Settings
from packages.domain.db.models import Membership, User, Workspace
from packages.domain.enums import WorkspaceRole
from packages.domain.errors import ForbiddenError, UnauthorizedError

_ROLE_RANK: dict[WorkspaceRole, int] = {
    WorkspaceRole.VIEWER: 1,
    WorkspaceRole.MEMBER: 2,
    WorkspaceRole.ADMIN: 3,
}


@dataclass(frozen=True)
class AuthenticatedActor:
    """Server-verified identity and active workspace authorization."""

    user_id: UUID
    email: str
    display_name: str
    workspace_id: UUID
    workspace_name: str
    workspace_slug: str
    role: WorkspaceRole


def hash_password(password: str) -> str:
    """Hash a password with scrypt and a per-user random salt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    """Verify a plaintext password against a stored scrypt hash in constant time."""
    if not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = base64.b64decode(parts[1])
        expected = base64.b64decode(parts[2])
    except ValueError:
        return False
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return hmac.compare_digest(derived, expected)


def issue_session_token(
    *,
    user_id: UUID,
    workspace_id: UUID,
    role: WorkspaceRole,
    settings: Settings,
) -> str:
    """Create a signed HS256 session JWT."""
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "workspace_id": str(workspace_id),
        "role": role.value,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.session_ttl_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.session_signing_key.get_secret_value(), algorithm="HS256")


def decode_session_token(token: str, settings: Settings) -> tuple[UUID, UUID, WorkspaceRole]:
    """Validate and decode a session JWT."""
    try:
        payload = jwt.decode(
            token,
            settings.session_signing_key.get_secret_value(),
            algorithms=["HS256"],
            options={"require": ["sub", "workspace_id", "role", "exp"]},
        )
        user_id = UUID(str(payload["sub"]))
        workspace_id = UUID(str(payload["workspace_id"]))
        role = WorkspaceRole(str(payload["role"]))
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise UnauthorizedError("Invalid or expired session token.") from exc
    return user_id, workspace_id, role


def _tirion_proxy_signing_key(settings: Settings) -> str:
    raw = settings.caretaker_internal_token.get_secret_value().strip()
    if not raw:
        raise UnauthorizedError("Tirion LLM proxy signing key is not configured.")
    return hashlib.sha256(f"tirion-llm-proxy:{raw}".encode()).hexdigest()


def issue_tirion_proxy_token(
    *,
    workspace_id: UUID,
    remediation_id: UUID,
    settings: Settings,
    ttl_seconds: int = 600,
) -> str:
    """Issue a short-lived, cryptographically signed, remediation-scoped Tirion proxy JWT."""
    now = datetime.now(UTC)
    payload = {
        "purpose": "tirion_llm_proxy",
        "sub": str(remediation_id),
        "workspace_id": str(workspace_id),
        "remediation_id": str(remediation_id),
        "jti": uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, _tirion_proxy_signing_key(settings), algorithm="HS256")


def verify_tirion_proxy_token(token: str, settings: Settings) -> tuple[UUID, UUID, str]:
    """Verify Tirion proxy JWT and return (workspace_id, remediation_id, jti)."""
    if not token or not token.strip():
        raise UnauthorizedError("Missing scoped Tirion proxy session token.")
    try:
        payload = jwt.decode(
            token.strip(),
            _tirion_proxy_signing_key(settings),
            algorithms=["HS256"],
            options={"require": ["purpose", "workspace_id", "remediation_id", "jti", "exp", "iat"]},
        )
        if payload.get("purpose") != "tirion_llm_proxy":
            raise UnauthorizedError("Invalid Tirion proxy token purpose.")
        workspace_id = UUID(str(payload["workspace_id"]))
        remediation_id = UUID(str(payload["remediation_id"]))
        jti = str(payload["jti"]).strip()
        if not jti:
            raise UnauthorizedError("Tirion proxy token missing jti.")
    except UnauthorizedError:
        raise
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise UnauthorizedError("Invalid or expired Tirion proxy session token.") from exc
    return workspace_id, remediation_id, jti


async def authenticate_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
) -> AuthenticatedActor:
    """Verify user credentials and load their primary workspace membership."""
    stmt = (
        select(User, Membership, Workspace)
        .join(Membership, Membership.user_id == User.id)
        .join(Workspace, Workspace.id == Membership.workspace_id)
        .where(User.email == email.strip().lower())
        .order_by(Membership.created_at.asc())
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise UnauthorizedError("Invalid email or password.")

    user, membership, workspace = row
    if not verify_password(password, user.password_hash):
        raise UnauthorizedError("Invalid email or password.")

    return AuthenticatedActor(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        workspace_id=workspace.id,
        workspace_name=workspace.name,
        workspace_slug=workspace.slug,
        role=WorkspaceRole(membership.role),
    )


async def authorize_workspace(
    session: AsyncSession,
    *,
    user_id: UUID,
    workspace_id: UUID,
    required_role: WorkspaceRole = WorkspaceRole.VIEWER,
) -> AuthenticatedActor:
    """Verify server-side workspace membership and RBAC role (AT-01)."""
    stmt = (
        select(User, Membership, Workspace)
        .join(Membership, Membership.user_id == User.id)
        .join(Workspace, Workspace.id == Membership.workspace_id)
        .where(User.id == user_id, Membership.workspace_id == workspace_id)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise ForbiddenError(
            "Workspace access denied.",
            details={"workspace_id": str(workspace_id)},
        )

    user, membership, workspace = row
    actual_role = WorkspaceRole(membership.role)
    if _ROLE_RANK[actual_role] < _ROLE_RANK[required_role]:
        raise ForbiddenError(
            f"Role {required_role.value} required for this operation.",
            details={"workspace_id": str(workspace_id), "role": actual_role.value},
        )

    return AuthenticatedActor(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        workspace_id=workspace.id,
        workspace_name=workspace.name,
        workspace_slug=workspace.slug,
        role=actual_role,
    )

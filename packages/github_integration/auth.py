"""GitHub App JWT signing, least-privilege scoped token minting, and callback state tokens."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import jwt

from packages.domain.config import Settings
from packages.domain.errors import CaretakerError, ErrorCode, ForbiddenError

READ_ONLY_PERMISSIONS: dict[str, str] = {"contents": "read", "metadata": "read"}
PR_WRITE_PERMISSIONS: dict[str, str] = {
    "contents": "write",
    "pull_requests": "write",
    "metadata": "read",
}


@dataclass(frozen=True)
class ScopedToken:
    """Short-lived single-repository GitHub installation token."""

    token: str = ""
    expires_at: datetime = datetime(1970, 1, 1, tzinfo=UTC)
    permissions: dict[str, str] | None = None
    repository_ids: tuple[int, ...] = ()

    def __repr__(self) -> str:
        return (
            f"ScopedToken(expires_at={self.expires_at.isoformat()}, "
            f"permissions={self.permissions}, repository_ids={self.repository_ids})"
        )


def load_private_key(private_key_path: str) -> str:
    """Read GitHub App PEM private key from configured local path without logging it."""
    path = Path(private_key_path)
    if not path.is_file():
        raise CaretakerError(
            ErrorCode.GITHUB_PERMISSION_DENIED,
            "GitHub App private key file is not configured or missing.",
            status_code=503,
            retryable=False,
        )
    content = path.read_text(encoding="utf-8").strip()
    if "PRIVATE KEY" not in content:
        raise CaretakerError(
            ErrorCode.GITHUB_PERMISSION_DENIED,
            "Configured GitHub App private key is invalid.",
            status_code=503,
            retryable=False,
        )
    return content


def create_app_jwt(
    *,
    app_id: int,
    private_key_pem: str,
    now: datetime | None = None,
) -> str:
    """Sign a short-lived RS256 GitHub App JWT (valid up to 9 minutes)."""
    if app_id <= 0:
        raise CaretakerError(
            ErrorCode.GITHUB_PERMISSION_DENIED,
            "GitHub App ID is not configured.",
            status_code=503,
            retryable=False,
        )
    current = now or datetime.now(UTC)
    payload = {
        "iat": int((current - timedelta(seconds=60)).timestamp()),
        "exp": int((current + timedelta(minutes=9)).timestamp()),
        "iss": str(app_id),
    }
    return jwt.encode(payload, private_key_pem, algorithm="RS256")


def create_installation_state(*, workspace_id: UUID, user_id: UUID, settings: Settings) -> str:
    """Issue a signed short-lived state token for GitHub App installation callback verification."""
    now = datetime.now(UTC)
    payload = {
        "purpose": "github_install_state",
        "workspace_id": str(workspace_id),
        "user_id": str(user_id),
        "jti": uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    return jwt.encode(payload, settings.session_signing_key.get_secret_value(), algorithm="HS256")


def verify_installation_state(
    state_token: str,
    *,
    expected_workspace_id: UUID,
    expected_user_id: UUID,
    settings: Settings,
) -> str:
    """Verify installation callback state token and return single-use jti."""
    if not state_token or not state_token.strip():
        raise ForbiddenError("Missing GitHub installation state token.")
    try:
        payload = jwt.decode(
            state_token,
            settings.session_signing_key.get_secret_value(),
            algorithms=["HS256"],
            options={"require": ["purpose", "workspace_id", "user_id", "jti", "exp"]},
        )
    except jwt.PyJWTError as exc:
        raise ForbiddenError("Invalid or expired GitHub installation state token.") from exc

    if payload.get("purpose") != "github_install_state":
        raise ForbiddenError("Invalid installation state purpose.")
    if payload.get("workspace_id") != str(expected_workspace_id) or payload.get("user_id") != str(
        expected_user_id
    ):
        raise ForbiddenError("GitHub installation state does not match active workspace.")
    jti = str(payload.get("jti", "")).strip()
    if not jti:
        raise ForbiddenError("Installation state token missing replay identifier.")
    return jti

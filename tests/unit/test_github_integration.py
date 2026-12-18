"""Unit tests for GitHub App JWT, least-privilege token minting, safe file reads, and webhooks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from packages.domain.errors import CaretakerError, ErrorCode, PolicyBlockedError, RateLimitedError
from packages.github_integration.auth import (
    ScopedToken,
    create_app_jwt,
    create_installation_state,
    verify_installation_state,
)
from packages.github_integration.client import (
    GitHubRepositoryProvider,
    validate_github_api_base_url,
)
from packages.github_integration.safety import ensure_safe_readable_path
from packages.github_integration.webhooks import parse_webhook_event, verify_webhook_signature
from tests.conftest import make_test_settings


def _generate_rsa_pem() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return priv_pem, pub_pem


def test_create_app_jwt_rs256_claims() -> None:
    priv_pem, pub_pem = _generate_rsa_pem()
    token = create_app_jwt(app_id=12345, private_key_pem=priv_pem)
    decoded = jwt.decode(token, pub_pem, algorithms=["RS256"])
    assert decoded["iss"] == "12345"
    assert decoded["exp"] - decoded["iat"] <= 600


def test_scoped_token_repr_hides_secret() -> None:
    tok = ScopedToken(
        token="ghs_super_secret_token_123456",
        permissions={"contents": "read"},
        repository_ids=(99,),
    )
    assert "ghs_super_secret_token_123456" not in repr(tok)


def test_installation_state_roundtrip_and_mismatch(random_uuid) -> None:
    settings = make_test_settings()
    ws_id = random_uuid
    user_id = random_uuid
    state = create_installation_state(workspace_id=ws_id, user_id=user_id, settings=settings)
    verify_installation_state(
        state,
        expected_workspace_id=ws_id,
        expected_user_id=user_id,
        settings=settings,
    )
    with pytest.raises(CaretakerError):
        verify_installation_state(
            state,
            expected_workspace_id=ws_id,
            expected_user_id="00000000-0000-0000-0000-000000000001",  # type: ignore[arg-type]
            settings=settings,
        )


def test_safe_readable_path_blocks_traversal_and_secrets() -> None:
    assert ensure_safe_readable_path("src/main/java/App.java") == "src/main/java/App.java"
    assert ensure_safe_readable_path(".env.example") == ".env.example"

    for bad in ("../secret.txt", "/etc/passwd", ".git/config", ".env", "keys/app.pem", "a.jar"):
        with pytest.raises(CaretakerError):
            ensure_safe_readable_path(bad)


def test_validate_github_api_base_url_blocks_ssrf() -> None:
    assert validate_github_api_base_url("https://api.github.com/") == "https://api.github.com"
    with pytest.raises(CaretakerError):
        validate_github_api_base_url("http://169.254.169.254")
    with pytest.raises(CaretakerError):
        validate_github_api_base_url("https://evil.example.com")


@pytest.mark.asyncio
async def test_github_client_read_token_tree_and_error_mapping(tmp_path: Path) -> None:
    priv_pem, _ = _generate_rsa_pem()
    pem_file = tmp_path / "app.pem"
    pem_file.write_text(priv_pem, encoding="utf-8")

    settings = make_test_settings(
        github_app_id=4242,
        github_app_private_key_path=str(pem_file),
    )

    seen_token_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/77/access_tokens":
            seen_token_bodies.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                201,
                json={"token": "ghs_test_scoped_1234", "expires_at": "2026-12-17T20:00:00Z"},
            )
        if request.url.path == "/repos/acme/demo/git/trees/" + ("a" * 40):
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"type": "blob", "path": "pom.xml"},
                        {"type": "blob", "path": ".env"},
                        {"type": "blob", "path": "target/app.jar"},
                        {"type": "blob", "path": "src/main/java/App.java"},
                    ]
                },
            )
        if request.url.path == "/repos/acme/demo/contents/pom.xml":
            encoded = base64.b64encode(b"<project/>").decode("ascii")
            return httpx.Response(
                200,
                json={"type": "file", "size": 10, "content": encoded},
            )
        if request.url.path == "/repositories/999":
            return httpx.Response(403, json={"message": "Resource not accessible"})
        if request.url.path == "/repositories/888":
            return httpx.Response(429, json={"message": "Rate limit"})
        return httpx.Response(404, json={"message": "Not found"})

    provider = GitHubRepositoryProvider(settings, transport=httpx.MockTransport(handler))

    token = await provider.mint_read_token(77, 100)
    assert token == "ghs_test_scoped_1234"
    assert seen_token_bodies[-1] == {
        "repository_ids": [100],
        "permissions": {"contents": "read", "metadata": "read"},
    }

    tree = await provider.list_tree(77, 100, "acme", "demo", "a" * 40)
    assert tree == ["pom.xml", "src/main/java/App.java"]
    assert seen_token_bodies[-1]["repository_ids"] == [100]

    content = await provider.read_file(77, 100, "acme", "demo", "pom.xml", "a" * 40)
    assert content == "<project/>"
    assert seen_token_bodies[-1]["repository_ids"] == [100]

    with pytest.raises(PolicyBlockedError):
        await provider.read_file(77, 100, "acme", "demo", ".env", "a" * 40)

    with pytest.raises(CaretakerError) as exc_perm:
        await provider.get_repository(77, 999)
    assert exc_perm.value.code == ErrorCode.GITHUB_PERMISSION_DENIED

    with pytest.raises(RateLimitedError):
        await provider.get_repository(77, 888)


def test_webhook_hmac_and_parser() -> None:
    secret = "whsec_test_123"
    body = b'{"action":"opened","installation":{"id":1},"repository":{"id":2},"pull_request":{"number":5,"head":{"sha":"' + (b"a" * 40) + b'"}}}'  # noqa: E501
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert verify_webhook_signature(raw_body=body, signature_header=sig, webhook_secret=secret)
    assert not verify_webhook_signature(
        raw_body=body, signature_header="sha256=deadbeef", webhook_secret=secret
    )
    assert not verify_webhook_signature(
        raw_body=body, signature_header=None, webhook_secret=secret
    )

    parsed = parse_webhook_event("pull_request", json.loads(body))
    assert parsed.github_repo_id == 2
    assert parsed.pr_number == 5
    assert parsed.head_sha == "a" * 40

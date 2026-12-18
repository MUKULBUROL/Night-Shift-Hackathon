"""Unit tests for configuration, secret redaction, and structured JSON logging."""

from __future__ import annotations

import json
import logging

import pytest
from pydantic import ValidationError

from packages.domain.logging import (
    REDACTED,
    StructuredJsonFormatter,
    redact_mapping,
    redact_secrets,
    request_id_var,
    workspace_id_var,
)
from tests.conftest import make_test_settings


def test_settings_reject_short_signing_key() -> None:
    with pytest.raises(ValidationError):
        make_test_settings(session_signing_key="too-short")


def test_settings_normalize_log_level() -> None:
    settings = make_test_settings(log_level="debug")
    assert settings.log_level == "DEBUG"


def test_settings_validate_omega_and_internal_auth_configuration() -> None:
    with pytest.raises(ValidationError, match="omega_bearer_token"):
        make_test_settings(omega_enabled=True, omega_bearer_token="caretaker-omega-dev-token")

    with pytest.raises(ValidationError, match="caretaker_internal_token"):
        make_test_settings(
            omega_enabled=True,
            omega_bearer_token="A" * 43,
            caretaker_internal_token="replace-with-internal-bridge-token-min-32-chars",
        )

    valid = make_test_settings(
        omega_enabled=True,
        omega_bearer_token="A" * 43,
        caretaker_internal_token="valid-internal-bridge-token-at-least-32-chars",
    )
    assert valid.omega_enabled is True


def test_redact_secrets_strips_tokens_urls_and_pem_keys() -> None:
    raw = (
        "ghs_1234567890abcdef123456 "
        "AIzaSyDummyKeyValue1234567890abcdef "
        "sk-secretkey1234567890abcd "
        "postgresql+psycopg://caretaker:supersecret@localhost:5432/caretaker "
        "Authorization: Bearer top-secret-jwt-value "
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
    )
    cleaned = redact_secrets(raw, extra_secrets=("my-custom-runtime-secret",))
    assert "ghs_" not in cleaned
    assert "AIza" not in cleaned
    assert "sk-secretkey" not in cleaned
    assert "supersecret" not in cleaned
    assert "top-secret-jwt-value" not in cleaned
    assert "MIIEowIBAAKCAQEA" not in cleaned
    assert REDACTED in cleaned


def test_redact_mapping_masks_sensitive_keys_but_preserves_counts() -> None:
    payload = {
        "access_token": "secret-value",
        "input_tokens": 1200,
        "nested": {"password": "pw", "safe": "ok"},
    }
    cleaned = redact_mapping(payload)
    assert cleaned["access_token"] == REDACTED
    assert cleaned["input_tokens"] == 1200
    assert cleaned["nested"]["password"] == REDACTED
    assert cleaned["nested"]["safe"] == "ok"


def test_structured_json_formatter_includes_correlation_and_redacts() -> None:
    formatter = StructuredJsonFormatter(service_name="caretaker-api")
    req_tok = request_id_var.set("req_1234")
    ws_tok = workspace_id_var.set("ws_5678")
    try:
        record = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Token ghs_abcdefghijklmnop leaked",
            args=(),
            exc_info=None,
        )
        record.event_name = "test.event"
        parsed = json.loads(formatter.format(record))
        assert parsed["service"] == "caretaker-api"
        assert parsed["event_name"] == "test.event"
        assert parsed["request_id"] == "req_1234"
        assert parsed["workspace_id"] == "ws_5678"
        assert "ghs_abcdefghijklmnop" not in parsed["message"]
    finally:
        request_id_var.reset(req_tok)
        workspace_id_var.reset(ws_tok)

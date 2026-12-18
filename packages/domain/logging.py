"""Structured JSON logging with correlation context and deterministic secret redaction."""

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

REDACTED = "[REDACTED]"

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
workspace_id_var: ContextVar[str | None] = ContextVar("workspace_id", default=None)
repository_id_var: ContextVar[str | None] = ContextVar("repository_id", default=None)
scan_id_var: ContextVar[str | None] = ContextVar("scan_id", default=None)
agent_run_id_var: ContextVar[str | None] = ContextVar("agent_run_id", default=None)
remediation_id_var: ContextVar[str | None] = ContextVar("remediation_id", default=None)
traceparent_var: ContextVar[str | None] = ContextVar("traceparent", default=None)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:ghs|ghp|gho|ghu|ghr)_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    ),
    re.compile(r"(?i)\b(authorization\s*[:=]\s*(?:bearer|basic|token)\s+)([^\s,;\"']+)"),
    re.compile(
        r"(?i)\b((?:postgresql(?:\+\w+)?|postgres|redis|rediss|https?)://[^:@/\s]+:)([^@/\s]+)(@)"
    ),
    re.compile(
        r"(?i)\b((?:password|passwd|secret|api_key|apikey|access_token|private_key|signing_key)"
        r"\s*[:=]\s*[\"']?)([^\s,;\"']{4,})([\"']?)"
    ),
)

_SENSITIVE_KEY_MARKERS = (
    "password",
    "passwd",
    "secret",
    "private_key",
    "api_key",
    "apikey",
    "access_token",
    "auth_header",
    "authorization",
    "signing_key",
)


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub known credential patterns and explicit secret literals from text."""
    if not text:
        return text

    cleaned = text
    for literal in extra_secrets:
        if literal and len(literal) >= 4:
            cleaned = cleaned.replace(literal, REDACTED)

    for index, pattern in enumerate(_SECRET_PATTERNS):
        if index <= 5:
            cleaned = pattern.sub(REDACTED, cleaned)
        elif index == 6:
            cleaned = pattern.sub(rf"\1{REDACTED}", cleaned)
        elif index == 7:
            cleaned = pattern.sub(rf"\1{REDACTED}\3", cleaned)
        else:
            cleaned = pattern.sub(rf"\1{REDACTED}\3", cleaned)

    return cleaned


def redact_mapping(value: Any, extra_secrets: tuple[str, ...] = ()) -> Any:
    """Recursively redact sensitive keys and credential patterns in structured payloads."""
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_lower = str(key).lower()
            if any(marker in key_lower for marker in _SENSITIVE_KEY_MARKERS) and isinstance(
                item, str
            ):
                result[str(key)] = REDACTED
            else:
                result[str(key)] = redact_mapping(item, extra_secrets=extra_secrets)
        return result
    if isinstance(value, list):
        return [redact_mapping(item, extra_secrets=extra_secrets) for item in value]
    if isinstance(value, tuple):
        return [redact_mapping(item, extra_secrets=extra_secrets) for item in value]
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets=extra_secrets)
    return value


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line UTC JSON with correlation IDs and secret redaction."""

    def __init__(self, service_name: str, extra_secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.service_name = service_name
        self.extra_secrets = extra_secrets

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "event_name": getattr(record, "event_name", record.name),
            "message": redact_secrets(record.getMessage(), extra_secrets=self.extra_secrets),
        }

        context_fields = {
            "request_id": request_id_var.get(),
            "workspace_id": workspace_id_var.get(),
            "repository_id": repository_id_var.get(),
            "scan_id": scan_id_var.get(),
            "agent_run_id": agent_run_id_var.get(),
            "remediation_id": remediation_id_var.get(),
            "traceparent": traceparent_var.get(),
        }
        for key, val in context_fields.items():
            if val is not None:
                payload[key] = val

        extra_data = getattr(record, "extra_data", None)
        if isinstance(extra_data, dict):
            payload["details"] = redact_mapping(extra_data, extra_secrets=self.extra_secrets)

        if record.exc_info:
            payload["exception"] = redact_secrets(
                self.formatException(record.exc_info), extra_secrets=self.extra_secrets
            )

        return json.dumps(payload, default=str)


def collect_sensitive_secrets(settings: Any) -> tuple[str, ...]:
    """Collect configured runtime secret literals that must always be redacted."""
    candidates = (
        settings.session_signing_key.get_secret_value(),
        settings.github_webhook_secret.get_secret_value(),
        settings.gemini_api_key.get_secret_value(),
        settings.omega_bearer_token.get_secret_value(),
        settings.caretaker_internal_token.get_secret_value(),
        settings.sonar_token.get_secret_value(),
    )
    return tuple(val for val in candidates if val and val.strip())


def configure_logging(
    service_name: str,
    level: str = "INFO",
    extra_secrets: tuple[str, ...] = (),
) -> None:
    """Configure root logger with structured JSON formatting."""
    handler = logging.StreamHandler()
    handler.setFormatter(
        StructuredJsonFormatter(service_name=service_name, extra_secrets=extra_secrets)
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

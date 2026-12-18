"""GitHub webhook HMAC-SHA256 verification and payload parsing."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ParsedWebhookEvent:
    event_type: str
    action: str | None
    installation_id: int | None
    github_repo_id: int | None
    pr_number: int | None
    head_sha: str | None
    pr_merged: bool = False


def verify_webhook_signature(
    *,
    raw_body: bytes,
    signature_header: str | None,
    webhook_secret: str,
) -> bool:
    """Verify GitHub X-Hub-Signature-256 in constant time."""
    if not signature_header or not webhook_secret:
        return False
    if not signature_header.startswith("sha256="):
        return False
    expected_mac = hmac.new(
        webhook_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    expected_header = f"sha256={expected_mac}"
    return hmac.compare_digest(signature_header, expected_header)


def compute_payload_hash(raw_body: bytes) -> str:
    """Compute SHA-256 hash of raw webhook body for webhook_deliveries auditability."""
    return hashlib.sha256(raw_body).hexdigest()


def parse_webhook_event(event_type: str, payload: dict[str, Any]) -> ParsedWebhookEvent:
    """Extract normalized metadata from a validated GitHub webhook JSON payload."""
    installation = payload.get("installation") or {}
    repository = payload.get("repository") or {}
    pull_request = payload.get("pull_request") or {}
    head = pull_request.get("head") or {}

    inst_id = installation.get("id")
    repo_id = repository.get("id")
    pr_number = pull_request.get("number")
    head_sha = head.get("sha") or payload.get("after")

    return ParsedWebhookEvent(
        event_type=event_type,
        action=payload.get("action"),
        installation_id=int(inst_id) if isinstance(inst_id, int) else None,
        github_repo_id=int(repo_id) if isinstance(repo_id, int) else None,
        pr_number=int(pr_number) if isinstance(pr_number, int) else None,
        head_sha=str(head_sha) if isinstance(head_sha, str) else None,
        pr_merged=bool(pull_request.get("merged", False)),
    )

"""Append-oriented workspace-scoped audit trail service."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from packages.domain.db.models import AuditEvent
from packages.domain.enums import ActorType
from packages.domain.logging import redact_mapping, request_id_var


async def record_audit_event(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor_type: ActorType | str,
    actor_id: str,
    action: str,
    target_type: str,
    target_id: str,
    metadata: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> AuditEvent:
    """Persist a sanitized audit_events row inside the current transaction."""
    event = AuditEvent(
        workspace_id=workspace_id,
        actor_type=str(actor_type),
        actor_id=actor_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        request_id=request_id or request_id_var.get(),
        metadata_json=redact_mapping(metadata or {}),
    )
    session.add(event)
    await session.flush()
    return event

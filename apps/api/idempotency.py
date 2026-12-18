"""HTTP Idempotency-Key helper using Redis when available with bounded in-memory fallback."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from fastapi import Request
from redis.exceptions import RedisError

from packages.domain.errors import ConflictError

_IDEMPOTENCY_TTL_SECONDS = 86_400


def _cache_key(workspace_id: UUID, route_key: str, raw_key: str) -> str:
    digest = hashlib.sha256(f"{workspace_id}:{route_key}:{raw_key}".encode()).hexdigest()
    return f"caretaker:http_idem:{digest}"


async def get_idempotent_response(
    request: Request,
    *,
    workspace_id: UUID,
    route_key: str,
    body_fingerprint: str,
) -> dict[str, Any] | None:
    """Return cached JSON response for Idempotency-Key or raise 409 on payload mismatch."""
    raw_key = request.headers.get("Idempotency-Key", "").strip()
    if not raw_key:
        return None
    key = _cache_key(workspace_id, route_key, raw_key)
    stored_raw: str | None = None

    pool = getattr(request.app.state, "arq_pool", None)
    if pool is not None and hasattr(pool, "get"):
        try:
            val = await pool.get(key)
            if val is not None:
                stored_raw = val.decode("utf-8") if isinstance(val, bytes) else str(val)
        except (RedisError, OSError, TimeoutError):
            stored_raw = None

    if stored_raw is None:
        mem_cache: dict[str, str] = getattr(request.app.state, "http_idempotency_cache", {})
        stored_raw = mem_cache.get(key)

    if stored_raw is None:
        return None

    record = json.loads(stored_raw)
    if record.get("fingerprint") != body_fingerprint:
        raise ConflictError(
            "Idempotency-Key was already used with a different request payload.",
            details={"route": route_key},
        )
    payload: dict[str, Any] = dict(record["response"])
    return payload


async def store_idempotent_response(
    request: Request,
    *,
    workspace_id: UUID,
    route_key: str,
    body_fingerprint: str,
    response_payload: dict[str, Any],
) -> None:
    """Persist response JSON for an HTTP Idempotency-Key."""
    raw_key = request.headers.get("Idempotency-Key", "").strip()
    if not raw_key:
        return
    key = _cache_key(workspace_id, route_key, raw_key)
    serialized = json.dumps({"fingerprint": body_fingerprint, "response": response_payload})

    pool = getattr(request.app.state, "arq_pool", None)
    if pool is not None and hasattr(pool, "set"):
        try:
            await pool.set(key, serialized, ex=_IDEMPOTENCY_TTL_SECONDS)
        except (RedisError, OSError, TimeoutError):
            pass

    mem_cache = getattr(request.app.state, "http_idempotency_cache", None)
    if isinstance(mem_cache, dict):
        if len(mem_cache) >= 2048:
            mem_cache.clear()
        mem_cache[key] = serialized

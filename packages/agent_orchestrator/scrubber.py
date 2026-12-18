"""Secret scrubbing, token estimation, and untrusted context framing for LLM calls."""

from __future__ import annotations

import json
import re
from typing import Any

from packages.domain.logging import redact_mapping, redact_secrets

_PROMPT_DELIM_RE = re.compile(r"</?UNTRUSTED_REPOSITORY_DATA>", re.IGNORECASE)


def estimate_tokens(text: str) -> int:
    """Deterministic ~4-chars-per-token estimator for pre-flight budget control."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def sanitize_untrusted_text(text: str, *, max_chars: int = 4000) -> str:
    """Scrub secret patterns and boundary-escape untrusted repository strings."""
    scrubbed = redact_secrets(text)
    escaped = _PROMPT_DELIM_RE.sub("[REDACTED_TAG]", scrubbed)
    if len(escaped) > max_chars:
        return escaped[:max_chars] + "...[TRUNCATED]"
    return escaped


def sanitize_untrusted_value(value: Any, *, max_depth: int = 5) -> Any:
    """Recursively sanitize untrusted context dicts/lists prior to serialization."""
    if max_depth <= 0:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return sanitize_untrusted_text(value)
    if isinstance(value, dict):
        redacted = redact_mapping(value)
        return {
            sanitize_untrusted_text(str(k), max_chars=128): sanitize_untrusted_value(
                v, max_depth=max_depth - 1
            )
            for k, v in list(redacted.items())[:40]
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_untrusted_value(item, max_depth=max_depth - 1) for item in value[:30]]
    return value


def frame_untrusted_context(
    untrusted_context: dict[str, Any],
    *,
    max_input_tokens: int,
) -> tuple[str, int]:
    """Build a bounded, scrubbed JSON payload wrapped in explicit untrusted-data tags."""
    safe_dict = sanitize_untrusted_value(untrusted_context)
    serialized = json.dumps(safe_dict, ensure_ascii=True, separators=(",", ":"))
    max_chars = max(256, (max_input_tokens * 4) - 128)
    if len(serialized) > max_chars:
        serialized = serialized[:max_chars] + '..."truncated"}'
    framed = f"<UNTRUSTED_REPOSITORY_DATA>\n{serialized}\n</UNTRUSTED_REPOSITORY_DATA>"
    return framed, estimate_tokens(framed)

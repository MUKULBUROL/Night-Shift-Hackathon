"""Gemini-backed LLMGateway adapter isolated from domain & analysis packages."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Literal

from packages.agent_orchestrator.scrubber import estimate_tokens, frame_untrusted_context
from packages.agent_orchestrator.validation import MAX_LLM_RESPONSE_BYTES
from packages.domain.config import Settings
from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    RateLimitedError,
    ValidationDomainError,
)
from packages.domain.interfaces import LLMResult
from packages.domain.logging import redact_secrets

logger = logging.getLogger(__name__)


def _estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    # Conservative Gemini Flash reference rates per 1M tokens for observability estimation.
    in_rate = 0.15 if "flash" in model else 1.25
    out_rate = 0.60 if "flash" in model else 5.00
    cost = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000
    return round(cost, 6)


_UNSUPPORTED_GEMINI_SCHEMA_KEYS = frozenset(
    {
        "$schema",
        "$defs",
        "definitions",
        "additionalProperties",
        "title",
        "default",
        "examples",
    }
)


def _sanitize_schema_for_gemini(
    node: Any,
    defs: dict[str, Any] | None = None,
) -> Any:
    """Convert strict JSON Schema into the subset accepted by google-genai response_schema.

    Local strict validation (Pydantic / JSON Schema) still runs on the parsed output.
    """
    if isinstance(node, list):
        return [_sanitize_schema_for_gemini(item, defs) for item in node]
    if not isinstance(node, dict):
        return node

    root_defs = defs
    if root_defs is None:
        raw_defs = node.get("$defs") or node.get("definitions")
        root_defs = raw_defs if isinstance(raw_defs, dict) else {}

    if "$ref" in node and isinstance(node["$ref"], str):
        ref_name = node["$ref"].rsplit("/", 1)[-1]
        if ref_name in root_defs:
            resolved = dict(root_defs[ref_name])
            for k, v in node.items():
                if k != "$ref":
                    resolved[k] = v
            return _sanitize_schema_for_gemini(resolved, root_defs)

    out: dict[str, Any] = {}
    nullable = False

    if "anyOf" in node and isinstance(node["anyOf"], list):
        non_null = [
            branch
            for branch in node["anyOf"]
            if not (isinstance(branch, dict) and branch.get("type") == "null")
        ]
        if len(non_null) < len(node["anyOf"]):
            nullable = True
        if len(non_null) == 1:
            merged = dict(non_null[0])
            for k, v in node.items():
                if k != "anyOf":
                    merged[k] = v
            result = _sanitize_schema_for_gemini(merged, root_defs)
            if isinstance(result, dict) and nullable:
                result["nullable"] = True
            return result

    for key, value in node.items():
        if key in _UNSUPPORTED_GEMINI_SCHEMA_KEYS:
            continue
        if key == "type" and isinstance(value, list):
            non_null_types = [t for t in value if t != "null"]
            if len(non_null_types) < len(value):
                nullable = True
            out["type"] = non_null_types[0] if non_null_types else "string"
        elif key == "properties" and isinstance(value, dict):
            out["properties"] = {
                prop: _sanitize_schema_for_gemini(spec, root_defs)
                for prop, spec in value.items()
            }
        elif key == "items":
            out["items"] = _sanitize_schema_for_gemini(value, root_defs)
        elif key == "required" and isinstance(value, list):
            out["required"] = list(value)
        elif key == "enum" and isinstance(value, list):
            out["enum"] = list(value)
        else:
            out[key] = _sanitize_schema_for_gemini(value, root_defs)

    if nullable:
        out["nullable"] = True
    return out


class GeminiLLMGateway:
    """Provider-neutral LLMGateway implementation using google-genai."""

    provider_name = "gemini"

    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._model = settings.gemini_model
        self._timeout = settings.llm_request_timeout_seconds
        self._max_retries = settings.llm_max_retries
        self._api_key = settings.gemini_api_key.get_secret_value()
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise CaretakerError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "Gemini API key is not configured.",
                status_code=503,
                retryable=False,
            )
        from google import genai

        self._client = genai.Client(api_key=self._api_key)
        return self._client

    def _invoke_sync(
        self,
        *,
        system_instructions: str,
        user_payload: str,
        output_json_schema: dict[str, Any],
        max_output_tokens: int,
        temperature: float,
    ) -> Any:
        from google.genai import types

        client = self._get_client()
        config = types.GenerateContentConfig(
            system_instruction=system_instructions,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            response_mime_type="application/json",
            response_schema=_sanitize_schema_for_gemini(output_json_schema),
        )
        return client.models.generate_content(
            model=self._model,
            contents=user_payload,
            config=config,
        )

    async def generate_structured(
        self,
        *,
        task_type: Literal["REPO_MAP", "DIAGNOSIS", "PLAN", "PATCH", "RECOVER"],
        prompt_version: str,
        system_instructions: str,
        untrusted_context: dict[str, Any],
        output_json_schema: dict[str, Any],
        max_input_tokens: int,
        max_output_tokens: int,
        temperature: float = 0.0,
    ) -> LLMResult:
        framed_input, approx_in_tokens = frame_untrusted_context(
            untrusted_context, max_input_tokens=max_input_tokens
        )
        last_exc: Exception | None = None

        for attempt in range(self._max_retries + 1):
            start_ns = time.monotonic_ns()
            try:
                response = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._invoke_sync,
                        system_instructions=system_instructions,
                        user_payload=framed_input,
                        output_json_schema=output_json_schema,
                        max_output_tokens=max_output_tokens,
                        temperature=temperature,
                    ),
                    timeout=self._timeout,
                )
            except TimeoutError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(0.2 * (attempt + 1))
                    continue
                raise CaretakerError(
                    ErrorCode.ANALYSIS_TIMEOUT,
                    f"LLM structured request timed out after {self._timeout}s.",
                    status_code=504,
                    retryable=True,
                ) from exc
            except CaretakerError:
                raise
            except Exception as exc:
                msg = redact_secrets(str(exc), extra_secrets=(self._api_key,))
                status_code_attr = getattr(exc, "code", None)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg.upper() or "quota" in msg.lower():
                    if attempt < self._max_retries:
                        await asyncio.sleep(0.3 * (attempt + 1))
                        continue
                    raise RateLimitedError("Gemini API quota or rate limit exceeded.") from exc
                non_retryable = status_code_attr in {400, 401, 403, 404} or isinstance(
                    exc, (AttributeError, TypeError)
                )
                last_exc = exc
                if not non_retryable and attempt < self._max_retries:
                    await asyncio.sleep(0.2 * (attempt + 1))
                    continue
                raise CaretakerError(
                    ErrorCode.SERVICE_UNAVAILABLE,
                    f"Gemini provider error during {task_type}.",
                    status_code=502,
                    retryable=not non_retryable,
                    details={"reason": type(exc).__name__},
                ) from exc

            raw_text = str(getattr(response, "text", "") or "")
            if len(raw_text.encode("utf-8", errors="replace")) > MAX_LLM_RESPONSE_BYTES:
                raise ValidationDomainError("LLM structured response exceeded maximum size limit.")
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise ValidationDomainError(
                    "LLM returned malformed JSON.",
                    details={"reason": str(exc)},
                ) from exc
            if not isinstance(parsed, dict):
                raise ValidationDomainError("LLM structured JSON root must be a JSON object.")

            usage = getattr(response, "usage_metadata", None)
            in_tokens = int(getattr(usage, "prompt_token_count", 0) or approx_in_tokens)
            out_tokens = int(
                getattr(usage, "candidates_token_count", 0) or estimate_tokens(raw_text)
            )
            duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
            return LLMResult(
                parsed_json=parsed,
                model=self._model,
                provider=self.provider_name,
                prompt_version=prompt_version,
                input_tokens=in_tokens,
                output_tokens=out_tokens,
                latency_ms=duration_ms,
                estimated_cost_usd=_estimate_cost_usd(self._model, in_tokens, out_tokens),
                raw_metadata={"task_type": task_type},
            )

        raise CaretakerError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "LLM request failed after bounded retries.",
            status_code=503,
            retryable=True,
            details={"reason": type(last_exc).__name__ if last_exc else "unknown"},
        )

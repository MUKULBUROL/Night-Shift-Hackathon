"""Authenticated Control-Plane internal bridge for Omega and Tirion LLM proxy."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, Header, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import get_app_settings, get_db, get_repository_provider
from packages.agent_orchestrator.factory import create_llm_gateway
from packages.agent_orchestrator.scrubber import sanitize_untrusted_text, sanitize_untrusted_value
from packages.analysis_engine.analyzers.sonarqube import SonarQubeClient
from packages.domain.config import Settings
from packages.domain.db.models import AgentRun, Remediation, ScanRun, UsageRecord, Workspace
from packages.domain.enums import AgentRunStatus, UsageMetricType
from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    NotFoundError,
    PolicyBlockedError,
    UnauthorizedError,
)
from packages.domain.identity import verify_tirion_proxy_token
from packages.domain.interfaces import LLMGateway, LLMResult, RepositoryProvider, SandboxAdapter
from packages.domain.logging import request_id_var
from packages.domain.scan_service import execute_scan_run
from packages.domain.schemas import ApiResponse
from packages.remediation.service import (
    stage_plan_and_policy,
    stage_publish_pr,
    stage_sonar_gate,
    stage_tirion_edit,
    stage_verify,
)
from packages.sandbox_adapter.factory import create_sandbox_adapter, create_tirion_worker

router = APIRouter(prefix="/internal", tags=["internal"])


def require_internal_token(
    settings: Annotated[Settings, Depends(get_app_settings)],
    x_caretaker_internal_token: Annotated[str | None, Header()] = None,
) -> None:
    """Validate X-Caretaker-Internal-Token in constant time (never exposed publicly)."""
    expected = settings.caretaker_internal_token.get_secret_value()
    provided = (x_caretaker_internal_token or "").strip()
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise UnauthorizedError("Invalid or missing internal bridge token.")


def _resolve_sandbox_adapter(request: Request, settings: Settings) -> SandboxAdapter:
    adapter: SandboxAdapter | None = getattr(request.app.state, "sandbox_adapter", None)
    return adapter or create_sandbox_adapter(settings)


def _resolve_llm_gateway(request: Request, settings: Settings) -> LLMGateway:
    gw: LLMGateway | None = getattr(request.app.state, "llm_gateway", None)
    return gw or create_llm_gateway(settings)


def _resolve_tirion_worker(request: Request, settings: Settings) -> Any:
    worker = getattr(request.app.state, "tirion_worker", None)
    if worker is not None:
        return worker
    return create_tirion_worker(settings)


@router.post("/scans/{scan_id}/execute-analysis", response_model=ApiResponse[dict[str, Any]])
async def internal_execute_scan_analysis(
    scan_id: UUID,
    request: Request,
    _: Annotated[None, Depends(require_internal_token)],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[dict[str, Any]]:
    """Idempotent Superstep 1 endpoint executed by Omega scan workflow."""
    scan = (await db.execute(select(ScanRun).where(ScanRun.id == scan_id))).scalar_one_or_none()
    if scan is None:
        raise NotFoundError("ScanRun not found.")

    agent_run = (
        await db.execute(select(AgentRun).where(AgentRun.scan_run_id == scan.id))
    ).scalar_one_or_none()

    res = await execute_scan_run(
        db,
        workspace_id=scan.workspace_id,
        scan_id=scan.id,
        provider=provider,
        sandbox_adapter=_resolve_sandbox_adapter(request, settings),
        llm_gateway=_resolve_llm_gateway(request, settings),
        settings=settings,
        agent_run_id=agent_run.id if agent_run else None,
    )
    return ApiResponse(
        data={
            "scan_id": str(res.id),
            "status": res.status,
            "summary_counts": (res.health_summary or {}).get("summary_counts", {}),
        },
        request_id=request_id_var.get() or "",
    )


@router.post("/scans/{scan_id}/sonar-triage", response_model=ApiResponse[dict[str, Any]])
async def internal_sonar_triage(
    scan_id: UUID,
    _: Annotated[None, Depends(require_internal_token)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiResponse[dict[str, Any]]:
    """Idempotent Superstep 2 endpoint returning scan triage & SonarQube summary."""
    scan = (await db.execute(select(ScanRun).where(ScanRun.id == scan_id))).scalar_one_or_none()
    if scan is None:
        raise NotFoundError("ScanRun not found.")
    hs = scan.health_summary or {}
    return ApiResponse(
        data={
            "scan_id": str(scan.id),
            "status": scan.status,
            "summary_counts": hs.get("summary_counts", {}),
            "sonarqube": hs.get("sonarqube", {}),
        },
        request_id=request_id_var.get() or "",
    )


@router.post("/remediations/{remediation_id}/plan", response_model=ApiResponse[dict[str, Any]])
async def internal_remediation_plan(
    remediation_id: UUID,
    request: Request,
    _: Annotated[None, Depends(require_internal_token)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[dict[str, Any]]:
    result = await stage_plan_and_policy(
        db,
        remediation_id=remediation_id,
        settings=settings,
        llm_gateway=_resolve_llm_gateway(request, settings),
    )
    return ApiResponse(data=result, request_id=request_id_var.get() or "")


@router.post(
    "/remediations/{remediation_id}/tirion-edit", response_model=ApiResponse[dict[str, Any]]
)
async def internal_remediation_tirion_edit(
    remediation_id: UUID,
    request: Request,
    _: Annotated[None, Depends(require_internal_token)],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: Annotated[dict[str, Any], Body(default_factory=dict)],
) -> ApiResponse[dict[str, Any]]:
    attempt = int(payload.get("attempt", 0))
    feedback = payload.get("failure_feedback")
    result = await stage_tirion_edit(
        db,
        remediation_id=remediation_id,
        attempt=attempt,
        failure_feedback=str(feedback) if feedback else None,
        settings=settings,
        provider=provider,
        tirion_worker=_resolve_tirion_worker(request, settings),
    )
    return ApiResponse(data=result, request_id=request_id_var.get() or "")


@router.post("/remediations/{remediation_id}/verify", response_model=ApiResponse[dict[str, Any]])
async def internal_remediation_verify(
    remediation_id: UUID,
    request: Request,
    _: Annotated[None, Depends(require_internal_token)],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: Annotated[dict[str, Any], Body(default_factory=dict)],
) -> ApiResponse[dict[str, Any]]:
    attempt = int(payload.get("attempt", 0))
    result = await stage_verify(
        db,
        remediation_id=remediation_id,
        attempt=attempt,
        settings=settings,
        provider=provider,
        sandbox_adapter=_resolve_sandbox_adapter(request, settings),
        sonar_client=SonarQubeClient(settings),
    )
    return ApiResponse(data=result, request_id=request_id_var.get() or "")


@router.post(
    "/remediations/{remediation_id}/sonar-gate", response_model=ApiResponse[dict[str, Any]]
)
async def internal_remediation_sonar_gate(
    remediation_id: UUID,
    request: Request,
    _: Annotated[None, Depends(require_internal_token)],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[dict[str, Any]]:
    result = await stage_sonar_gate(
        db,
        remediation_id=remediation_id,
        settings=settings,
        provider=provider,
        sandbox_adapter=_resolve_sandbox_adapter(request, settings),
        sonar_client=SonarQubeClient(settings),
    )
    return ApiResponse(data=result, request_id=request_id_var.get() or "")


@router.post("/remediations/{remediation_id}/publish", response_model=ApiResponse[dict[str, Any]])
async def internal_remediation_publish(
    remediation_id: UUID,
    _: Annotated[None, Depends(require_internal_token)],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[RepositoryProvider, Depends(get_repository_provider)],
) -> ApiResponse[dict[str, Any]]:
    result = await stage_publish_pr(
        db,
        remediation_id=remediation_id,
        provider=provider,
    )
    return ApiResponse(data=result, request_id=request_id_var.get() or "")


_ACTIVE_TIRION_PROXY_STATUSES = frozenset(
    {
        AgentRunStatus.EDITING.value,
        AgentRunStatus.RECOVERING.value,
    }
)


async def _authorize_and_check_proxy_budgets(
    *,
    db: AsyncSession,
    settings: Settings,
    authorization: str | None,
) -> tuple[Workspace, Remediation, str]:
    scheme, _, raw_token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not raw_token.strip():
        raise UnauthorizedError("Missing scoped Tirion proxy session token.")

    ws_id, rem_id, token_jti = verify_tirion_proxy_token(raw_token, settings)

    ws = (await db.execute(select(Workspace).where(Workspace.id == ws_id))).scalar_one_or_none()
    rem = (
        await db.execute(select(Remediation).where(Remediation.id == rem_id))
    ).scalar_one_or_none()
    if ws is None or rem is None or rem.workspace_id != ws.id:
        raise UnauthorizedError("Unknown workspace or remediation proxy scope.")
    if rem.status not in _ACTIVE_TIRION_PROXY_STATUSES:
        raise UnauthorizedError(
            "Tirion proxy token scope is no longer active for this remediation."
        )
    if settings.global_kill_switch or ws.kill_switch_active:
        raise PolicyBlockedError("LLM proxy blocked because kill switch is active.")
    if not ws.llm_consent_granted:
        raise PolicyBlockedError("Workspace LLM data consent is required.")

    since_24h = datetime.now(UTC) - timedelta(hours=24)
    ws_tokens_row = (
        await db.execute(
            select(
                func.coalesce(func.sum(UsageRecord.quantity), 0),
                func.coalesce(func.sum(UsageRecord.estimated_cost_usd), 0),
            ).where(
                UsageRecord.workspace_id == ws.id,
                UsageRecord.created_at >= since_24h,
                UsageRecord.metric_type.in_(
                    [
                        UsageMetricType.LLM_INPUT_TOKENS.value,
                        UsageMetricType.LLM_OUTPUT_TOKENS.value,
                    ]
                ),
            )
        )
    ).one()
    ws_daily_tokens = int(ws_tokens_row[0] or 0)
    ws_daily_cost = float(ws_tokens_row[1] or 0.0)
    if ws_daily_tokens >= settings.workspace_daily_token_limit:
        raise CaretakerError(
            ErrorCode.BUDGET_EXCEEDED,
            "Workspace daily LLM token budget exceeded.",
            status_code=429,
            retryable=False,
        )
    if ws_daily_cost >= settings.workspace_daily_cost_usd_limit:
        raise CaretakerError(
            ErrorCode.BUDGET_EXCEEDED,
            "Workspace daily LLM cost budget exceeded.",
            status_code=429,
            retryable=False,
        )

    run_reqs = int(
        (
            await db.execute(
                select(func.count(UsageRecord.id)).where(
                    UsageRecord.agent_run_id == rem.agent_run_id,
                    UsageRecord.metric_type == UsageMetricType.LLM_INPUT_TOKENS.value,
                )
            )
        ).scalar_one()
        or 0
    )
    if run_reqs >= settings.llm_max_requests_per_scan:
        raise CaretakerError(
            ErrorCode.BUDGET_EXCEEDED,
            "Remediation LLM request cap exceeded.",
            status_code=429,
            retryable=False,
        )

    run_tokens = int(
        (
            await db.execute(
                select(func.coalesce(func.sum(UsageRecord.quantity), 0)).where(
                    UsageRecord.agent_run_id == rem.agent_run_id,
                    UsageRecord.metric_type.in_(
                        [
                            UsageMetricType.LLM_INPUT_TOKENS.value,
                            UsageMetricType.LLM_OUTPUT_TOKENS.value,
                        ]
                    ),
                )
            )
        ).scalar_one()
        or 0
    )
    if run_tokens >= settings.llm_max_tokens_per_scan:
        raise CaretakerError(
            ErrorCode.BUDGET_EXCEEDED,
            "Remediation LLM token cap exceeded.",
            status_code=429,
            retryable=False,
        )
    return ws, rem, token_jti


async def _invoke_and_meter_proxy(
    *,
    request: Request,
    db: AsyncSession,
    settings: Settings,
    ws: Workspace,
    rem: Remediation,
    token_jti: str,
    context_payload: dict[str, Any],
) -> tuple[str, LLMResult]:
    scrubbed_context = sanitize_untrusted_value(context_payload)
    gw = _resolve_llm_gateway(request, settings)
    res = await gw.generate_structured(
        task_type="PATCH",
        prompt_version="tirion_proxy_v1",
        system_instructions="Respond concisely with JSON describing the requested code edit.",
        untrusted_context=scrubbed_context,
        output_json_schema={
            "type": "object",
            "properties": {"content": {"type": "string"}},
            "required": ["content"],
        },
        max_input_tokens=settings.llm_max_input_tokens,
        max_output_tokens=settings.llm_max_output_tokens,
    )
    content = sanitize_untrusted_text(str(res.parsed_json.get("content") or res.parsed_json))

    call_uid = uuid4().hex[:12]
    if res.input_tokens > 0:
        db.add(
            UsageRecord(
                workspace_id=ws.id,
                repository_id=rem.repository_id,
                agent_run_id=rem.agent_run_id,
                idempotency_key=f"usage:proxy:{rem.id}:{token_jti[:8]}:{call_uid}:in",
                metric_type=UsageMetricType.LLM_INPUT_TOKENS.value,
                provider=res.provider,
                model=res.model,
                quantity=res.input_tokens,
                estimated_cost_usd=Decimal(f"{res.estimated_cost_usd:.6f}"),
            )
        )
    if res.output_tokens > 0:
        db.add(
            UsageRecord(
                workspace_id=ws.id,
                repository_id=rem.repository_id,
                agent_run_id=rem.agent_run_id,
                idempotency_key=f"usage:proxy:{rem.id}:{token_jti[:8]}:{call_uid}:out",
                metric_type=UsageMetricType.LLM_OUTPUT_TOKENS.value,
                provider=res.provider,
                model=res.model,
                quantity=res.output_tokens,
                estimated_cost_usd=Decimal("0.000000"),
            )
        )
    await db.commit()
    return content, res


@router.post("/llm/v1/chat/completions")
async def internal_tirion_llm_proxy(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: Annotated[dict[str, Any], Body()],
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """OpenAI chat/completions Control-Plane LLM proxy for isolated Tirion containers (ADR-016)."""
    ws, rem, token_jti = await _authorize_and_check_proxy_budgets(
        db=db, settings=settings, authorization=authorization
    )
    content, res = await _invoke_and_meter_proxy(
        request=request,
        db=db,
        settings=settings,
        ws=ws,
        rem=rem,
        token_jti=token_jti,
        context_payload={"messages": payload.get("messages", [])},
    )
    return {
        "id": f"chatcmpl_{rem.id.hex[:12]}",
        "object": "chat.completion",
        "model": res.model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": res.input_tokens,
            "completion_tokens": res.output_tokens,
            "total_tokens": res.input_tokens + res.output_tokens,
        },
    }


@router.post("/llm/v1/responses")
async def internal_tirion_responses_proxy(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: Annotated[dict[str, Any], Body()],
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """OpenAI Responses API Control-Plane LLM proxy for Tirion openai_compatible profile."""
    ws, rem, token_jti = await _authorize_and_check_proxy_budgets(
        db=db, settings=settings, authorization=authorization
    )
    content, res = await _invoke_and_meter_proxy(
        request=request,
        db=db,
        settings=settings,
        ws=ws,
        rem=rem,
        token_jti=token_jti,
        context_payload={"input": payload.get("input", [])},
    )
    return {
        "id": f"resp_{rem.id.hex[:12]}",
        "object": "response",
        "status": "completed",
        "model": res.model,
        "output": [
            {
                "type": "message",
                "id": f"msg_{rem.id.hex[:12]}",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": content}],
            }
        ],
        "usage": {
            "input_tokens": res.input_tokens,
            "output_tokens": res.output_tokens,
            "total_tokens": res.input_tokens + res.output_tokens,
        },
    }

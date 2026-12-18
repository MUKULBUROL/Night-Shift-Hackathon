"""Omega Runtime client bridge with idempotency, lease recovery, and HITL interrupts."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import uuid4

from omega_client import ConflictError, connect

from packages.domain.config import Settings
from packages.domain.errors import CaretakerError, ErrorCode

logger = logging.getLogger(__name__)


@dataclass
class OmegaRunHandle:
    """Reference to a submitted or resumed Omega workflow run."""

    thread_id: str
    run_id: str
    status: str
    output: dict[str, Any] | None = None
    supersteps: int = 0


class OmegaWorkflowClientProtocol(Protocol):
    """Abstract Omega workflow bridge for live `omega serve` and deterministic unit tests."""

    async def submit_workflow(
        self,
        *,
        graph_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
    ) -> OmegaRunHandle: ...

    async def get_run(self, run_id: str) -> dict[str, Any]: ...

    async def get_checkpoints(self, run_id: str) -> list[dict[str, Any]]: ...

    async def continue_run_with_lease_recovery(
        self,
        run_id: str,
        *,
        max_wait_seconds: float | None = None,
        poll_interval: float = 1.0,
    ) -> OmegaRunHandle: ...

    async def cancel_run(self, run_id: str, *, thread_id: str | None = None) -> None: ...

    async def list_pending_interrupts(self, run_id: str) -> list[dict[str, Any]]: ...

    async def resolve_interrupt(
        self,
        interrupt_id: str,
        *,
        decision: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]: ...


class OmegaWorkflowClient:
    """Production client communicating with stock `omega serve --run-store-url` via omega-client."""

    def __init__(self, settings: Settings) -> None:
        self._url = settings.omega_serve_url.rstrip("/")
        self._token = settings.omega_bearer_token.get_secret_value()
        self._default_lease_wait = settings.omega_lease_wait_seconds

    def _connect(self) -> Any:
        return connect(self._url, self._token, timeout=45)

    async def submit_workflow(
        self,
        *,
        graph_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
    ) -> OmegaRunHandle:
        def _submit() -> OmegaRunHandle:
            client = self._connect()
            thread = client.threads.create(graph_id=graph_id, metadata=metadata or {})
            thread_id = str(thread["id"])
            run = client.runs.create(
                {"input": payload},
                thread_id=thread_id,
                durability="sync",
                idempotency_key=idempotency_key,
            )
            run_id = str(run["id"])
            if wait and run.get("status") in {"queued", "running"}:
                run = client.runs.join(run_id)
            return OmegaRunHandle(
                thread_id=str(run.get("thread_id") or thread_id),
                run_id=run_id,
                status=str(run.get("status") or "queued"),
                output=run.get("output"),
                supersteps=int(run.get("supersteps") or 0),
            )

        try:
            return await asyncio.to_thread(_submit)
        except Exception as exc:
            raise CaretakerError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "Failed to submit workflow to Omega runtime.",
                status_code=503,
                retryable=True,
                details={"graph_id": graph_id, "reason": type(exc).__name__},
            ) from exc

    async def get_run(self, run_id: str) -> dict[str, Any]:
        def _get() -> dict[str, Any]:
            client = self._connect()
            return dict(client.runs.get(run_id))

        return await asyncio.to_thread(_get)

    async def get_checkpoints(self, run_id: str) -> list[dict[str, Any]]:
        def _cps() -> list[dict[str, Any]]:
            client = self._connect()
            res = client.runs.checkpoints(run_id)
            return list(res.get("items") or [])

        return await asyncio.to_thread(_cps)

    async def continue_run_with_lease_recovery(
        self,
        run_id: str,
        *,
        max_wait_seconds: float | None = None,
        poll_interval: float = 1.0,
    ) -> OmegaRunHandle:
        """Wait for Omega runtime lease expiry on 409 ConflictError and call continue_run."""
        wait_budget = max_wait_seconds if max_wait_seconds is not None else self._default_lease_wait
        deadline = asyncio.get_running_loop().time() + wait_budget
        while True:
            run = await self.get_run(run_id)
            status = str(run.get("status") or "")
            if status in {"succeeded", "failed", "cancelled"}:
                return OmegaRunHandle(
                    thread_id=str(run.get("thread_id") or ""),
                    run_id=run_id,
                    status=status,
                    output=run.get("output"),
                    supersteps=int(run.get("supersteps") or 0),
                )
            if status in {"interrupted", "paused"}:
                try:
                    resumed = await asyncio.to_thread(
                        lambda: dict(self._connect().runs.continue_run(run_id))
                    )
                    if resumed.get("status") in {"queued", "running"}:
                        resumed = await asyncio.to_thread(
                            lambda: dict(self._connect().runs.join(run_id))
                        )
                    return OmegaRunHandle(
                        thread_id=str(resumed.get("thread_id") or run.get("thread_id") or ""),
                        run_id=run_id,
                        status=str(resumed.get("status") or "succeeded"),
                        output=resumed.get("output"),
                        supersteps=int(resumed.get("supersteps") or 0),
                    )
                except ConflictError:
                    pass
            if asyncio.get_running_loop().time() >= deadline:
                raise CaretakerError(
                    ErrorCode.SERVICE_UNAVAILABLE,
                    "Timed out waiting for Omega runtime lease expiry to resume crashed run.",
                    status_code=503,
                    retryable=True,
                    details={"omega_run_id": run_id, "last_status": status},
                )
            await asyncio.sleep(poll_interval)

    async def cancel_run(self, run_id: str, *, thread_id: str | None = None) -> None:
        def _cancel() -> None:
            client = self._connect()
            if thread_id:
                client.runs.cancel(run_id, thread_id=thread_id, action="interrupt")
            else:
                client.runs.cancel(run_id, action="interrupt")

        try:
            await asyncio.to_thread(_cancel)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Omega run cancel returned non-fatal error",
                extra={
                    "event_name": "omega.cancel_warning",
                    "extra_data": {"run_id": run_id, "reason": type(exc).__name__},
                },
            )

    async def list_pending_interrupts(self, run_id: str) -> list[dict[str, Any]]:
        def _list() -> list[dict[str, Any]]:
            client = self._connect()
            res = client.interrupts.list(status="pending", run_id=run_id)
            return list(res.get("items") or [])

        return await asyncio.to_thread(_list)

    async def resolve_interrupt(
        self,
        interrupt_id: str,
        *,
        decision: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        def _resolve() -> dict[str, Any]:
            client = self._connect()
            res = client.interrupts.resolve(
                interrupt_id,
                decision,
                idempotency_key=idempotency_key,
            )
            return dict(res)

        return await asyncio.to_thread(_resolve)


@dataclass
class _MockRunState:
    thread_id: str
    run_id: str
    graph_id: str
    status: str
    payload: dict[str, Any]
    completed_steps: list[str] = field(default_factory=list)
    pending_steps: list[str] = field(default_factory=list)
    checkpoints: list[dict[str, Any]] = field(default_factory=list)
    output: dict[str, Any] | None = None
    interrupts: list[dict[str, Any]] = field(default_factory=list)
    lease_polls_remaining: int = 0


class InMemoryOmegaWorkflowClient:
    """Deterministic Omega double modeling checkpoints, 409 lease expiry, idempotency, and HITL."""

    def __init__(self) -> None:
        self._runs: dict[str, _MockRunState] = {}
        self._by_idem: dict[str, str] = {}
        self.step_executions: dict[str, list[str]] = {}
        self.cancelled_run_ids: list[str] = []

    async def submit_workflow(
        self,
        *,
        graph_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
    ) -> OmegaRunHandle:
        if idempotency_key in self._by_idem:
            existing = self._runs[self._by_idem[idempotency_key]]
            return OmegaRunHandle(
                thread_id=existing.thread_id,
                run_id=existing.run_id,
                status=existing.status,
                output=existing.output,
                supersteps=len(existing.checkpoints),
            )
        thread_id = f"thread_{uuid4().hex[:12]}"
        run_id = f"workflow_run_{uuid4().hex[:12]}"
        steps = list(
            payload.get("_steps")
            or ["prepare_and_analyze", "sonar_ingest_and_triage", "complete_scan"]
        )
        state = _MockRunState(
            thread_id=thread_id,
            run_id=run_id,
            graph_id=graph_id,
            status="queued",
            payload=dict(payload),
            pending_steps=steps,
        )
        self._runs[run_id] = state
        self._by_idem[idempotency_key] = run_id
        self.step_executions[run_id] = []
        if wait:
            await self.advance_until(run_id)
        return OmegaRunHandle(
            thread_id=thread_id,
            run_id=run_id,
            status=state.status,
            output=state.output,
            supersteps=len(state.checkpoints),
        )

    async def advance_until(self, run_id: str, *, crash_on_step: str | None = None) -> None:
        state = self._runs[run_id]
        if state.status in {"cancelled", "succeeded", "failed"}:
            return
        state.status = "running"
        while state.pending_steps:
            next_step = state.pending_steps[0]
            self.step_executions.setdefault(run_id, []).append(next_step)
            if crash_on_step and next_step == crash_on_step:
                # Simulate SIGKILL in flight: checkpoint stays before crash step
                state.lease_polls_remaining = 2
                return
            state.pending_steps.pop(0)
            state.completed_steps.append(next_step)
            state.checkpoints.insert(
                0,
                {
                    "checkpoint": {
                        "superstep": len(state.completed_steps),
                        "completedNodeIds": list(state.completed_steps),
                        "nextNodeIds": list(state.pending_steps),
                    }
                },
            )
        state.status = "succeeded"
        state.output = {"completed_steps": list(state.completed_steps)}

    async def get_run(self, run_id: str) -> dict[str, Any]:
        state = self._runs[run_id]
        if state.status == "running" and state.lease_polls_remaining > 0:
            state.lease_polls_remaining -= 1
            if state.lease_polls_remaining == 0:
                state.status = "interrupted"
        return {
            "id": state.run_id,
            "thread_id": state.thread_id,
            "status": state.status,
            "output": state.output,
            "supersteps": len(state.checkpoints),
        }

    async def get_checkpoints(self, run_id: str) -> list[dict[str, Any]]:
        return list(self._runs[run_id].checkpoints)

    async def continue_run_with_lease_recovery(
        self,
        run_id: str,
        *,
        max_wait_seconds: float | None = None,
        poll_interval: float = 0.01,
    ) -> OmegaRunHandle:
        deadline = asyncio.get_running_loop().time() + (max_wait_seconds or 10.0)
        while True:
            run = await self.get_run(run_id)
            if run["status"] == "interrupted":
                await self.advance_until(run_id)
                updated = self._runs[run_id]
                return OmegaRunHandle(
                    thread_id=updated.thread_id,
                    run_id=run_id,
                    status=updated.status,
                    output=updated.output,
                    supersteps=len(updated.checkpoints),
                )
            if run["status"] in {"succeeded", "failed", "cancelled"}:
                return OmegaRunHandle(
                    thread_id=run["thread_id"],
                    run_id=run_id,
                    status=run["status"],
                    output=run.get("output"),
                    supersteps=run["supersteps"],
                )
            if asyncio.get_running_loop().time() >= deadline:
                raise CaretakerError(
                    ErrorCode.SERVICE_UNAVAILABLE,
                    "Timed out waiting for mock Omega lease expiry.",
                    status_code=503,
                )
            await asyncio.sleep(poll_interval)

    async def cancel_run(self, run_id: str, *, thread_id: str | None = None) -> None:
        self.cancelled_run_ids.append(run_id)
        if run_id in self._runs:
            self._runs[run_id].status = "cancelled"

    async def list_pending_interrupts(self, run_id: str) -> list[dict[str, Any]]:
        state = self._runs.get(run_id)
        if state is None:
            return []
        return [i for i in state.interrupts if i.get("status") == "pending"]

    async def resolve_interrupt(
        self,
        interrupt_id: str,
        *,
        decision: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        for state in self._runs.values():
            for intr in state.interrupts:
                if intr["id"] == interrupt_id:
                    intr["status"] = "resolved"
                    intr["decision"] = decision
                    return dict(intr)
        return {"id": interrupt_id, "status": "resolved", "decision": decision}

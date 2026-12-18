"""Isolated Tirion bounded coding-worker adapter (M7-01 / ADR-011 / ADR-015 / OD-14)."""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import uuid4

from packages.domain.config import Settings
from packages.domain.errors import CaretakerError, ErrorCode, PolicyBlockedError
from packages.domain.logging import collect_sensitive_secrets, redact_secrets
from packages.sandbox_adapter.allowlist import (
    FORBIDDEN_SANDBOX_ENV_KEYS,
    validate_checkout_proxy_url,
    validate_clone_url,
    validate_commit_sha,
    validate_diff_against_allowed_paths,
)
from packages.sandbox_adapter.docker_adapter import _write_file_via_stdin_sync

logger = logging.getLogger(__name__)
_TIRION_SETTINGS_PATH = "/home/sandbox/.tirion/config/user-settings.toml"
_TIRION_ASKPASS_PATH = "/tmp/.askpass"  # noqa: S108


@dataclass(frozen=True)
class TirionEditRequest:
    """Bounded edit request passed to an isolated Tirion coding sandbox."""

    run_id: str
    clone_url: str
    commit_sha: str
    prompt: str
    allowed_paths: list[str]
    prohibited_paths: list[str]
    proxy_url: str
    proxy_session_token: str
    model: str = "caretaker-proxy"
    timeout_seconds: int = 300
    read_token: str | None = None


@dataclass(frozen=True)
class TirionEditResult:
    """Structured result extracted from Tirion `--format result-json` + git diff."""

    exit_code: int
    outcome_status: str
    diff_text: str
    edited_files: list[str]
    final_text: str
    input_tokens: int
    output_tokens: int
    tool_errors: int
    duration_ms: int
    session_id: str | None = None
    raw_result: dict[str, Any] = field(default_factory=dict)


class TirionWorkerProtocol(Protocol):
    """Protocol implemented by Docker TirionSandboxAdapter and MockTirionWorker."""

    async def execute_bounded_edit(self, request: TirionEditRequest) -> TirionEditResult: ...


def render_tirion_settings_toml(request: TirionEditRequest) -> str:
    """Render locked ADR-011 / OD-14 Tirion TOML config with telemetry disabled."""
    allow_rules = ['"Read(src/**)"', '"Search(src/**)"']
    for path in request.allowed_paths:
        escaped = path.replace('"', "")
        allow_rules.append(f'"Edit({escaped})"')

    deny_rules = [
        '"Bash(*)"',
        '"WebFetch(*)"',
        '"WebSearch(*)"',
        '"MCP(*)"',
        '"Publish(*)"',
        '"Agent(*)"',
    ]
    for path in request.prohibited_paths:
        escaped = path.replace('"', "")
        deny_rules.append(f'"Edit({escaped})"')

    allow_block = ",\n  ".join(allow_rules)
    deny_block = ",\n  ".join(deny_rules)

    return f"""schema_version = 1

[telemetry]
enabled = false

[traces]
uploads_enabled = false

[service]
in_process = true

[provider_profiles.openai_compatible]
base_url = "{request.proxy_url}"
allow_unsafe_endpoint = true
authentication.primary = {{ source = "environment", name = "CARETAKER_LLM_PROXY_TOKEN" }}

[model_profiles.caretaker_build]
provider_profile = "openai_compatible"
base_model = "{request.model}"

[roles]
build = "caretaker_build"
utility = "caretaker_build"

[permissions]
access = {{ profile = "caretaker" }}
allow = [
  {allow_block}
]
deny = [
  {deny_block}
]

[access_profiles.caretaker]
edit = "ask"
shell = "deny"
network = "deny"
approval_review_enabled = false

[permissions.shell_sandbox]
mode = "external"
"""


def parse_tirion_result_json(stdout: str) -> dict[str, Any]:
    """Extract the structured `result-json` line from Tirion stdout."""
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if line.startswith("{") and '"schema_version"' in line:
            try:
                return dict(json.loads(line))
            except json.JSONDecodeError:
                continue
    return {}


class TirionDockerAdapter:
    """Hardened Docker runner for Tirion coding tasks (AT-15 secret isolation)."""

    def __init__(
        self,
        settings: Settings,
        *,
        docker_client: Any | None = None,
        allow_local_fixture_clone: bool = False,
    ) -> None:
        self._settings = settings
        self._docker_client = docker_client
        self._allow_local_fixture_clone = allow_local_fixture_clone
        self._extra_secrets: tuple[str, ...] = collect_sensitive_secrets(settings)

    def _validate_internal_network_sync(self, client: Any, network_name: str | None) -> Any:
        """Require explicit Docker network with Internal=True (no bridge fallback)."""
        cleaned = (network_name or "").strip()
        if not cleaned or cleaned.lower() in {"bridge", "host"}:
            raise PolicyBlockedError(
                "Tirion sandbox requires an explicit internal Docker network "
                "(tirion_sandbox_network with Internal=True); 'bridge'/'host' is forbidden.",
                details={"network": cleaned or None},
            )
        try:
            network = client.networks.get(cleaned)
        except Exception as exc:
            raise CaretakerError(
                ErrorCode.SANDBOX_PROVISION_FAILED,
                "Configured Tirion internal Docker network could not be loaded.",
                status_code=503,
                retryable=True,
                details={"network": cleaned, "reason": type(exc).__name__},
            ) from exc
        attrs = getattr(network, "attrs", None)
        if not isinstance(attrs, dict) or attrs.get("Internal") is not True:
            raise PolicyBlockedError(
                "Tirion Docker network must have Internal=True to block direct egress.",
                details={"network": cleaned},
            )
        return network

    def _get_client(self) -> Any:
        if self._docker_client is not None:
            return self._docker_client
        try:
            import docker

            self._docker_client = docker.from_env()
            return self._docker_client
        except Exception as exc:
            raise CaretakerError(
                ErrorCode.SANDBOX_PROVISION_FAILED,
                "Docker runtime unavailable for Tirion sandbox.",
                status_code=503,
                retryable=True,
                details={"reason": type(exc).__name__},
            ) from exc

    def build_container_env(self, request: TirionEditRequest) -> dict[str, str]:
        """Construct Tirion container environment excluding all forbidden platform secrets."""
        env = {
            "HOME": "/home/sandbox",
            "TIRION_HOME": "/home/sandbox/.tirion",
            "GIT_TERMINAL_PROMPT": "0",
            "LANG": "C.UTF-8",
            "CI": "true",
            "TIRION_TELEMETRY_ENABLED": "false",
            "TIRION_TRACE_UPLOADS_ENABLED": "false",
            "CARETAKER_LLM_PROXY_TOKEN": request.proxy_session_token,
        }
        leaked = set(env.keys()) & FORBIDDEN_SANDBOX_ENV_KEYS
        if leaked:
            raise PolicyBlockedError(
                "Forbidden platform secret keys detected in Tirion sandbox env.",
                details={"keys": sorted(leaked)},
            )
        return env

    async def execute_bounded_edit(self, request: TirionEditRequest) -> TirionEditResult:
        """Provision isolated Tirion container, run bounded edit, collect diff, destroy."""
        safe_sha = validate_commit_sha(request.commit_sha)
        safe_url = validate_clone_url(
            request.clone_url, allow_local_fixture=self._allow_local_fixture_clone
        )
        if not request.allowed_paths:
            raise PolicyBlockedError("Tirion execution requires non-empty allowed_paths.")

        env = self.build_container_env(request)
        toml_text = render_tirion_settings_toml(request)
        client = self._get_client()

        tirion_network_name = (self._settings.tirion_sandbox_network or "").strip()
        await asyncio.to_thread(
            self._validate_internal_network_sync,
            client,
            tirion_network_name,
        )

        checkout_env: dict[str, str] = {"GIT_TERMINAL_PROMPT": "0"}
        attached_checkout_net: Any | None = None
        if safe_url.startswith("https://"):
            checkout_net_name = (
                self._settings.sandbox_checkout_network or tirion_network_name
            ).strip()
            if not checkout_net_name and not self._settings.sandbox_allow_unproxied_checkout:
                raise PolicyBlockedError(
                    "HTTPS checkout requires an internal checkout network with egress proxy."
                )
            if not self._settings.sandbox_allow_unproxied_checkout:
                safe_proxy = validate_checkout_proxy_url(self._settings.sandbox_checkout_proxy_url)
                checkout_env["HTTPS_PROXY"] = safe_proxy
                checkout_env["https_proxy"] = safe_proxy
                checkout_env["NO_PROXY"] = ""
                checkout_env["no_proxy"] = ""
            if checkout_net_name and checkout_net_name != tirion_network_name:
                attached_checkout_net = await asyncio.to_thread(
                    self._validate_internal_network_sync,
                    client,
                    checkout_net_name,
                )

        container_name = f"caretaker-tirion-{request.run_id[:16]}-{uuid4().hex[:8]}"
        expires_at = (
            datetime.now(UTC) + timedelta(seconds=request.timeout_seconds + 120)
        ).isoformat()

        extra_secrets = self._extra_secrets + tuple(
            s for s in (request.proxy_session_token, request.read_token) if s
        )

        create_kwargs: dict[str, Any] = {
            "image": self._settings.tirion_sandbox_image,
            "name": container_name,
            "command": ["sleep", str(request.timeout_seconds + 120)],
            "detach": True,
            "user": "10001:10001",
            "working_dir": "/workspace",
            "environment": env,
            "read_only": True,
            "tmpfs": {
                "/workspace": "rw,exec,nosuid,nodev,uid=10001,gid=10001,size=4096m",
                "/home/sandbox": "rw,exec,nosuid,nodev,uid=10001,gid=10001,size=512m",
                "/tmp": "rw,exec,nosuid,nodev,uid=10001,gid=10001,size=512m",  # noqa: S108
            },
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "privileged": False,
            "network": tirion_network_name,
            "nano_cpus": 2_000_000_000,
            "mem_limit": "4096m",
            "pids_limit": 256,
            "labels": {
                "caretaker.managed": "true",
                "caretaker.kind": "tirion",
                "caretaker.run_id": request.run_id,
                "caretaker.expires_at": expires_at,
            },
        }
        container = await asyncio.to_thread(client.containers.run, **create_kwargs)
        start_ns = time.monotonic_ns()
        try:
            # Stage TOML settings inside $TIRION_HOME/config/user-settings.toml
            mkdir_cmd = (
                "mkdir -p /home/sandbox/.tirion/config && "
                "chmod 700 /home/sandbox/.tirion /home/sandbox/.tirion/config"
            )
            mkdir_res = await asyncio.to_thread(
                container.exec_run,
                ["sh", "-c", mkdir_cmd],
                user="10001:10001",
            )
            if int(mkdir_res.exit_code) != 0:
                raise CaretakerError(
                    ErrorCode.INTERNAL_ERROR,
                    "Failed to prepare Tirion configuration directory.",
                    status_code=500,
                )
            await asyncio.to_thread(
                _write_file_via_stdin_sync,
                client,
                container.id,
                _TIRION_SETTINGS_PATH,
                toml_text.encode("utf-8"),
                mode="600",
            )

            # Checkout pinned SHA using transient GIT_ASKPASS when read_token is present
            try:
                if request.read_token:
                    quoted_token = shlex.quote(request.read_token)
                    askpass_bytes = f"#!/bin/sh\nprintf '%s\\n' {quoted_token}\n".encode()
                    await asyncio.to_thread(
                        _write_file_via_stdin_sync,
                        client,
                        container.id,
                        _TIRION_ASKPASS_PATH,
                        askpass_bytes,
                        mode="700",
                    )
                    checkout_env["GIT_ASKPASS"] = _TIRION_ASKPASS_PATH

                if attached_checkout_net is not None:
                    await asyncio.to_thread(attached_checkout_net.connect, container)

                checkout_cmd = (
                    f"git init -q /workspace && cd /workspace && "
                    f"git fetch -q --depth 1 {shlex.quote(safe_url)} {shlex.quote(safe_sha)} && "
                    f"git checkout -q --detach FETCH_HEAD"
                )
                checkout_res = await asyncio.to_thread(
                    container.exec_run,
                    ["sh", "-c", checkout_cmd],
                    user="10001:10001",
                    workdir="/workspace",
                    environment=checkout_env,
                    demux=True,
                )
                if int(checkout_res.exit_code) != 0:
                    c_out, c_err = (
                        checkout_res.output
                        if isinstance(checkout_res.output, tuple)
                        else (checkout_res.output, b"")
                    )
                    err_text = redact_secrets(
                        ((c_err or b"") + (c_out or b"")).decode("utf-8", errors="replace"),
                        extra_secrets=extra_secrets,
                    )
                    raise CaretakerError(
                        ErrorCode.SANDBOX_PROVISION_FAILED,
                        "Pinned commit checkout failed inside Tirion sandbox.",
                        status_code=502,
                        retryable=True,
                        details={
                            "exit_code": int(checkout_res.exit_code),
                            "stderr": err_text[:500],
                        },
                    )
            finally:
                if attached_checkout_net is not None:
                    try:
                        await asyncio.to_thread(
                            attached_checkout_net.disconnect, container, force=True
                        )
                    except Exception:  # noqa: BLE001, S110
                        pass
                if request.read_token:
                    await asyncio.to_thread(
                        container.exec_run,
                        ["rm", "-f", _TIRION_ASKPASS_PATH],
                        user="10001:10001",
                    )

            # Execute bounded Tirion CLI
            tirion_argv = [
                "/usr/local/bin/tirion",
                "--in-process",
                "--ephemeral",
                "--shell-sandbox",
                "external",
                "--access-profile",
                "caretaker",
                "--prompt-permission-mode",
                "fail-on-ask",
                "--deny-tool",
                "shell",
                "--format",
                "result-json",
                "--prompt",
                request.prompt,
            ]
            exec_res = await asyncio.wait_for(
                asyncio.to_thread(
                    container.exec_run,
                    tirion_argv,
                    user="10001:10001",
                    workdir="/workspace",
                    demux=True,
                ),
                timeout=request.timeout_seconds,
            )
            raw_out, _ = (
                exec_res.output if isinstance(exec_res.output, tuple) else (exec_res.output, b"")
            )
            stdout = redact_secrets(
                (raw_out or b"").decode("utf-8", errors="replace"),
                extra_secrets=extra_secrets,
            )
            parsed = parse_tirion_result_json(stdout)

            diff_res = await asyncio.to_thread(
                container.exec_run,
                ["sh", "-c", "git add -N . && git diff"],
                user="10001:10001",
                workdir="/workspace",
                demux=True,
            )
            diff_out, _ = (
                diff_res.output if isinstance(diff_res.output, tuple) else (diff_res.output, b"")
            )
            diff_text = redact_secrets(
                (diff_out or b"").decode("utf-8", errors="replace"),
                extra_secrets=extra_secrets,
            )
            edited_files = (
                validate_diff_against_allowed_paths(diff_text, request.allowed_paths)
                if diff_text.strip()
                else []
            )
            usage = (parsed.get("usage") or {}).get("session") or {}
            duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
            return TirionEditResult(
                exit_code=int(exec_res.exit_code),
                outcome_status=str((parsed.get("outcome") or {}).get("status") or "unknown"),
                diff_text=diff_text,
                edited_files=edited_files,
                final_text=str(parsed.get("final_text") or ""),
                input_tokens=int(usage.get("input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                tool_errors=int((parsed.get("tools") or {}).get("errors") or 0),
                duration_ms=duration_ms,
                session_id=parsed.get("session_id"),
                raw_result=parsed,
            )
        finally:
            try:
                await asyncio.to_thread(container.remove, force=True, v=True)
            except Exception:  # noqa: BLE001, S110
                pass


class MockTirionWorker:
    """Deterministic Tirion worker double enforcing TOML/env isolation and allowed_paths."""

    def __init__(self) -> None:
        self.requests: list[TirionEditRequest] = []
        self.rendered_tomls: list[str] = []
        self.canned_diffs_by_attempt: dict[int, str] = {}
        self.default_diff: str = ""
        self.fail_exit_code: int = 0
        self.tool_errors: int = 0

    async def execute_bounded_edit(self, request: TirionEditRequest) -> TirionEditResult:
        validate_commit_sha(request.commit_sha)
        validate_clone_url(request.clone_url)
        toml_text = render_tirion_settings_toml(request)
        self.requests.append(request)
        self.rendered_tomls.append(toml_text)

        attempt = len(self.requests) - 1
        diff_text = self.canned_diffs_by_attempt.get(attempt, self.default_diff)
        edited_files = (
            validate_diff_against_allowed_paths(diff_text, request.allowed_paths)
            if diff_text.strip()
            else []
        )
        return TirionEditResult(
            exit_code=self.fail_exit_code,
            outcome_status="completed" if self.fail_exit_code == 0 else "failed",
            diff_text=diff_text,
            edited_files=edited_files,
            final_text=json.dumps({"edited_files": edited_files}),
            input_tokens=450,
            output_tokens=180,
            tool_errors=self.tool_errors,
            duration_ms=120,
            session_id=f"tirion_mock_{attempt}",
        )

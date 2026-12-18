"""Hardened ephemeral Docker SandboxAdapter enforcing isolation, offline builds, and cleanup."""

from __future__ import annotations

import asyncio
import logging
import shlex
import socket
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from packages.domain.config import Settings
from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    PolicyBlockedError,
    ValidationDomainError,
)
from packages.domain.interfaces import SandboxExecResult, SandboxLimits
from packages.domain.logging import collect_sensitive_secrets, redact_secrets
from packages.github_integration.safety import MAX_FILE_READ_BYTES, ensure_safe_readable_path
from packages.sandbox_adapter.allowlist import (
    FORBIDDEN_SANDBOX_ENV_KEYS,
    prepare_offline_maven_argv,
    validate_allowlisted_command,
    validate_checkout_proxy_url,
    validate_clone_url,
    validate_commit_sha,
    validate_diff_against_allowed_paths,
)
from packages.sandbox_adapter.models import SandboxLifecycleState, SandboxRecord

logger = logging.getLogger(__name__)

MAX_OUTPUT_CHARS = 256_000
_CONTAINER_TMP_DIR = "/tmp"  # noqa: S108 - ephemeral container tmpfs mount
_CONTAINER_M2_DIR = "/tmp/m2"  # noqa: S108 - ephemeral container tmpfs Maven home

_SANDBOX_BASE_ENV: dict[str, str] = {
    "HOME": _CONTAINER_M2_DIR,
    "MAVEN_CONFIG": f"{_CONTAINER_M2_DIR}/.m2",
    "GIT_TERMINAL_PROMPT": "0",
    "LANG": "C.UTF-8",
    "CI": "true",
}

_CHECKOUT_INIT_SCRIPT = (
    "set -eu; "
    "trap 'rm -f /tmp/.askpass' EXIT; "
    "git init -q /workspace; "
    "cd /workspace; "
    "if [ -f /tmp/.askpass ]; then "
    "GIT_ASKPASS=/tmp/.askpass git fetch -q --depth 1 "
    '"$CARETAKER_CLONE_URL" "$CARETAKER_COMMIT_SHA"; '
    'else git fetch -q --depth 1 "$CARETAKER_CLONE_URL" "$CARETAKER_COMMIT_SHA"; fi; '
    "git checkout -q --detach FETCH_HEAD; "
    "rm -f /tmp/.askpass; "
    'ACTUAL_SHA=$(git rev-parse HEAD); test "$ACTUAL_SHA" = "$CARETAKER_COMMIT_SHA"; '
    "printf '%s' \"$ACTUAL_SHA\""
)

_APPLY_DIFF_SCRIPT = (
    "set -eu; "
    "trap 'rm -f /tmp/.patch.diff' EXIT; "
    "cd /workspace; "
    "git apply --check /tmp/.patch.diff; "
    "git apply /tmp/.patch.diff"
)

_READ_WORKSPACE_FILE_SCRIPT = (
    "set -eu; "
    'TARGET="$1"; '
    'MAX_BYTES="$2"; '
    'if [ -L "$TARGET" ]; then echo "SYMLINK_BLOCKED" >&2; exit 41; fi; '
    'REAL=$(realpath -e "$TARGET"); '
    'case "$REAL" in /workspace/*) ;; *) echo "ESCAPE_BLOCKED" >&2; exit 42;; esac; '
    'if [ ! -f "$REAL" ]; then echo "NOT_FILE" >&2; exit 43; fi; '
    'SIZE=$(wc -c < "$REAL"); '
    'if [ "$SIZE" -gt "$MAX_BYTES" ]; then echo "TOO_LARGE" >&2; exit 44; fi; '
    'exec cat "$REAL"'
)


def _sanitize_output(raw: bytes | None, extra_secrets: tuple[str, ...] = ()) -> str:
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace")
    redacted = redact_secrets(text, extra_secrets=extra_secrets)
    if len(redacted) > MAX_OUTPUT_CHARS:
        return redacted[:MAX_OUTPUT_CHARS] + "\n...[TRUNCATED]"
    return redacted


def _write_file_via_stdin_sync(
    client: Any,
    container_id: str,
    target_path: str,
    content: bytes,
    *,
    mode: str,
) -> None:
    """Stream file bytes into a container tmpfs mount via Docker exec stdin."""
    quoted_path = shlex.quote(target_path)
    script = f"umask 077 && cat > {quoted_path} && chmod {mode} {quoted_path}"
    exec_obj = client.api.exec_create(
        container_id,
        ["sh", "-c", script],
        stdin=True,
        tty=False,
        user="10001:10001",
    )
    sock = client.api.exec_start(exec_obj["Id"], detach=False, tty=False, stream=False, socket=True)
    try:
        raw_sock = getattr(sock, "_sock", sock)
        raw_sock.sendall(content)
        if hasattr(raw_sock, "shutdown"):
            raw_sock.shutdown(socket.SHUT_WR)
        while raw_sock.recv(4096):
            pass
    finally:
        sock.close()
    info = client.api.exec_inspect(exec_obj["Id"])
    if int(info.get("ExitCode", 1)) != 0:
        raise CaretakerError(
            ErrorCode.INTERNAL_ERROR,
            "Failed to stage payload inside sandbox container.",
            status_code=500,
        )


class DockerSandboxAdapter:
    """Hardened ephemeral Docker container SandboxAdapter implementation."""

    def __init__(
        self,
        settings: Settings,
        *,
        docker_client: Any | None = None,
        allow_local_fixture_clone: bool = False,
    ) -> None:
        self._settings = settings
        self._image = settings.sandbox_java_image
        self._checkout_network = settings.sandbox_checkout_network
        self._checkout_proxy_url = settings.sandbox_checkout_proxy_url
        self._allow_unproxied_checkout = settings.sandbox_allow_unproxied_checkout
        self._hard_ttl_seconds = settings.sandbox_hard_ttl_seconds
        self._docker_client = docker_client
        self._allow_local_fixture_clone = allow_local_fixture_clone
        self._records: dict[str, SandboxRecord] = {}
        self._containers: dict[str, Any] = {}
        self._extra_secrets: tuple[str, ...] = collect_sensitive_secrets(settings)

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
                "Docker sandbox runtime is unavailable.",
                status_code=503,
                retryable=True,
                details={"reason": type(exc).__name__},
            ) from exc

    def _require_ready_record(self, sandbox_id: str) -> tuple[SandboxRecord, Any]:
        record = self._records.get(sandbox_id)
        container = self._containers.get(sandbox_id)
        if record is None or container is None:
            raise ValidationDomainError(
                "Sandbox instance not found.", details={"sandbox_id": sandbox_id}
            )
        if record.state == SandboxLifecycleState.DESTROYED:
            raise ValidationDomainError(
                "Sandbox instance has already been destroyed.",
                details={"sandbox_id": sandbox_id},
            )
        return record, container

    def get_record(self, sandbox_id: str) -> SandboxRecord | None:
        """Return control-plane lifecycle record for a sandbox_id."""
        return self._records.get(sandbox_id)

    async def provision(self, run_id: str, limits: SandboxLimits) -> str:
        """Provision a hardened non-root Docker container with strict cgroups and no network."""
        if (
            limits.cpu_count <= 0
            or limits.memory_mb < 256
            or limits.pids_limit < 16
            or limits.timeout_seconds < 10
        ):
            raise ValidationDomainError("Invalid sandbox resource limits.")

        if set(_SANDBOX_BASE_ENV.keys()) & FORBIDDEN_SANDBOX_ENV_KEYS:
            raise PolicyBlockedError("Forbidden platform secret keys detected in sandbox env.")

        sandbox_id = f"sbx_{run_id[:20]}_{uuid4().hex[:8]}"
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self._hard_ttl_seconds)
        record = SandboxRecord(
            sandbox_id=sandbox_id,
            run_id=run_id,
            container_id=None,
            limits=limits,
            state=SandboxLifecycleState.PROVISIONING,
            created_at=now,
            expires_at=expires_at,
            network_isolated=True,
        )

        client = self._get_client()
        create_kwargs: dict[str, Any] = {
            "image": self._image,
            "name": f"caretaker-{sandbox_id}",
            "command": ["sleep", str(self._hard_ttl_seconds)],
            "detach": True,
            "user": "10001:10001",
            "working_dir": "/workspace",
            "environment": dict(_SANDBOX_BASE_ENV),
            "read_only": True,
            "tmpfs": {
                "/workspace": f"rw,exec,nosuid,nodev,uid=10001,gid=10001,size={limits.disk_mb}m",
                _CONTAINER_TMP_DIR: "rw,exec,nosuid,nodev,uid=10001,gid=10001,size=1024m",
            },
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "privileged": False,
            "network_disabled": True,
            "nano_cpus": int(limits.cpu_count * 1_000_000_000),
            "mem_limit": f"{limits.memory_mb}m",
            "memswap_limit": f"{limits.memory_mb}m",
            "pids_limit": limits.pids_limit,
            "labels": {
                "caretaker.managed": "true",
                "caretaker.run_id": run_id,
                "caretaker.sandbox_id": sandbox_id,
                "caretaker.expires_at": expires_at.isoformat(),
            },
        }

        container: Any | None = None
        try:
            container = await asyncio.to_thread(client.containers.create, **create_kwargs)
            await asyncio.to_thread(container.start)
        except Exception as exc:
            if container is not None:
                try:
                    await asyncio.to_thread(container.remove, force=True, v=True)
                except Exception:  # noqa: BLE001, S110
                    pass
            record.state = SandboxLifecycleState.FAILED
            self._records[sandbox_id] = record
            raise CaretakerError(
                ErrorCode.SANDBOX_PROVISION_FAILED,
                "Failed to provision isolated Docker sandbox.",
                status_code=503,
                retryable=True,
                details={"sandbox_id": sandbox_id, "reason": type(exc).__name__},
            ) from exc

        record.container_id = str(getattr(container, "id", sandbox_id))
        record.state = SandboxLifecycleState.READY
        self._records[sandbox_id] = record
        self._containers[sandbox_id] = container
        logger.info(
            "Provisioned isolated Docker sandbox",
            extra={
                "event_name": "sandbox.provisioned",
                "extra_data": {"sandbox_id": sandbox_id, "run_id": run_id},
            },
        )
        return sandbox_id

    def _validate_checkout_network_sync(self, client: Any, network_name: str) -> Any:
        """Load checkout Docker network and fail closed unless internal=True."""
        network = client.networks.get(network_name)
        attrs = getattr(network, "attrs", None)
        if isinstance(attrs, dict) and attrs.get("Internal") is not True:
            raise PolicyBlockedError(
                "Sandbox checkout Docker network must have Internal=True to block direct egress.",
                details={"network": network_name},
            )
        if not isinstance(attrs, dict):
            raise PolicyBlockedError(
                "Unable to verify Internal isolation attribute on sandbox checkout network.",
                details={"network": network_name},
            )
        return network

    async def checkout_pinned_commit(
        self,
        sandbox_id: str,
        clone_url: str,
        commit_sha: str,
        read_token: str | None = None,
    ) -> SandboxExecResult:
        """Shallow-checkout an exact 40-char commit SHA and scrub transient credentials."""
        record, container = self._require_ready_record(sandbox_id)
        safe_sha = validate_commit_sha(commit_sha)
        safe_url = validate_clone_url(
            clone_url, allow_local_fixture=self._allow_local_fixture_clone
        )

        checkout_env: dict[str, str] = {
            "CARETAKER_CLONE_URL": safe_url,
            "CARETAKER_COMMIT_SHA": safe_sha,
        }
        client = self._get_client()
        attached_network: Any | None = None

        if safe_url.startswith("https://"):
            if not self._checkout_network and not self._allow_unproxied_checkout:
                raise PolicyBlockedError(
                    "HTTPS checkout requires an internal checkout network with egress proxy."
                )
            if self._checkout_network:
                if not self._allow_unproxied_checkout:
                    safe_proxy = validate_checkout_proxy_url(self._checkout_proxy_url)
                    checkout_env["HTTPS_PROXY"] = safe_proxy
                    checkout_env["https_proxy"] = safe_proxy
                    checkout_env["NO_PROXY"] = ""
                    checkout_env["no_proxy"] = ""
                attached_network = await asyncio.to_thread(
                    self._validate_checkout_network_sync,
                    client,
                    self._checkout_network,
                )

        extra_secrets = self._extra_secrets + ((read_token,) if read_token else ())
        start_ns = time.monotonic_ns()

        try:
            if read_token:
                quoted_token = shlex.quote(read_token)
                askpass_bytes = f"#!/bin/sh\nprintf '%s\\n' {quoted_token}\n".encode()
                await asyncio.to_thread(
                    _write_file_via_stdin_sync,
                    client,
                    container.id,
                    f"{_CONTAINER_TMP_DIR}/.askpass",
                    askpass_bytes,
                    mode="700",
                )

            if attached_network is not None:
                await asyncio.to_thread(attached_network.connect, container)
                record.network_isolated = False

            exec_result = await asyncio.wait_for(
                asyncio.to_thread(
                    container.exec_run,
                    ["sh", "-c", _CHECKOUT_INIT_SCRIPT],
                    user="10001:10001",
                    workdir="/workspace",
                    environment=checkout_env,
                    demux=True,
                ),
                timeout=min(record.limits.timeout_seconds, 180),
            )
            exit_code = int(exec_result.exit_code)
            raw_out, raw_err = exec_result.output if isinstance(exec_result.output, tuple) else (
                exec_result.output,
                b"",
            )
            stdout = _sanitize_output(raw_out, extra_secrets=extra_secrets)
            stderr = _sanitize_output(raw_err, extra_secrets=extra_secrets)
        except TimeoutError:
            duration_ms = (time.monotonic_ns() - start_ns) // 1_000_000
            return SandboxExecResult(
                command_label="git-checkout-pinned",
                exit_code=124,
                duration_ms=int(duration_ms),
                stdout="",
                stderr="Repository checkout timed out.",
                timed_out=True,
            )
        finally:
            if attached_network is not None:
                try:
                    await asyncio.to_thread(attached_network.disconnect, container, force=True)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "Failed to disconnect checkout network cleanly",
                        extra={"event_name": "sandbox.network_disconnect_error"},
                    )
            record.network_isolated = True

        duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
        if exit_code == 0:
            record.checked_out_sha = safe_sha
        return SandboxExecResult(
            command_label="git-checkout-pinned",
            exit_code=exit_code,
            duration_ms=duration_ms,
            stdout=stdout,
            stderr=stderr,
            timed_out=False,
        )

    async def exec_allowlisted(
        self,
        sandbox_id: str,
        command_label: str,
        argv: list[str],
        timeout_seconds: int | None = None,
    ) -> SandboxExecResult:
        """Execute an allowlisted argv command inside the offline isolated container."""
        record, container = self._require_ready_record(sandbox_id)
        safe_argv = validate_allowlisted_command(command_label, argv)
        exec_argv = (
            prepare_offline_maven_argv(safe_argv) if safe_argv[0] == "mvn" else safe_argv
        )
        eff_timeout = min(
            timeout_seconds or record.limits.timeout_seconds,
            record.limits.timeout_seconds,
        )

        start_ns = time.monotonic_ns()
        try:
            exec_result = await asyncio.wait_for(
                asyncio.to_thread(
                    container.exec_run,
                    exec_argv,
                    user="10001:10001",
                    workdir="/workspace",
                    demux=True,
                ),
                timeout=eff_timeout,
            )
            exit_code = int(exec_result.exit_code)
            raw_out, raw_err = exec_result.output if isinstance(exec_result.output, tuple) else (
                exec_result.output,
                b"",
            )
            stdout = _sanitize_output(raw_out, extra_secrets=self._extra_secrets)
            stderr = _sanitize_output(raw_err, extra_secrets=self._extra_secrets)
            timed_out = False
        except TimeoutError:
            exit_code = 124
            stdout = ""
            stderr = f"Command '{command_label}' timed out after {eff_timeout}s."
            timed_out = True

        duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
        record.command_count += 1
        return SandboxExecResult(
            command_label=command_label,
            exit_code=exit_code,
            duration_ms=duration_ms,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
        )

    async def read_workspace_file(self, sandbox_id: str, relative_path: str) -> str:
        """Safely read one non-secret file from /workspace tmpfs with symlink & size guards."""
        _, container = self._require_ready_record(sandbox_id)
        safe_path = ensure_safe_readable_path(relative_path)
        exec_result = await asyncio.wait_for(
            asyncio.to_thread(
                container.exec_run,
                [
                    "sh",
                    "-c",
                    _READ_WORKSPACE_FILE_SCRIPT,
                    "caretaker-read",
                    f"/workspace/{safe_path}",
                    str(MAX_FILE_READ_BYTES),
                ],
                user="10001:10001",
                workdir="/workspace",
                demux=True,
            ),
            timeout=15,
        )
        exit_code = int(exec_result.exit_code)
        raw_out, raw_err = exec_result.output if isinstance(exec_result.output, tuple) else (
            exec_result.output,
            b"",
        )
        if exit_code == 41 or exit_code == 42:
            raise PolicyBlockedError(
                "Symlink or path escape blocked while reading workspace file.",
                details={"path": safe_path},
            )
        if exit_code == 44:
            raise PolicyBlockedError(
                "Workspace file exceeds maximum safe inspection size.",
                details={"path": safe_path, "max_bytes": MAX_FILE_READ_BYTES},
            )
        if exit_code != 0:
            err_msg = _sanitize_output(raw_err)
            raise ValidationDomainError(
                f"Unable to read workspace file '{safe_path}'.",
                details={"path": safe_path, "reason": err_msg},
            )
        return (raw_out or b"").decode("utf-8", errors="replace")

    async def apply_unified_diff(
        self, sandbox_id: str, diff_text: str, allowed_paths: list[str]
    ) -> SandboxExecResult:
        """Validate diff paths against allowed_paths and apply via git apply inside sandbox."""
        record, container = self._require_ready_record(sandbox_id)
        validate_diff_against_allowed_paths(diff_text, allowed_paths)
        client = self._get_client()

        start_ns = time.monotonic_ns()
        await asyncio.to_thread(
            _write_file_via_stdin_sync,
            client,
            container.id,
            f"{_CONTAINER_TMP_DIR}/.patch.diff",
            diff_text.encode("utf-8"),
            mode="600",
        )
        exec_result = await asyncio.wait_for(
            asyncio.to_thread(
                container.exec_run,
                ["sh", "-c", _APPLY_DIFF_SCRIPT],
                user="10001:10001",
                workdir="/workspace",
                demux=True,
            ),
            timeout=min(record.limits.timeout_seconds, 60),
        )
        duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
        raw_out, raw_err = exec_result.output if isinstance(exec_result.output, tuple) else (
            exec_result.output,
            b"",
        )
        return SandboxExecResult(
            command_label="git-apply-patch",
            exit_code=int(exec_result.exit_code),
            duration_ms=duration_ms,
            stdout=_sanitize_output(raw_out, extra_secrets=self._extra_secrets),
            stderr=_sanitize_output(raw_err, extra_secrets=self._extra_secrets),
            timed_out=False,
        )

    async def get_git_diff(self, sandbox_id: str) -> str:
        """Return redacted unified diff from the sandbox workspace."""
        result = await self.exec_allowlisted(sandbox_id, "git-diff", ["git", "diff"])
        if result.exit_code != 0:
            raise CaretakerError(
                ErrorCode.INTERNAL_ERROR,
                "Failed to collect git diff from sandbox.",
                status_code=500,
                details={"stderr": result.stderr},
            )
        return result.stdout

    async def destroy(self, sandbox_id: str) -> None:
        """Idempotently destroy sandbox container and anonymous volumes (AT-13)."""
        record = self._records.get(sandbox_id)
        container = self._containers.pop(sandbox_id, None)
        if container is not None:
            try:
                await asyncio.to_thread(container.remove, force=True, v=True)
            except Exception as exc:  # noqa: BLE001
                if exc.__class__.__name__ != "NotFound":
                    logger.warning(
                        "Error removing sandbox container during cleanup",
                        extra={
                            "event_name": "sandbox.cleanup_warning",
                            "extra_data": {
                                "sandbox_id": sandbox_id,
                                "error": type(exc).__name__,
                            },
                        },
                    )
        if record is not None and record.destroyed_at is None:
            record.state = SandboxLifecycleState.DESTROYED
            record.destroyed_at = datetime.now(UTC)
            logger.info(
                "Destroyed isolated Docker sandbox",
                extra={
                    "event_name": "sandbox.destroyed",
                    "extra_data": {"sandbox_id": sandbox_id, "run_id": record.run_id},
                },
            )

    async def reap_expired_sandboxes(self) -> int:
        """Remove any managed Caretaker sandbox containers past their hard TTL."""
        client = self._get_client()
        now = datetime.now(UTC)
        containers = await asyncio.to_thread(
            client.containers.list,
            all=True,
            filters={"label": "caretaker.managed=true"},
        )
        reaped = 0
        for container in containers:
            labels = getattr(container, "labels", {}) or {}
            raw_exp = labels.get("caretaker.expires_at")
            if not raw_exp:
                continue
            try:
                expires_at = datetime.fromisoformat(str(raw_exp).replace("Z", "+00:00"))
            except ValueError:
                continue
            if expires_at <= now:
                try:
                    await asyncio.to_thread(container.remove, force=True, v=True)
                    reaped += 1
                    sbx_id = labels.get("caretaker.sandbox_id")
                    if sbx_id and sbx_id in self._records:
                        self._records[sbx_id].state = SandboxLifecycleState.DESTROYED
                        self._records[sbx_id].destroyed_at = now
                except Exception:  # noqa: BLE001, S110
                    pass
        return reaped

    async def reap_sandboxes_for_run(self, run_id: str) -> int:
        """Remove any managed Caretaker sandbox containers belonging to a specific run_id."""
        client = self._get_client()
        now = datetime.now(UTC)
        containers = await asyncio.to_thread(
            client.containers.list,
            all=True,
            filters={"label": [f"caretaker.run_id={run_id}", "caretaker.managed=true"]},
        )
        reaped = 0
        for container in containers:
            labels = getattr(container, "labels", {}) or {}
            try:
                await asyncio.to_thread(container.remove, force=True, v=True)
                reaped += 1
                sbx_id = labels.get("caretaker.sandbox_id")
                if sbx_id and sbx_id in self._records:
                    self._records[sbx_id].state = SandboxLifecycleState.DESTROYED
                    self._records[sbx_id].destroyed_at = now
            except Exception:  # noqa: BLE001, S110
                pass
        return reaped

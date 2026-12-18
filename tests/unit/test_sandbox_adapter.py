"""Unit tests for sandbox command allowlist, Docker adapter hardening, and manager."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from packages.domain.errors import PolicyBlockedError, ValidationDomainError
from packages.domain.interfaces import SandboxLimits
from packages.sandbox_adapter import (
    FORBIDDEN_SANDBOX_ENV_KEYS,
    DockerSandboxAdapter,
    MockSandboxAdapter,
    SandboxLifecycleState,
    SandboxManager,
    create_sandbox_adapter,
    prepare_offline_maven_argv,
    validate_allowlisted_command,
    validate_clone_url,
    validate_commit_sha,
    validate_diff_against_allowed_paths,
)
from tests.conftest import make_test_settings


class _FakeSocket:
    def __init__(self, sink: list[bytes]) -> None:
        self._sink = sink
        self._sock = self

    def sendall(self, data: bytes) -> None:
        self._sink.append(data)

    def shutdown(self, _how: int) -> None:
        return None

    def recv(self, _bufsize: int) -> bytes:
        return b""

    def close(self) -> None:
        return None


class _FakeContainer:
    def __init__(self, cid: str, kwargs: dict[str, Any]) -> None:
        self.id = cid
        self.create_kwargs = kwargs
        self.labels = dict(kwargs.get("labels", {}))
        self.started = False
        self.removed = False
        self.exec_calls: list[dict[str, Any]] = []
        self.next_exec_result: tuple[int, tuple[bytes, bytes]] = (0, (b"ok", b""))
        self.sleep_on_exec: float = 0.0

    def start(self) -> None:
        self.started = True

    def exec_run(self, cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        if self.sleep_on_exec > 0:
            import time

            time.sleep(self.sleep_on_exec)
        self.exec_calls.append({"cmd": cmd, **kwargs})
        exit_code, output = self.next_exec_result
        return SimpleNamespace(exit_code=exit_code, output=output)

    def remove(self, force: bool = False, v: bool = False) -> None:
        self.removed = True


class _FakeNetwork:
    def __init__(self, name: str, *, internal: bool = True) -> None:
        self.name = name
        self.attrs = {"Internal": internal}
        self.connected_ids: list[str] = []
        self.disconnected_ids: list[str] = []

    def connect(self, container: _FakeContainer) -> None:
        self.connected_ids.append(container.id)

    def disconnect(self, container: _FakeContainer, force: bool = False) -> None:
        self.disconnected_ids.append(container.id)


class _FakeDockerClient:
    def __init__(self) -> None:
        self.created: list[_FakeContainer] = []
        self.listed: list[_FakeContainer] = []
        self.stdin_writes: list[tuple[str, list[str], bytes]] = []
        self.network = _FakeNetwork("caretaker-checkout")
        self.containers = SimpleNamespace(
            create=self._create,
            list=self._list,
        )
        self.networks = SimpleNamespace(get=lambda _name: self.network)
        self.api = SimpleNamespace(
            exec_create=self._exec_create,
            exec_start=self._exec_start,
            exec_inspect=self._exec_inspect,
        )
        self._pending_execs: dict[str, tuple[str, list[str], list[bytes]]] = {}

    def _create(self, **kwargs: Any) -> _FakeContainer:
        c = _FakeContainer(f"cid_{len(self.created) + 1}", kwargs)
        self.created.append(c)
        return c

    def _list(
        self, all: bool = False, filters: dict[str, str] | None = None
    ) -> list[_FakeContainer]:
        return list(self.listed)

    def _exec_create(
        self, cid: str, cmd: list[str], **_kwargs: Any
    ) -> dict[str, str]:
        exec_id = f"exec_{len(self._pending_execs) + 1}"
        self._pending_execs[exec_id] = (cid, cmd, [])
        return {"Id": exec_id}

    def _exec_start(self, exec_id: str, **_kwargs: Any) -> _FakeSocket:
        _cid, _cmd, sink = self._pending_execs[exec_id]
        return _FakeSocket(sink)

    def _exec_inspect(self, exec_id: str) -> dict[str, int]:
        cid, cmd, sink = self._pending_execs[exec_id]
        self.stdin_writes.append((cid, cmd, b"".join(sink)))
        return {"ExitCode": 0}


def test_allowlist_commit_sha_url_and_commands() -> None:
    sha = "a" * 40
    assert validate_commit_sha(sha) == sha
    with pytest.raises(ValidationDomainError):
        validate_commit_sha("main")

    assert validate_clone_url("https://github.com/acme/demo.git") == "https://github.com/acme/demo.git"
    with pytest.raises(PolicyBlockedError):
        validate_clone_url("http://169.254.169.254/latest/meta-data")
    with pytest.raises(PolicyBlockedError):
        validate_clone_url("https://token@github.com/acme/demo.git")

    assert validate_allowlisted_command(
        "run-tests", ["mvn", "test", "-Dtest=SubscriptionServiceTest"]
    )
    assert prepare_offline_maven_argv(["mvn", "test"]) == [
        "mvn",
        "-B",
        "-nsu",
        "-s",
        "/opt/m2-cache/settings.xml",
        "test",
    ]

    for bad_cmd in (
        ["sh", "-c", "id"],
        ["curl", "https://evil.example"],
        ["mvn", "test;rm -rf /"],
        ["mvn", "-Dtest=$(whoami)"],
        ["mvn", "-s", "/var/tmp/evil.xml", "test"],  # noqa: S108
        ["git", "push", "origin", "main"],
        ["find", ".", "-exec", "sh", ";"],
    ):
        with pytest.raises(PolicyBlockedError):
            validate_allowlisted_command("bad", bad_cmd)


def test_validate_diff_against_allowed_paths() -> None:
    valid_diff = (
        "diff --git a/src/main/java/App.java b/src/main/java/App.java\n"
        "--- a/src/main/java/App.java\n"
        "+++ b/src/main/java/App.java\n"
        "@@ -1,1 +1,1 @@\n"
        "-old\n"
        "+new\n"
    )
    assert validate_diff_against_allowed_paths(valid_diff, ["src/main/java/App.java"]) == [
        "src/main/java/App.java"
    ]

    with pytest.raises(PolicyBlockedError):
        validate_diff_against_allowed_paths(valid_diff, ["src/test/java/AppTest.java"])

    secret_diff = (
        "diff --git a/.env b/.env\n--- a/.env\n+++ b/.env\n@@ -1,1 +1,1 @@\n-a=1\n+a=2\n"
    )
    with pytest.raises(PolicyBlockedError):
        validate_diff_against_allowed_paths(secret_diff, [".env"])


@pytest.mark.asyncio
async def test_docker_sandbox_adapter_enforces_hardening_offline_maven_and_cleanup() -> None:
    settings = make_test_settings(
        sandbox_provider="docker",
        sandbox_checkout_network="caretaker-checkout",
        sandbox_checkout_proxy_url="http://egress-proxy:3128",
        gemini_api_key="AIzaFakeGeminiSecretKey1234567890",
    )
    fake_client = _FakeDockerClient()
    adapter = DockerSandboxAdapter(settings, docker_client=fake_client)

    sbx_id = await adapter.provision("run_123", SandboxLimits())
    container = fake_client.created[0]
    kwargs = container.create_kwargs

    # Verify hardened container flags & zero host secret env vars
    assert container.started is True
    assert kwargs["user"] == "10001:10001"
    assert kwargs["read_only"] is True
    assert "uid=10001,gid=10001" in kwargs["tmpfs"]["/workspace"]
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges:true"]
    assert kwargs["privileged"] is False
    assert kwargs["network_disabled"] is True
    assert kwargs["pids_limit"] == 256
    assert kwargs["nano_cpus"] == 2_000_000_000
    assert kwargs["mem_limit"] == "4096m"
    assert not (set(kwargs["environment"].keys()) & FORBIDDEN_SANDBOX_ENV_KEYS)

    # Checkout connects checkout network, streams .askpass via stdin, scrubs token, disconnects net
    sha = "1" * 40
    container.next_exec_result = (0, (f"{sha} token=ghs_secret_123456789012".encode(), b""))
    checkout_res = await adapter.checkout_pinned_commit(
        sbx_id,
        "https://github.com/acme/demo.git",
        sha,
        read_token="ghs_secret_123456789012",
    )
    assert checkout_res.exit_code == 0
    assert "ghs_secret" not in checkout_res.stdout
    assert any(b"ghs_secret_123456789012" in data for _, _, data in fake_client.stdin_writes)
    assert fake_client.network.connected_ids == [container.id]
    assert fake_client.network.disconnected_ids == [container.id]
    record = adapter.get_record(sbx_id)
    assert record is not None
    assert record.network_isolated is True
    assert record.checked_out_sha == sha

    # Offline Maven execution uses preloaded settings.xml and redacts leaked secrets
    container.next_exec_result = (
        0,
        (b"Tests run: 5, Failures: 0 AIzaFakeGeminiSecretKey1234567890", b""),
    )
    mvn_res = await adapter.exec_allowlisted(sbx_id, "mvn-test", ["mvn", "test"])
    assert mvn_res.exit_code == 0
    assert "AIzaFakeGeminiSecretKey" not in mvn_res.stdout
    last_cmd = container.exec_calls[-1]["cmd"]
    assert last_cmd == ["mvn", "-B", "-nsu", "-s", "/opt/m2-cache/settings.xml", "test"]

    # Reading workspace file works & blocks symlinks (exit code 41)
    container.next_exec_result = (0, (b"<project/>", b""))
    assert await adapter.read_workspace_file(sbx_id, "pom.xml") == "<project/>"
    container.next_exec_result = (41, (b"", b"SYMLINK_BLOCKED"))
    with pytest.raises(PolicyBlockedError):
        await adapter.read_workspace_file(sbx_id, "link")

    # Apply valid diff via stdin stream
    valid_diff = (
        "diff --git a/src/App.java b/src/App.java\n"
        "--- a/src/App.java\n"
        "+++ b/src/App.java\n"
        "@@ -1,1 +1,1 @@\n"
        "-a\n"
        "+b\n"
    )
    container.next_exec_result = (0, (b"", b""))
    patch_res = await adapter.apply_unified_diff(sbx_id, valid_diff, ["src/App.java"])
    assert patch_res.exit_code == 0
    assert any(b"src/App.java" in data for _, _, data in fake_client.stdin_writes)

    # Timeout returns exit_code=124 and timed_out=True
    container.sleep_on_exec = 0.2
    timeout_res = await adapter.exec_allowlisted(
        sbx_id, "slow-mvn", ["mvn", "test"], timeout_seconds=0.01  # type: ignore[arg-type]
    )
    assert timeout_res.timed_out is True
    assert timeout_res.exit_code == 124
    container.sleep_on_exec = 0.0

    # Idempotent destroy
    await adapter.destroy(sbx_id)
    await adapter.destroy(sbx_id)
    assert container.removed is True
    assert record.state == SandboxLifecycleState.DESTROYED
    assert record.destroyed_at is not None


@pytest.mark.asyncio
async def test_docker_reaper_removes_only_expired_sandboxes() -> None:
    settings = make_test_settings(sandbox_provider="docker")
    fake_client = _FakeDockerClient()
    expired = _FakeContainer(
        "expired_1",
        {
            "labels": {
                "caretaker.managed": "true",
                "caretaker.expires_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            }
        },
    )
    active = _FakeContainer(
        "active_1",
        {
            "labels": {
                "caretaker.managed": "true",
                "caretaker.expires_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
            }
        },
    )
    fake_client.listed = [expired, active]

    adapter = DockerSandboxAdapter(settings, docker_client=fake_client)
    reaped = await adapter.reap_expired_sandboxes()
    assert reaped == 1
    assert expired.removed is True
    assert active.removed is False


@pytest.mark.asyncio
async def test_factory_and_manager_record_usage(sqlite_async_session) -> None:
    from uuid import uuid4

    mock_adapter = create_sandbox_adapter(make_test_settings(sandbox_provider="mock"))
    assert isinstance(mock_adapter, MockSandboxAdapter)
    docker_adapter = create_sandbox_adapter(make_test_settings(sandbox_provider="docker"))
    assert isinstance(docker_adapter, DockerSandboxAdapter)

    ws_id = uuid4()
    manager = SandboxManager(mock_adapter)
    async with manager.managed_sandbox(
        run_id="run_usage",
        session=sqlite_async_session,
        workspace_id=ws_id,
    ) as sbx_id:
        rec = mock_adapter.get_record(sbx_id)
        assert rec is not None
        assert rec.state == SandboxLifecycleState.READY

    assert rec.destroyed_at is not None
    assert mock_adapter.active_sandbox_ids == []


@pytest.mark.asyncio
async def test_live_docker_sandbox_when_running() -> None:
    try:
        import docker
        from docker.errors import DockerException

        client = docker.from_env()
        client.ping()
        client.images.get("caretaker-sandbox-java:latest")
    except (ImportError, DockerException, OSError):
        pytest.skip(
            "Docker daemon or caretaker-sandbox-java:latest image is not available locally."
        )

    settings = make_test_settings(sandbox_provider="docker")
    adapter = DockerSandboxAdapter(settings)
    async with SandboxManager(adapter).managed_sandbox(
        run_id="live_smoke", limits=SandboxLimits(timeout_seconds=120)
    ) as sbx_id:
        res = await adapter.exec_allowlisted(sbx_id, "mvn-version", ["mvn", "--version"])
        assert res.exit_code == 0
        assert "Apache Maven" in res.stdout

        # Verify tmpfs write + safe read_workspace_file inside read-only rootfs container
        client = adapter._get_client()
        container = adapter._containers[sbx_id]
        from packages.sandbox_adapter.docker_adapter import _write_file_via_stdin_sync

        await asyncio.to_thread(
            _write_file_via_stdin_sync,
            client,
            container.id,
            "/workspace/hello.txt",
            b"sandbox-readonly-ok",
            mode="644",
        )
        assert await adapter.read_workspace_file(sbx_id, "hello.txt") == "sandbox-readonly-ok"

    rec = adapter.get_record(sbx_id)
    assert rec is not None and rec.destroyed_at is not None


def test_asyncio_cancelled_helper_is_importable() -> None:
    assert asyncio.CancelledError is not None

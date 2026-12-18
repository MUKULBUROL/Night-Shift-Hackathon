"""Security Acceptance Tests AT-04, AT-05, AT-06, and AT-13 for Sandbox Execution."""

from __future__ import annotations

import asyncio

import pytest

from packages.domain.errors import PolicyBlockedError
from packages.domain.interfaces import SandboxExecResult, SandboxLimits
from packages.sandbox_adapter import (
    FORBIDDEN_SANDBOX_ENV_KEYS,
    MockSandboxAdapter,
    SandboxLifecycleState,
    SandboxManager,
)


@pytest.mark.asyncio
async def test_at04_commit_sha_pinning_ignores_moving_branch_head() -> None:
    """AT-04: Sandbox checks out exact 40-char commit_sha even if newer commits exist."""
    sha_v1 = "a" * 40
    sha_v2 = "b" * 40
    clone_url = "https://github.com/acme-saas/saas-subscription-billing-backend.git"

    adapter = MockSandboxAdapter()
    adapter.seed_commit(
        clone_url,
        sha_v1,
        {"src/main/java/App.java": "class App { int version = 1; }"},
    )
    adapter.seed_commit(
        clone_url,
        sha_v2,
        {"src/main/java/App.java": "class App { int version = 2; }"},
    )

    manager = SandboxManager(adapter)
    async with manager.managed_sandbox(run_id="at04") as sbx_id:
        res = await adapter.checkout_pinned_commit(
            sbx_id, clone_url, sha_v1, read_token="ghs_ephemeral_token_0000001"
        )
        assert res.exit_code == 0
        rev = await adapter.exec_allowlisted(sbx_id, "head-check", ["git", "rev-parse", "HEAD"])
        assert rev.stdout.strip() == sha_v1
        content = await adapter.read_workspace_file(sbx_id, "src/main/java/App.java")
        assert "version = 1" in content


@pytest.mark.asyncio
async def test_at05_sandbox_only_allowlisted_execution() -> None:
    """AT-05: Arbitrary shell/network tools are blocked; only allowlisted commands run."""
    adapter = MockSandboxAdapter()
    sbx_id = await adapter.provision("at05", SandboxLimits())
    try:
        for disallowed in (
            ["sh", "-c", "cat /etc/passwd"],
            ["bash", "-c", "env"],
            ["curl", "https://169.254.169.254/latest/meta-data"],
            ["python", "-c", "import os; print(os.environ)"],
        ):
            with pytest.raises(PolicyBlockedError):
                await adapter.exec_allowlisted(sbx_id, "blocked-tool", disallowed)

        ok = await adapter.exec_allowlisted(sbx_id, "mvn-compile", ["mvn", "test-compile"])
        assert ok.exit_code == 0
    finally:
        await adapter.destroy(sbx_id)


@pytest.mark.asyncio
async def test_at06_sandbox_secret_isolation_and_token_scrubbing() -> None:
    """AT-06: Platform secrets and checkout tokens are never exposed inside sandbox or logs."""
    sha = "c" * 40
    clone_url = "https://github.com/acme-saas/saas-subscription-billing-backend.git"
    ephemeral_token = "ghs_checkout_secret_token_987654321"

    adapter = MockSandboxAdapter()
    adapter.seed_commit(clone_url, sha, {"pom.xml": "<project/>"})
    adapter.set_command_handler(
        lambda label, argv, _files: SandboxExecResult(
            command_label=label,
            exit_code=0,
            duration_ms=5,
            stdout=(
                "leaked=ghs_checkout_secret_token_987654321 "
                "gemini=AIzaSecretValue12345678901234"
            ),
            stderr="Authorization: Bearer sk-supersecretkeyvalue12345678",
        )
    )

    async with SandboxManager(adapter).managed_sandbox(run_id="at06") as sbx_id:
        env = adapter.get_sandbox_env(sbx_id)
        assert not (set(env.keys()) & FORBIDDEN_SANDBOX_ENV_KEYS)

        await adapter.checkout_pinned_commit(sbx_id, clone_url, sha, read_token=ephemeral_token)
        assert ephemeral_token not in adapter.get_git_config(sbx_id)
        assert adapter.has_ephemeral_token(sbx_id) is False

        res = await adapter.exec_allowlisted(sbx_id, "mvn-test", ["mvn", "test"])
        assert ephemeral_token not in res.stdout
        assert "AIza" not in res.stdout
        assert "sk-supersecret" not in res.stderr


@pytest.mark.asyncio
async def test_at13_guaranteed_sandbox_cleanup_across_all_terminal_outcomes() -> None:
    """AT-13: Sandbox and tokens are destroyed after COMPLETED, FAILED, CANCELLED, and TIMEOUT."""
    adapter = MockSandboxAdapter()
    manager = SandboxManager(adapter)

    # 1. COMPLETED
    async with manager.managed_sandbox(run_id="at13-ok") as sbx_ok:
        assert sbx_ok in adapter.active_sandbox_ids
    assert adapter.get_record(sbx_ok).destroyed_at is not None  # type: ignore[union-attr]

    # 2. FAILED (unhandled exception)
    sbx_fail_id: str | None = None
    with pytest.raises(RuntimeError, match="boom"):
        async with manager.managed_sandbox(run_id="at13-fail") as sbx_id:
            sbx_fail_id = sbx_id
            raise RuntimeError("boom")
    assert sbx_fail_id is not None
    fail_rec = adapter.get_record(sbx_fail_id)
    assert fail_rec is not None
    assert fail_rec.state == SandboxLifecycleState.DESTROYED
    assert fail_rec.destroyed_at is not None

    # 3. CANCELLED (asyncio.CancelledError)
    sbx_cancel_id: str | None = None

    async def _cancellable_run() -> None:
        nonlocal sbx_cancel_id
        async with manager.managed_sandbox(run_id="at13-cancel") as sbx_id:
            sbx_cancel_id = sbx_id
            await asyncio.sleep(10)

    task = asyncio.create_task(_cancellable_run())
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sbx_cancel_id is not None
    cancel_rec = adapter.get_record(sbx_cancel_id)
    assert cancel_rec is not None and cancel_rec.destroyed_at is not None

    # 4. TIMEOUT (simulated timed_out result)
    adapter.set_command_handler(
        lambda label, _argv, _files: SandboxExecResult(
            command_label=label,
            exit_code=124,
            duration_ms=15000,
            stdout="",
            stderr="Timed out",
            timed_out=True,
        )
    )
    async with manager.managed_sandbox(run_id="at13-timeout") as sbx_to:
        res = await adapter.exec_allowlisted(sbx_to, "mvn-test", ["mvn", "test"])
        assert res.timed_out is True
    assert adapter.get_record(sbx_to).destroyed_at is not None  # type: ignore[union-attr]
    assert adapter.active_sandbox_ids == []

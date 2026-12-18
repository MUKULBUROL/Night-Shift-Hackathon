"""In-memory mock SandboxAdapter enforcing real policy, SHA pinning, and cleanup contracts."""

from __future__ import annotations

import difflib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    PolicyBlockedError,
    ValidationDomainError,
)
from packages.domain.interfaces import SandboxExecResult, SandboxLimits
from packages.domain.logging import redact_secrets
from packages.github_integration.safety import ensure_safe_readable_path
from packages.sandbox_adapter.allowlist import (
    FORBIDDEN_SANDBOX_ENV_KEYS,
    validate_allowlisted_command,
    validate_clone_url,
    validate_commit_sha,
    validate_diff_against_allowed_paths,
)
from packages.sandbox_adapter.models import SandboxLifecycleState, SandboxRecord

CommandHandler = Callable[[str, list[str], dict[str, str]], SandboxExecResult]


@dataclass
class _MockWorkspaceState:
    record: SandboxRecord
    files: dict[str, str] = field(default_factory=dict)
    baseline_files: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    git_config: str = ""
    ephemeral_tokens_present: bool = False


class MockSandboxAdapter:
    """Safe test double enforcing AT-04, AT-05, AT-06, and AT-13 contracts offline."""

    def __init__(self, *, allow_local_fixture_clone: bool = False) -> None:
        self._allow_local_fixture_clone = allow_local_fixture_clone
        self._seeded_commits: dict[tuple[str, str], dict[str, str]] = {}
        self._workspaces: dict[str, _MockWorkspaceState] = {}
        self._records: dict[str, SandboxRecord] = {}
        self._command_handler: CommandHandler | None = None
        self.fail_on_provision: bool = False

    def seed_commit(self, clone_url: str, commit_sha: str, files: dict[str, str]) -> None:
        """Seed repository snapshot files for an exact clone_url and pinned commit_sha."""
        safe_sha = validate_commit_sha(commit_sha)
        self._seeded_commits[(clone_url.strip(), safe_sha)] = dict(files)

    def set_command_handler(self, handler: CommandHandler) -> None:
        """Register a test callback simulating allowlisted command results."""
        self._command_handler = handler

    def get_record(self, sandbox_id: str) -> SandboxRecord | None:
        return self._records.get(sandbox_id)

    def get_sandbox_env(self, sandbox_id: str) -> dict[str, str]:
        return dict(self._workspaces[sandbox_id].env)

    def get_git_config(self, sandbox_id: str) -> str:
        return self._workspaces[sandbox_id].git_config

    def has_ephemeral_token(self, sandbox_id: str) -> bool:
        return self._workspaces[sandbox_id].ephemeral_tokens_present

    @property
    def active_sandbox_ids(self) -> list[str]:
        return [
            sid
            for sid, rec in self._records.items()
            if rec.state != SandboxLifecycleState.DESTROYED
        ]

    async def provision(self, run_id: str, limits: SandboxLimits) -> str:
        if self.fail_on_provision:
            raise CaretakerError(
                ErrorCode.SANDBOX_PROVISION_FAILED,
                "Simulated sandbox provision failure.",
                status_code=503,
                retryable=True,
            )
        sandbox_id = f"mock_sbx_{run_id[:20]}_{uuid4().hex[:8]}"
        now = datetime.now(UTC)
        record = SandboxRecord(
            sandbox_id=sandbox_id,
            run_id=run_id,
            container_id=f"mock-container-{uuid4().hex[:12]}",
            limits=limits,
            state=SandboxLifecycleState.READY,
            created_at=now,
            expires_at=now + timedelta(seconds=max(limits.timeout_seconds, 60)),
            network_isolated=limits.network_disabled,
        )
        container_m2 = "/tmp/m2"  # noqa: S108 - virtual container env metadata
        env = {
            "HOME": container_m2,
            "MAVEN_CONFIG": f"{container_m2}/.m2",
            "GIT_TERMINAL_PROMPT": "0",
            "CI": "true",
        }
        if set(env.keys()) & FORBIDDEN_SANDBOX_ENV_KEYS:
            raise PolicyBlockedError("Forbidden platform secret keys detected in sandbox env.")
        self._records[sandbox_id] = record
        self._workspaces[sandbox_id] = _MockWorkspaceState(record=record, env=env)
        return sandbox_id

    def _require_ready(self, sandbox_id: str) -> _MockWorkspaceState:
        ws = self._workspaces.get(sandbox_id)
        if ws is None:
            raise ValidationDomainError(
                "Sandbox instance not found.", details={"sandbox_id": sandbox_id}
            )
        if ws.record.state == SandboxLifecycleState.DESTROYED:
            raise ValidationDomainError(
                "Sandbox instance has already been destroyed.",
                details={"sandbox_id": sandbox_id},
            )
        return ws

    async def checkout_pinned_commit(
        self,
        sandbox_id: str,
        clone_url: str,
        commit_sha: str,
        read_token: str | None = None,
    ) -> SandboxExecResult:
        ws = self._require_ready(sandbox_id)
        safe_sha = validate_commit_sha(commit_sha)
        safe_url = validate_clone_url(
            clone_url, allow_local_fixture=self._allow_local_fixture_clone
        )
        snapshot = self._seeded_commits.get((safe_url, safe_sha))
        if snapshot is None:
            return SandboxExecResult(
                command_label="git-checkout-pinned",
                exit_code=128,
                duration_ms=5,
                stdout="",
                stderr=redact_secrets(
                    f"fatal: could not fetch {safe_sha}",
                    extra_secrets=(read_token,) if read_token else (),
                ),
            )

        ws.files = dict(snapshot)
        ws.baseline_files = dict(snapshot)
        ws.git_config = "[core]\n\trepositoryformatversion = 0\n"
        ws.ephemeral_tokens_present = False
        ws.record.checked_out_sha = safe_sha
        ws.record.network_isolated = True
        return SandboxExecResult(
            command_label="git-checkout-pinned",
            exit_code=0,
            duration_ms=8,
            stdout=safe_sha,
            stderr="",
        )

    async def exec_allowlisted(
        self,
        sandbox_id: str,
        command_label: str,
        argv: list[str],
        timeout_seconds: int | None = None,
    ) -> SandboxExecResult:
        ws = self._require_ready(sandbox_id)
        safe_argv = validate_allowlisted_command(command_label, argv)
        ws.record.command_count += 1

        if safe_argv[0] == "git" and safe_argv[1] == "ls-files":
            return SandboxExecResult(
                command_label=command_label,
                exit_code=0,
                duration_ms=2,
                stdout="\n".join(sorted(ws.files.keys())),
                stderr="",
            )
        if safe_argv[0] == "git" and safe_argv[1] == "rev-parse" and "HEAD" in safe_argv:
            return SandboxExecResult(
                command_label=command_label,
                exit_code=0,
                duration_ms=1,
                stdout=ws.record.checked_out_sha or "",
                stderr="",
            )
        if safe_argv[0] == "git" and safe_argv[1] == "diff":
            diff_text = await self.get_git_diff(sandbox_id)
            return SandboxExecResult(
                command_label=command_label,
                exit_code=0,
                duration_ms=2,
                stdout=diff_text,
                stderr="",
            )
        if self._command_handler is not None:
            res = self._command_handler(command_label, safe_argv, ws.files)
            return SandboxExecResult(
                command_label=res.command_label,
                exit_code=res.exit_code,
                duration_ms=res.duration_ms,
                stdout=redact_secrets(res.stdout),
                stderr=redact_secrets(res.stderr),
                timed_out=res.timed_out,
            )
        return SandboxExecResult(
            command_label=command_label,
            exit_code=0,
            duration_ms=10,
            stdout=f"mock ok: {' '.join(safe_argv)}",
            stderr="",
        )

    async def read_workspace_file(self, sandbox_id: str, relative_path: str) -> str:
        ws = self._require_ready(sandbox_id)
        safe_path = ensure_safe_readable_path(relative_path)
        if safe_path not in ws.files:
            raise ValidationDomainError(
                f"Workspace file '{safe_path}' not found.", details={"path": safe_path}
            )
        return ws.files[safe_path]

    async def apply_unified_diff(
        self, sandbox_id: str, diff_text: str, allowed_paths: list[str]
    ) -> SandboxExecResult:
        ws = self._require_ready(sandbox_id)
        touched = validate_diff_against_allowed_paths(diff_text, allowed_paths)
        for path in touched:
            current = ws.files.get(path, "")
            patched = _apply_simple_unified_diff(current, diff_text, target_path=path)
            if patched is None:
                return SandboxExecResult(
                    command_label="git-apply-patch",
                    exit_code=1,
                    duration_ms=3,
                    stdout="",
                    stderr=f"error: patch failed for {path}",
                )
            ws.files[path] = patched
        return SandboxExecResult(
            command_label="git-apply-patch",
            exit_code=0,
            duration_ms=4,
            stdout=f"Applied patch to {', '.join(touched)}",
            stderr="",
        )

    async def get_git_diff(self, sandbox_id: str) -> str:
        ws = self._require_ready(sandbox_id)
        chunks: list[str] = []
        for path in sorted(set(ws.baseline_files) | set(ws.files)):
            before = ws.baseline_files.get(path, "")
            after = ws.files.get(path, "")
            if before == after:
                continue
            diff_lines = list(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    after.splitlines(keepends=True),
                    fromfile=f"a/{path}",
                    tofile=f"b/{path}",
                )
            )
            chunks.append(f"diff --git a/{path} b/{path}\n" + "".join(diff_lines))
        return redact_secrets("".join(chunks))

    async def destroy(self, sandbox_id: str) -> None:
        ws = self._workspaces.get(sandbox_id)
        if ws is not None:
            ws.files.clear()
            ws.ephemeral_tokens_present = False
        record = self._records.get(sandbox_id)
        if record is not None and record.destroyed_at is None:
            record.state = SandboxLifecycleState.DESTROYED
            record.destroyed_at = datetime.now(UTC)

    async def reap_expired_sandboxes(self) -> int:
        now = datetime.now(UTC)
        reaped = 0
        for sandbox_id, record in list(self._records.items()):
            if record.state != SandboxLifecycleState.DESTROYED and record.expires_at <= now:
                await self.destroy(sandbox_id)
                reaped += 1
        return reaped

    async def reap_sandboxes_for_run(self, run_id: str) -> int:
        reaped = 0
        for sandbox_id, record in list(self._records.items()):
            if record.state != SandboxLifecycleState.DESTROYED and record.run_id == run_id:
                await self.destroy(sandbox_id)
                reaped += 1
        return reaped


def _apply_simple_unified_diff(original: str, diff_text: str, *, target_path: str) -> str | None:
    """Apply unified diff hunks for target_path in memory for mock verification."""
    lines = diff_text.splitlines(keepends=True)
    orig_lines = original.splitlines(keepends=True)
    collecting = False
    hunk_lines: list[str] = []

    for line in lines:
        if line.startswith("+++ "):
            target = line[4:].split("\t", 1)[0].strip().removeprefix("b/")
            collecting = target == target_path
            continue
        if line.startswith("diff --git ") and collecting:
            break
        if collecting and (
            line.startswith("@@ ")
            or line.startswith(" ")
            or line.startswith("+")
            or line.startswith("-")
        ):
            hunk_lines.append(line)

    if not hunk_lines:
        raise PolicyBlockedError(
            f"No unified diff hunks found for '{target_path}'.",
            details={"path": target_path},
        )

    result: list[str] = []
    idx = 0
    pos = 0
    while pos < len(hunk_lines):
        header = hunk_lines[pos]
        if not header.startswith("@@ "):
            return None
        pos += 1
        old_part = header.split(" ")[1]
        old_start = max(int(old_part[1:].split(",")[0]) - 1, 0)
        if old_start < idx or old_start > len(orig_lines):
            return None
        result.extend(orig_lines[idx:old_start])
        idx = old_start

        while pos < len(hunk_lines) and not hunk_lines[pos].startswith("@@ "):
            hline = hunk_lines[pos]
            pos += 1
            if hline.startswith(" "):
                if idx >= len(orig_lines) or orig_lines[idx].rstrip("\r\n") != hline[1:].rstrip(
                    "\r\n"
                ):
                    return None
                result.append(orig_lines[idx])
                idx += 1
            elif hline.startswith("-"):
                if idx >= len(orig_lines) or orig_lines[idx].rstrip("\r\n") != hline[1:].rstrip(
                    "\r\n"
                ):
                    return None
                idx += 1
            elif hline.startswith("+"):
                result.append(hline[1:])

    result.extend(orig_lines[idx:])
    return "".join(result)

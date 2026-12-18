"""Abstract module boundaries and provider interfaces (HLD §4 & LLD §1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from packages.domain.schemas import NormalizedFinding, RepoProfile


@dataclass(frozen=True)
class InstallationMetadata:
    installation_id: int
    account_login: str
    account_type: str
    granted_permissions: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CommitMetadata:
    sha: str
    message: str
    author_name: str
    committed_at: str


@dataclass(frozen=True)
class RepositoryMetadata:
    github_repo_id: int
    owner: str
    name: str
    default_branch: str
    private: bool
    primary_language: str | None = None
    head_commit_sha: str | None = None
    html_url: str | None = None


@dataclass(frozen=True)
class PullRequestCreateRequest:
    owner: str
    repo: str
    title: str
    body: str
    head_branch: str
    base_branch: str


@dataclass(frozen=True)
class PullRequestInfo:
    number: int
    url: str
    state: str
    base_sha: str
    head_sha: str


class RepositoryProvider(Protocol):
    """Provider-neutral source host interface (GitHub App first)."""

    async def get_installation(self, installation_id: int) -> InstallationMetadata: ...

    async def list_installation_repositories(
        self, installation_id: int
    ) -> list[RepositoryMetadata]: ...

    async def get_repository(self, installation_id: int, repo_id: int) -> RepositoryMetadata: ...

    async def get_branch_head_sha(
        self, installation_id: int, repo_id: int, owner: str, repo: str, branch: str
    ) -> str: ...

    async def get_commit(
        self, installation_id: int, repo_id: int, owner: str, repo: str, commit_sha: str
    ) -> CommitMetadata: ...

    async def list_tree(
        self, installation_id: int, repo_id: int, owner: str, repo: str, commit_sha: str
    ) -> list[str]: ...

    async def read_file(
        self, installation_id: int, repo_id: int, owner: str, repo: str, path: str, commit_sha: str
    ) -> str: ...

    async def mint_read_token(self, installation_id: int, repo_id: int) -> str: ...

    async def create_pull_request(
        self, installation_id: int, repo_id: int, request: PullRequestCreateRequest
    ) -> PullRequestInfo: ...

    async def push_patch_branch(
        self,
        installation_id: int,
        repo_id: int,
        owner: str,
        repo: str,
        *,
        base_sha: str,
        branch_name: str,
        default_branch: str,
        file_contents: dict[str, str],
        commit_message: str,
    ) -> str: ...


@dataclass(frozen=True)
class SandboxLimits:
    cpu_count: float = 2.0
    memory_mb: int = 4096
    disk_mb: int = 10240
    pids_limit: int = 256
    timeout_seconds: int = 900
    network_disabled: bool = True


@dataclass(frozen=True)
class SandboxExecResult:
    command_label: str
    exit_code: int
    duration_ms: int
    stdout: str
    stderr: str
    timed_out: bool = False


class SandboxAdapter(Protocol):
    """Isolated execution plane boundary."""

    async def provision(self, run_id: str, limits: SandboxLimits) -> str: ...

    async def checkout_pinned_commit(
        self,
        sandbox_id: str,
        clone_url: str,
        commit_sha: str,
        read_token: str | None = None,
    ) -> SandboxExecResult: ...

    async def exec_allowlisted(
        self,
        sandbox_id: str,
        command_label: str,
        argv: list[str],
        timeout_seconds: int | None = None,
    ) -> SandboxExecResult: ...

    async def read_workspace_file(self, sandbox_id: str, relative_path: str) -> str: ...

    async def apply_unified_diff(
        self, sandbox_id: str, diff_text: str, allowed_paths: list[str]
    ) -> SandboxExecResult: ...

    async def get_git_diff(self, sandbox_id: str) -> str: ...

    async def destroy(self, sandbox_id: str) -> None: ...


class AnalyzerAdapter(Protocol):
    """Language-specific deterministic + hybrid analyzer contract."""

    language: str

    async def build_profile(
        self, sandbox_id: str, sandbox: SandboxAdapter, commit_sha: str, default_branch: str
    ) -> RepoProfile: ...

    async def analyze(
        self,
        sandbox_id: str,
        sandbox: SandboxAdapter,
        profile: RepoProfile,
        exclusion_patterns: list[str],
    ) -> list[NormalizedFinding]: ...


@dataclass(frozen=True)
class LLMResult:
    parsed_json: dict[str, Any]
    model: str
    provider: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    estimated_cost_usd: float = 0.0
    raw_metadata: dict[str, Any] = field(default_factory=dict)


class LLMGateway(Protocol):
    """Provider-neutral LLM gateway enforcing redaction, budgets, and JSON schemas."""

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
    ) -> LLMResult: ...


class ArtifactStore(Protocol):
    """Redacted log and patch artifact persistence interface."""

    async def put_text(self, key: str, content: str) -> str: ...

    async def get_text(self, ref: str) -> str: ...

    async def delete_prefix(self, prefix: str) -> int: ...

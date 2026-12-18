"""GitHub App REST API client implementing RepositoryProvider and a safe mock test double."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from packages.domain.config import Settings
from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    NotFoundError,
    PolicyBlockedError,
    RateLimitedError,
    ValidationDomainError,
)
from packages.domain.interfaces import (
    CommitMetadata,
    InstallationMetadata,
    PullRequestCreateRequest,
    PullRequestInfo,
    RepositoryMetadata,
)
from packages.github_integration.auth import (
    PR_WRITE_PERMISSIONS,
    READ_ONLY_PERMISSIONS,
    ScopedToken,
    create_app_jwt,
    load_private_key,
)
from packages.github_integration.safety import (
    MAX_FILE_READ_BYTES,
    ensure_safe_readable_path,
    is_blocked_file_path,
    validate_repo_relative_path,
)

_ALLOWED_GITHUB_HOSTS = {"api.github.com"}


def validate_github_api_base_url(base_url: str, *, allow_custom_https: bool = False) -> str:
    """Validate outbound GitHub API base URL against SSRF and insecure schemes."""
    parsed = urlparse(base_url.rstrip("/"))
    if parsed.scheme != "https" or not parsed.hostname:
        raise CaretakerError(
            ErrorCode.VALIDATION_ERROR,
            "GitHub API base URL must use HTTPS.",
            status_code=400,
        )
    if not allow_custom_https and parsed.hostname not in _ALLOWED_GITHUB_HOSTS:
        raise CaretakerError(
            ErrorCode.POLICY_BLOCKED,
            "Outbound GitHub API host is not in allowlist.",
            status_code=422,
        )
    return f"{parsed.scheme}://{parsed.netloc}"


class GitHubRepositoryProvider:
    """Least-privilege GitHub App REST client."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_custom_https: bool = False,
    ) -> None:
        self._settings = settings
        self._base_url = validate_github_api_base_url(
            settings.github_api_base_url,
            allow_custom_https=allow_custom_https,
        )
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(15.0, connect=5.0),
            transport=self._transport,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "CodebaseCaretaker-GitHubApp/0.1",
            },
        )

    def _app_jwt(self) -> str:
        pem = load_private_key(self._settings.github_app_private_key_path)
        return create_app_jwt(app_id=self._settings.github_app_id, private_key_pem=pem)

    async def _send(
        self,
        method: str,
        url: str,
        *,
        action: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            async with self._client() as client:
                resp = await client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json,
                )
        except httpx.HTTPError as exc:
            raise CaretakerError(
                ErrorCode.SERVICE_UNAVAILABLE,
                f"GitHub API transport error during {action}.",
                status_code=502,
                retryable=True,
                details={"action": action, "reason": type(exc).__name__},
            ) from exc
        self._raise_for_github_error(resp, action)
        return resp

    def _raise_for_github_error(self, response: httpx.Response, action: str) -> None:
        if response.status_code < 400:
            return
        if response.status_code in {401, 403}:
            if response.headers.get("x-ratelimit-remaining") == "0":
                raise RateLimitedError("GitHub API rate limit exceeded.")
            raise CaretakerError(
                ErrorCode.GITHUB_PERMISSION_DENIED,
                f"GitHub rejected {action} ({response.status_code}).",
                status_code=403,
                retryable=False,
                details={"status_code": response.status_code, "action": action},
            )
        if response.status_code == 404:
            raise NotFoundError(f"GitHub resource not found during {action}.")
        if response.status_code == 429:
            raise RateLimitedError("GitHub API rate limit exceeded.")
        if response.status_code >= 500:
            raise CaretakerError(
                ErrorCode.SERVICE_UNAVAILABLE,
                f"GitHub API upstream error ({response.status_code}) during {action}.",
                status_code=502,
                retryable=True,
            )
        raise CaretakerError(
            ErrorCode.VALIDATION_ERROR,
            f"GitHub API error ({response.status_code}) during {action}.",
            status_code=400,
        )

    async def _mint_scoped_token(
        self,
        installation_id: int,
        *,
        repo_id: int | None,
        permissions: dict[str, str],
    ) -> ScopedToken:
        body: dict[str, Any] = {"permissions": permissions}
        if repo_id is not None:
            body["repository_ids"] = [repo_id]

        app_jwt = self._app_jwt()
        resp = await self._send(
            "POST",
            f"/app/installations/{installation_id}/access_tokens",
            action="mint_installation_token",
            headers={"Authorization": f"Bearer {app_jwt}"},
            json=body,
        )
        data = resp.json()
        expires_raw = str(data.get("expires_at", "")).replace("Z", "+00:00")
        expires_at = datetime.fromisoformat(expires_raw) if expires_raw else datetime.now(UTC)
        return ScopedToken(
            token=str(data["token"]),
            expires_at=expires_at,
            permissions=permissions,
            repository_ids=(repo_id,) if repo_id is not None else (),
        )

    async def mint_read_token(self, installation_id: int, repo_id: int) -> str:
        """Mint a short-lived single-repository read-only token."""
        scoped = await self._mint_scoped_token(
            installation_id,
            repo_id=repo_id,
            permissions=READ_ONLY_PERMISSIONS,
        )
        return scoped.token

    async def get_installation(self, installation_id: int) -> InstallationMetadata:
        app_jwt = self._app_jwt()
        resp = await self._send(
            "GET",
            f"/app/installations/{installation_id}",
            action="get_installation",
            headers={"Authorization": f"Bearer {app_jwt}"},
        )
        data = resp.json()
        account = data.get("account") or {}
        perms = {str(k): str(v) for k, v in (data.get("permissions") or {}).items()}
        return InstallationMetadata(
            installation_id=int(data["id"]),
            account_login=str(account.get("login", "unknown")),
            account_type=str(account.get("type", "Organization")),
            granted_permissions=perms,
        )

    async def list_installation_repositories(
        self, installation_id: int
    ) -> list[RepositoryMetadata]:
        scoped = await self._mint_scoped_token(
            installation_id,
            repo_id=None,
            permissions=READ_ONLY_PERMISSIONS,
        )
        resp = await self._send(
            "GET",
            "/installation/repositories",
            action="list_installation_repositories",
            params={"per_page": 100},
            headers={"Authorization": f"token {scoped.token}"},
        )
        repos = resp.json().get("repositories", [])
        return [
            RepositoryMetadata(
                github_repo_id=int(item["id"]),
                owner=str(
                    (item.get("owner") or {}).get("login") or item["full_name"].split("/")[0]
                ),
                name=str(item["name"]),
                default_branch=str(item.get("default_branch", "main")),
                private=bool(item.get("private", True)),
                primary_language=item.get("language"),
                html_url=item.get("html_url"),
            )
            for item in repos
        ]

    async def get_repository(self, installation_id: int, repo_id: int) -> RepositoryMetadata:
        scoped = await self._mint_scoped_token(
            installation_id,
            repo_id=repo_id,
            permissions=READ_ONLY_PERMISSIONS,
        )
        resp = await self._send(
            "GET",
            f"/repositories/{repo_id}",
            action="get_repository",
            headers={"Authorization": f"token {scoped.token}"},
        )
        item = resp.json()
        owner = str((item.get("owner") or {}).get("login") or item["full_name"].split("/")[0])
        default_branch = str(item.get("default_branch", "main"))
        head_sha = await self.get_branch_head_sha(
            installation_id,
            repo_id,
            owner,
            str(item["name"]),
            default_branch,
            _token=scoped.token,
        )
        return RepositoryMetadata(
            github_repo_id=int(item["id"]),
            owner=owner,
            name=str(item["name"]),
            default_branch=default_branch,
            private=bool(item.get("private", True)),
            primary_language=item.get("language"),
            head_commit_sha=head_sha,
            html_url=item.get("html_url"),
        )

    async def get_branch_head_sha(
        self,
        installation_id: int,
        repo_id: int,
        owner: str,
        repo: str,
        branch: str,
        *,
        _token: str | None = None,
    ) -> str:
        token = _token
        if token is None:
            scoped = await self._mint_scoped_token(
                installation_id, repo_id=repo_id, permissions=READ_ONLY_PERMISSIONS
            )
            token = scoped.token
        resp = await self._send(
            "GET",
            f"/repos/{owner}/{repo}/git/ref/heads/{branch}",
            action="get_branch_head_sha",
            headers={"Authorization": f"token {token}"},
        )
        return str(resp.json()["object"]["sha"])

    async def get_commit(
        self, installation_id: int, repo_id: int, owner: str, repo: str, commit_sha: str
    ) -> CommitMetadata:
        scoped = await self._mint_scoped_token(
            installation_id, repo_id=repo_id, permissions=READ_ONLY_PERMISSIONS
        )
        resp = await self._send(
            "GET",
            f"/repos/{owner}/{repo}/commits/{commit_sha}",
            action="get_commit",
            headers={"Authorization": f"token {scoped.token}"},
        )
        data = resp.json()
        commit_obj = data.get("commit") or {}
        author_obj = commit_obj.get("author") or {}
        return CommitMetadata(
            sha=str(data["sha"]),
            message=str(commit_obj.get("message", "")),
            author_name=str(author_obj.get("name", "unknown")),
            committed_at=str(author_obj.get("date", "")),
        )

    async def list_tree(
        self, installation_id: int, repo_id: int, owner: str, repo: str, commit_sha: str
    ) -> list[str]:
        scoped = await self._mint_scoped_token(
            installation_id, repo_id=repo_id, permissions=READ_ONLY_PERMISSIONS
        )
        resp = await self._send(
            "GET",
            f"/repos/{owner}/{repo}/git/trees/{commit_sha}",
            action="list_tree",
            params={"recursive": "1"},
            headers={"Authorization": f"token {scoped.token}"},
        )
        tree = resp.json().get("tree", [])
        safe_paths: list[str] = []
        for entry in tree:
            if entry.get("type") != "blob":
                continue
            raw_path = str(entry.get("path", ""))
            if not raw_path:
                continue
            try:
                normalized = validate_repo_relative_path(raw_path)
            except (PolicyBlockedError, ValidationDomainError):
                continue
            if not is_blocked_file_path(normalized):
                safe_paths.append(normalized)
        return sorted(safe_paths)

    async def read_file(
        self, installation_id: int, repo_id: int, owner: str, repo: str, path: str, commit_sha: str
    ) -> str:
        safe_path = ensure_safe_readable_path(path)
        scoped = await self._mint_scoped_token(
            installation_id, repo_id=repo_id, permissions=READ_ONLY_PERMISSIONS
        )
        resp = await self._send(
            "GET",
            f"/repos/{owner}/{repo}/contents/{safe_path}",
            action="read_file",
            params={"ref": commit_sha},
            headers={"Authorization": f"token {scoped.token}"},
        )
        data = resp.json()
        if data.get("type") != "file":
            raise CaretakerError(
                ErrorCode.VALIDATION_ERROR,
                "Target path is not a readable regular file.",
                status_code=422,
            )
        size = int(data.get("size", 0))
        if size > MAX_FILE_READ_BYTES:
            raise CaretakerError(
                ErrorCode.POLICY_BLOCKED,
                "File exceeds maximum safe inspection size.",
                status_code=422,
                details={"size": size, "max_bytes": MAX_FILE_READ_BYTES},
            )
        encoded = str(data.get("content", ""))
        return base64.b64decode(encoded).decode("utf-8", errors="replace")

    async def create_pull_request(
        self, installation_id: int, repo_id: int, request: PullRequestCreateRequest
    ) -> PullRequestInfo:
        if request.head_branch == request.base_branch:
            raise CaretakerError(
                ErrorCode.POLICY_BLOCKED,
                "Refusing PR creation where head_branch equals base_branch.",
                status_code=422,
            )
        scoped = await self._mint_scoped_token(
            installation_id,
            repo_id=repo_id,
            permissions=PR_WRITE_PERMISSIONS,
        )
        async with self._client() as client:
            resp = await client.post(
                f"/repos/{request.owner}/{request.repo}/pulls",
                headers={"Authorization": f"token {scoped.token}"},
                json={
                    "title": request.title,
                    "body": request.body,
                    "head": request.head_branch,
                    "base": request.base_branch,
                },
            )
        self._raise_for_github_error(resp, "create_pull_request")
        data = resp.json()
        return PullRequestInfo(
            number=int(data["number"]),
            url=str(data["html_url"]),
            state=str(data.get("state", "open")).upper(),
            base_sha=str((data.get("base") or {}).get("sha", "")),
            head_sha=str((data.get("head") or {}).get("sha", "")),
        )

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
    ) -> str:
        """Create/update a non-default feature branch commit from base_sha via Git Data API."""
        cleaned_branch = branch_name.strip().removeprefix("refs/heads/")
        if not cleaned_branch or cleaned_branch == default_branch:
            raise CaretakerError(
                ErrorCode.POLICY_BLOCKED,
                "Refusing to push remediation commit to default branch.",
                status_code=422,
                details={"branch_name": branch_name, "default_branch": default_branch},
            )
        if not cleaned_branch.startswith("caretaker/"):
            raise CaretakerError(
                ErrorCode.POLICY_BLOCKED,
                "Remediation branch name must start with 'caretaker/'.",
                status_code=422,
                details={"branch_name": cleaned_branch},
            )

        scoped = await self._mint_scoped_token(
            installation_id, repo_id=repo_id, permissions=PR_WRITE_PERMISSIONS
        )
        headers = {"Authorization": f"token {scoped.token}"}
        base_commit = await self._send(
            "GET",
            f"/repos/{owner}/{repo}/git/commits/{base_sha}",
            action="get_git_commit",
            headers=headers,
        )
        base_tree_sha = str(base_commit.json()["tree"]["sha"])

        tree_entries = [
            {
                "path": validate_repo_relative_path(path),
                "mode": "100644",
                "type": "blob",
                "content": content,
            }
            for path, content in file_contents.items()
        ]
        tree_resp = await self._send(
            "POST",
            f"/repos/{owner}/{repo}/git/trees",
            action="create_git_tree",
            headers=headers,
            json={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        new_tree_sha = str(tree_resp.json()["sha"])

        commit_resp = await self._send(
            "POST",
            f"/repos/{owner}/{repo}/git/commits",
            action="create_git_commit",
            headers=headers,
            json={
                "message": commit_message,
                "tree": new_tree_sha,
                "parents": [base_sha],
            },
        )
        new_commit_sha = str(commit_resp.json()["sha"])

        ref_resp = await self._send(
            "POST",
            f"/repos/{owner}/{repo}/git/refs",
            action="create_git_ref",
            headers=headers,
            json={"ref": f"refs/heads/{cleaned_branch}", "sha": new_commit_sha},
        )
        _ = ref_resp
        return new_commit_sha


@dataclass
class MockRepositoryData:
    metadata: RepositoryMetadata
    commits: dict[str, CommitMetadata] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)


class MockRepositoryProvider:
    """In-memory safe test double for offline development and unit/API tests."""

    def __init__(self) -> None:
        self.installations: dict[int, InstallationMetadata] = {}
        self.repos: dict[int, MockRepositoryData] = {}
        self.created_prs: list[PullRequestInfo] = []

    def seed_installation(
        self,
        *,
        installation_id: int = 1001,
        account_login: str = "acme-saas",
        account_type: str = "Organization",
    ) -> InstallationMetadata:
        inst = InstallationMetadata(
            installation_id=installation_id,
            account_login=account_login,
            account_type=account_type,
            granted_permissions={"contents": "write", "metadata": "read", "pull_requests": "write"},
        )
        self.installations[installation_id] = inst
        return inst

    def seed_repository(
        self,
        *,
        github_repo_id: int = 918273645,
        owner: str = "acme-saas",
        name: str = "saas-subscription-billing-backend",
        default_branch: str = "main",
        primary_language: str = "Java",
        head_commit_sha: str = "7237fa2000000000000000000000000000000000",
        files: dict[str, str] | None = None,
    ) -> RepositoryMetadata:
        meta = RepositoryMetadata(
            github_repo_id=github_repo_id,
            owner=owner,
            name=name,
            default_branch=default_branch,
            private=True,
            primary_language=primary_language,
            head_commit_sha=head_commit_sha,
        )
        self.repos[github_repo_id] = MockRepositoryData(
            metadata=meta,
            commits={
                head_commit_sha: CommitMetadata(
                    sha=head_commit_sha,
                    message="Baseline SaaS Subscription Management Backend",
                    author_name="demo-author",
                    committed_at="2026-12-17T12:00:00Z",
                )
            },
            files=files or {"pom.xml": "<project><artifactId>demo</artifactId></project>"},
        )
        return meta

    async def get_installation(self, installation_id: int) -> InstallationMetadata:
        if installation_id not in self.installations:
            raise NotFoundError("Installation not found.")
        return self.installations[installation_id]

    async def list_installation_repositories(
        self, installation_id: int
    ) -> list[RepositoryMetadata]:
        if installation_id not in self.installations:
            raise NotFoundError("Installation not found.")
        return [entry.metadata for entry in self.repos.values()]

    async def get_repository(self, installation_id: int, repo_id: int) -> RepositoryMetadata:
        if installation_id not in self.installations or repo_id not in self.repos:
            raise NotFoundError("Repository not found on installation.")
        return self.repos[repo_id].metadata

    def _resolve_seeded_repo(
        self,
        installation_id: int,
        repo_id: int,
        owner: str,
        repo: str,
    ) -> MockRepositoryData:
        if installation_id not in self.installations:
            raise NotFoundError("Installation not found.")
        entry = self.repos.get(repo_id)
        if entry is None:
            raise NotFoundError("Repository not found for installation.")
        if entry.metadata.owner != owner or entry.metadata.name != repo:
            raise CaretakerError(
                ErrorCode.GITHUB_PERMISSION_DENIED,
                "Repository identifier does not match owner/repo scope.",
                status_code=403,
                retryable=False,
            )
        return entry

    async def get_branch_head_sha(
        self, installation_id: int, repo_id: int, owner: str, repo: str, branch: str
    ) -> str:
        entry = self._resolve_seeded_repo(installation_id, repo_id, owner, repo)
        return entry.metadata.head_commit_sha or ("0" * 40)

    async def get_commit(
        self, installation_id: int, repo_id: int, owner: str, repo: str, commit_sha: str
    ) -> CommitMetadata:
        entry = self._resolve_seeded_repo(installation_id, repo_id, owner, repo)
        if commit_sha in entry.commits:
            return entry.commits[commit_sha]
        raise NotFoundError("Commit not found.")

    async def list_tree(
        self, installation_id: int, repo_id: int, owner: str, repo: str, commit_sha: str
    ) -> list[str]:
        entry = self._resolve_seeded_repo(installation_id, repo_id, owner, repo)
        return sorted(p for p in entry.files if not is_blocked_file_path(p))

    async def read_file(
        self, installation_id: int, repo_id: int, owner: str, repo: str, path: str, commit_sha: str
    ) -> str:
        safe_path = ensure_safe_readable_path(path)
        entry = self._resolve_seeded_repo(installation_id, repo_id, owner, repo)
        if safe_path not in entry.files:
            raise NotFoundError("File not found.")
        return entry.files[safe_path]

    async def mint_read_token(self, installation_id: int, repo_id: int) -> str:
        return "ghs_mock_readonly_token_000000000000"

    async def create_pull_request(
        self, installation_id: int, repo_id: int, request: PullRequestCreateRequest
    ) -> PullRequestInfo:
        pr_num = len(self.created_prs) + 1
        pr = PullRequestInfo(
            number=pr_num,
            url=f"https://github.com/{request.owner}/{request.repo}/pull/{pr_num}",
            state="OPEN",
            base_sha="a" * 40,
            head_sha="b" * 40,
        )
        self.created_prs.append(pr)
        return pr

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
    ) -> str:
        cleaned = branch_name.strip().removeprefix("refs/heads/")
        if not cleaned or cleaned == default_branch or not cleaned.startswith("caretaker/"):
            raise CaretakerError(
                ErrorCode.POLICY_BLOCKED,
                "Refusing to push remediation commit to default or non-caretaker branch.",
                status_code=422,
                details={"branch_name": branch_name, "default_branch": default_branch},
            )
        entry = self._resolve_seeded_repo(installation_id, repo_id, owner, repo)
        for path, content in file_contents.items():
            entry.files[validate_repo_relative_path(path)] = content
        head_sha = ("f" * 40)[:32] + f"{len(self.created_prs) + 1:08x}"
        return head_sha

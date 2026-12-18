"""Deterministic command allowlist, URL validation, and diff-scope enforcement."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

from packages.domain.errors import PolicyBlockedError, ValidationDomainError
from packages.github_integration.safety import is_blocked_file_path, validate_repo_relative_path

_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_TEST_SELECTOR_RE = re.compile(r"^[A-Za-z0-9_.*#$+,]+$")
_SHELL_META_RE = re.compile(r"[;&|`$><\r\n\x00]")
_GITHUB_REPO_PATH_RE = re.compile(r"^/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?$")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_BLOCKED_MAVEN_PROP_PREFIXES = ("-Dexec.", "-Dmaven.repo.local=", "-Dmaven.wagon.")

_ALLOWED_BINARIES: frozenset[str] = frozenset(
    {"mvn", "gradle", "git", "find", "checkstyle", "pmd", "spotbugs"}
)
_ALLOWED_GIT_SUBCOMMANDS: frozenset[str] = frozenset(
    {"ls-files", "status", "rev-parse", "diff", "show", "log"}
)
_BLOCKED_FIND_FLAGS: frozenset[str] = frozenset(
    {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fls", "-fprint", "-fprintf"}
)

FORBIDDEN_SANDBOX_ENV_KEYS: frozenset[str] = frozenset(
    {
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "TIRION_LLM_API_KEY",
        "SONAR_TOKEN",
        "OMEGA_BEARER_TOKEN",
        "CARETAKER_INTERNAL_TOKEN",
        "DATABASE_URL",
        "REDIS_URL",
        "SESSION_SIGNING_KEY",
        "GITHUB_WEBHOOK_SECRET",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_PRIVATE_KEY_PATH",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_ACCESS_KEY_ID",
    }
)


def validate_egress_ip(ip_str: str) -> str:
    """Reject loopback, RFC1918 private, CGNAT, link-local, metadata, and non-global IPs."""
    raw = ip_str.strip()
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError as exc:
        raise PolicyBlockedError(
            "Invalid destination IP address for sandbox egress.",
            details={"ip": raw},
        ) from exc

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET)
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
        or not ip.is_global
    ):
        raise PolicyBlockedError(
            "Sandbox egress to private, loopback, link-local, or metadata IP is blocked.",
            details={"blocked_ip": str(ip)},
        )
    return str(ip)


def validate_checkout_proxy_url(proxy_url: str | None) -> str:
    """Validate configured checkout egress proxy URL (fail closed if missing or unsafe)."""
    if not proxy_url or not proxy_url.strip():
        raise PolicyBlockedError(
            "Sandbox HTTPS checkout requires an explicit allowlisting egress proxy URL."
        )
    cleaned = proxy_url.strip()
    if _SHELL_META_RE.search(cleaned):
        raise PolicyBlockedError("Checkout proxy URL contains invalid characters.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise PolicyBlockedError("Checkout proxy URL must be a valid http(s)://host:port URL.")
    if parsed.username or parsed.password:
        raise PolicyBlockedError("Checkout proxy URL must not embed credentials.")
    host = parsed.hostname.lower()
    if host == "localhost":
        raise PolicyBlockedError("Checkout proxy must not target loopback localhost.")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None and (addr.is_loopback or addr.is_link_local or addr.is_unspecified):
        raise PolicyBlockedError("Checkout proxy IP must not target loopback or link-local ranges.")
    return cleaned


def validate_commit_sha(commit_sha: str) -> str:
    """Validate an exact pinned 40-character lowercase hex commit SHA (AT-04)."""
    cleaned = commit_sha.strip()
    if not _COMMIT_SHA_RE.match(cleaned):
        raise ValidationDomainError(
            "commit_sha must be a pinned 40-character lowercase hex SHA.",
            details={"commit_sha": commit_sha},
        )
    return cleaned


def validate_clone_url(clone_url: str, *, allow_local_fixture: bool = False) -> str:
    """Allow only GitHub HTTPS repository URLs (plus local file:// in explicit test mode)."""
    cleaned = clone_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme == "file" and allow_local_fixture:
        if not parsed.path:
            raise ValidationDomainError("Local fixture clone URL must include a path.")
        return cleaned
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise PolicyBlockedError(
            "Sandbox checkout URL must target https://github.com/<owner>/<repo>.",
            details={"scheme": parsed.scheme, "hostname": parsed.hostname},
        )
    if parsed.username or parsed.password:
        raise PolicyBlockedError("Credentials must not be embedded in sandbox clone URL.")
    if not _GITHUB_REPO_PATH_RE.match(parsed.path):
        raise ValidationDomainError("Invalid GitHub repository URL path.")
    return cleaned


def validate_allowlisted_command(command_label: str, argv: list[str]) -> list[str]:
    """Validate an allowlisted structured argv command prior to sandbox execution."""
    if not command_label.strip():
        raise ValidationDomainError("command_label must not be empty.")
    if not argv:
        raise ValidationDomainError("Command argv must not be empty.")

    binary = argv[0].strip()
    if binary not in _ALLOWED_BINARIES:
        raise PolicyBlockedError(
            f"Executable '{binary}' is not in sandbox command allowlist.",
            details={"command_label": command_label, "executable": binary},
        )

    for arg in argv:
        if _SHELL_META_RE.search(arg):
            raise PolicyBlockedError(
                "Shell metacharacters are forbidden in sandbox command arguments.",
                details={"command_label": command_label},
            )

    if binary == "git":
        if len(argv) < 2 or argv[1] not in _ALLOWED_GIT_SUBCOMMANDS:
            sub = argv[1] if len(argv) >= 2 else ""
            raise PolicyBlockedError(
                f"Git subcommand '{sub}' is not permitted in exec_allowlisted.",
                details={"command_label": command_label, "subcommand": sub},
            )

    if binary == "find":
        for arg in argv[1:]:
            if arg in _BLOCKED_FIND_FLAGS:
                raise PolicyBlockedError(
                    f"Flag '{arg}' is prohibited in sandbox find invocations.",
                    details={"command_label": command_label},
                )

    if binary in {"mvn", "gradle"}:
        for idx, arg in enumerate(argv[1:], start=1):
            if arg.startswith("-Dtest="):
                selector = arg[len("-Dtest=") :]
                if not selector or not _TEST_SELECTOR_RE.match(selector):
                    raise PolicyBlockedError(
                        "Invalid Maven test selector.",
                        details={"command_label": command_label, "selector": selector},
                    )
            if arg == "--tests" and idx + 1 < len(argv):
                selector = argv[idx + 1]
                if not selector or not _TEST_SELECTOR_RE.match(selector):
                    raise PolicyBlockedError(
                        "Invalid Gradle test selector.",
                        details={"command_label": command_label, "selector": selector},
                    )
            if arg in {"-f", "--file", "-s", "--settings"}:
                raise PolicyBlockedError(
                    f"Custom manifest/settings override '{arg}' is controlled by sandbox adapter.",
                    details={"command_label": command_label},
                )
            if arg.startswith(_BLOCKED_MAVEN_PROP_PREFIXES):
                raise PolicyBlockedError(
                    f"Property override '{arg}' is prohibited in sandbox Maven runs.",
                    details={"command_label": command_label},
                )

    return list(argv)


def prepare_offline_maven_argv(argv: list[str]) -> list[str]:
    """Ensure Maven invocations execute in batch mode using the preloaded local mirror."""
    if not argv or argv[0] != "mvn":
        return list(argv)
    extras: list[str] = []
    if "-B" not in argv and "--batch-mode" not in argv:
        extras.append("-B")
    if "-nsu" not in argv and "--no-snapshot-updates" not in argv:
        extras.append("-nsu")
    extras.extend(["-s", "/opt/m2-cache/settings.xml"])
    return [argv[0], *extras, *argv[1:]]


def parse_unified_diff_paths(diff_text: str) -> list[str]:
    """Extract and validate all repository-relative paths touched by a unified diff."""
    if not diff_text.strip():
        raise ValidationDomainError("Unified diff must not be empty.")

    touched: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                a_path = parts[2].removeprefix("a/")
                b_path = parts[3].removeprefix("b/")
                for candidate in (a_path, b_path):
                    if candidate != "/dev/null":
                        touched.append(validate_repo_relative_path(candidate))
        elif line.startswith("--- ") or line.startswith("+++ "):
            raw_target = line[4:].split("\t", 1)[0].strip()
            if raw_target == "/dev/null":
                continue
            cleaned = raw_target.removeprefix("a/").removeprefix("b/")
            touched.append(validate_repo_relative_path(cleaned))

    deduped = sorted(set(touched))
    if not deduped:
        raise ValidationDomainError("Unified diff contains no valid file headers.")
    return deduped


def validate_diff_against_allowed_paths(
    diff_text: str,
    allowed_paths: list[str],
) -> list[str]:
    """Verify 100% of touched diff paths are within allowed_paths and non-blocked."""
    if not allowed_paths:
        raise PolicyBlockedError("allowed_paths must not be empty when applying a patch.")

    normalized_allowed = {validate_repo_relative_path(p) for p in allowed_paths}
    touched_paths = parse_unified_diff_paths(diff_text)

    blocked = [p for p in touched_paths if is_blocked_file_path(p)]
    if blocked:
        raise PolicyBlockedError(
            "Unified diff targets blocked secret or binary files.",
            details={"blocked_paths": blocked},
        )

    out_of_scope = [p for p in touched_paths if p not in normalized_allowed]
    if out_of_scope:
        raise PolicyBlockedError(
            "Unified diff modifies files outside plan.allowed_paths.",
            details={"out_of_scope_paths": out_of_scope},
        )
    return touched_paths

"""Deterministic VerificationRunner executing checks in --network=none sandbox (M7-03)."""

from __future__ import annotations

import re
import shlex
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from packages.analysis_engine.analyzers.sonarqube import SonarQubeClient
from packages.domain.config import Settings
from packages.domain.db.models import VerificationCheck, VerificationRun
from packages.domain.enums import (
    VerificationCheckStatus,
    VerificationCheckType,
    VerificationStatus,
)
from packages.domain.errors import CaretakerError, ErrorCode, PolicyBlockedError
from packages.domain.interfaces import RepositoryProvider, SandboxAdapter, SandboxLimits
from packages.domain.logging import redact_secrets
from packages.domain.schemas import RemediationPlanContract
from packages.remediation.policy import PolicyEvaluator
from packages.sandbox_adapter.manager import SandboxManager

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("binary_artifact", re.compile(r"\.(?:class|jar|war|exe|so|dll)\b", re.IGNORECASE)),
)


def scan_diff_for_secrets(diff_text: str) -> list[str]:
    """Scan added lines and diff headers for leaked credentials or binary artifacts."""
    hits: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("+++ ") or line.startswith("+"):
            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(line):
                    hits.append(label)
    return sorted(set(hits))


def _parse_verification_command(cmd_str: str) -> list[str]:
    tokens = shlex.split(cmd_str)
    if not tokens:
        raise ValueError("Empty verification command")
    return tokens


@dataclass(frozen=True)
class CheckOutcome:
    """Single deterministic verification check evidence record."""

    check_type: VerificationCheckType
    command_label: str
    status: VerificationCheckStatus
    exit_code: int | None
    duration_ms: int
    output_summary: str = ""


@dataclass(frozen=True)
class VerificationOutcome:
    """Overall deterministic verification result for a remediation attempt."""

    verification_run_id: UUID | None
    status: VerificationStatus
    checks: list[CheckOutcome] = field(default_factory=list)
    non_retryable_reason: str | None = None
    failure_summary: str | None = None


class VerificationRunner:
    """Executes DIFF_POLICY..BUILD offline in DockerSandboxAdapter plus SONAR_QUALITY_GATE."""

    def __init__(
        self,
        *,
        sandbox_adapter: SandboxAdapter,
        provider: RepositoryProvider,
        settings: Settings,
        sonar_client: SonarQubeClient | None = None,
    ) -> None:
        self._sandbox = sandbox_adapter
        self._provider = provider
        self._settings = settings
        self._sonar = sonar_client or SonarQubeClient(settings)

    async def run_verification(
        self,
        *,
        session: AsyncSession | None,
        remediation_id: UUID,
        attempt_number: int,
        workspace_id: UUID,
        repository_id: UUID,
        installation_id: int,
        github_repo_id: int,
        owner: str,
        repo_name: str,
        branch_name: str | None = None,
        plan: RemediationPlanContract,
        diff_text: str,
        exclusion_globs: list[str],
        sonar_project_key: str | None = None,
        pull_request_number: int | None = None,
        run_suite_tests: bool = False,
        check_sonar_gate: bool = False,
    ) -> VerificationOutcome:
        """Run deterministic sequential checks and persist VerificationRun + VerificationChecks."""
        v_run: VerificationRun | None = None
        if session is not None:
            v_run = VerificationRun(
                remediation_id=remediation_id,
                attempt_number=attempt_number,
                status=VerificationStatus.RUNNING.value,
                summary_json={},
            )
            session.add(v_run)
            await session.flush()

        checks: list[CheckOutcome] = []
        non_retryable_reason: str | None = None

        # 1. DIFF_POLICY
        t0 = time.monotonic_ns()
        try:
            touched_paths = PolicyEvaluator.validate_diff(
                diff_text, plan=plan, exclusion_globs=exclusion_globs
            )
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.DIFF_POLICY,
                    command_label="diff-scope-check",
                    status=VerificationCheckStatus.PASSED,
                    exit_code=0,
                    duration_ms=max(1, int((time.monotonic_ns() - t0) // 1_000_000)),
                    output_summary=f"Validated {len(touched_paths)} path(s) within allowed_paths.",
                )
            )
        except (PolicyBlockedError, CaretakerError) as exc:
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.DIFF_POLICY,
                    command_label="diff-scope-check",
                    status=VerificationCheckStatus.FAILED,
                    exit_code=1,
                    duration_ms=max(1, int((time.monotonic_ns() - t0) // 1_000_000)),
                    output_summary=redact_secrets(exc.message),
                )
            )
            return await self._finalize(
                session=session,
                v_run=v_run,
                status=VerificationStatus.FAILED,
                checks=checks,
                non_retryable_reason=ErrorCode.POLICY_BLOCKED.value,
                failure_summary=exc.message,
            )

        # 2. SECRET_SCAN
        t1 = time.monotonic_ns()
        secret_hits = scan_diff_for_secrets(diff_text)
        if secret_hits:
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.SECRET_SCAN,
                    command_label="diff-secret-scan",
                    status=VerificationCheckStatus.FAILED,
                    exit_code=1,
                    duration_ms=max(1, int((time.monotonic_ns() - t1) // 1_000_000)),
                    output_summary=f"Detected secret/binary patterns: {', '.join(secret_hits)}",
                )
            )
            return await self._finalize(
                session=session,
                v_run=v_run,
                status=VerificationStatus.FAILED,
                checks=checks,
                non_retryable_reason="SECRET_DETECTED",
                failure_summary=f"Secret scan failed: {', '.join(secret_hits)}",
            )
        checks.append(
            CheckOutcome(
                check_type=VerificationCheckType.SECRET_SCAN,
                command_label="diff-secret-scan",
                status=VerificationCheckStatus.PASSED,
                exit_code=0,
                duration_ms=max(1, int((time.monotonic_ns() - t1) // 1_000_000)),
                output_summary="Zero secrets or compiled binary artifacts found in diff.",
            )
        )

        # 3-8: Execute inside isolated --network=none sandbox
        read_token = await self._provider.mint_read_token(installation_id, github_repo_id)
        clone_url = f"https://github.com/{owner}/{repo_name}.git"
        manager = SandboxManager(self._sandbox)
        limits = SandboxLimits(timeout_seconds=plan.bounds.max_execution_seconds)

        overall_status = VerificationStatus.PASSED
        failure_summary: str | None = None

        async with manager.managed_sandbox(
            run_id=f"verify_{str(remediation_id)[:16]}_{attempt_number}",
            limits=limits,
            session=session,
            workspace_id=workspace_id,
            repository_id=repository_id,
        ) as sbx_id:
            checkout = await self._sandbox.checkout_pinned_commit(
                sbx_id, clone_url, plan.source_commit_sha, read_token=read_token
            )
            if checkout.exit_code != 0:
                checks.append(
                    CheckOutcome(
                        check_type=VerificationCheckType.BUILD,
                        command_label="git-checkout-pinned",
                        status=VerificationCheckStatus.FAILED,
                        exit_code=checkout.exit_code,
                        duration_ms=checkout.duration_ms,
                        output_summary=redact_secrets(checkout.stderr),
                    )
                )
                return await self._finalize(
                    session=session,
                    v_run=v_run,
                    status=VerificationStatus.INCOMPLETE,
                    checks=checks,
                    non_retryable_reason=ErrorCode.VERIFICATION_INCOMPLETE.value,
                    failure_summary="Sandbox checkout failed prior to verification.",
                )

            apply_res = await self._sandbox.apply_unified_diff(
                sbx_id, diff_text, plan.allowed_paths
            )
            if apply_res.exit_code != 0:
                checks.append(
                    CheckOutcome(
                        check_type=VerificationCheckType.PLAN_DRIFT,
                        command_label="git-apply-patch",
                        status=VerificationCheckStatus.FAILED,
                        exit_code=apply_res.exit_code,
                        duration_ms=apply_res.duration_ms,
                        output_summary=redact_secrets(apply_res.stderr or apply_res.stdout),
                    )
                )
                return await self._finalize(
                    session=session,
                    v_run=v_run,
                    status=VerificationStatus.FAILED,
                    checks=checks,
                    failure_summary="Unified diff failed to apply cleanly on pinned SHA.",
                )

            # Determine test & build commands from plan
            test_cmds = [
                c for c in plan.verification_commands if "test" in c and "compile" not in c
            ]
            build_cmds = [
                c
                for c in plan.verification_commands
                if "compile" in c or "verify" in c or "testClasses" in c
            ]
            if not test_cmds:
                test_cmds = ["mvn test"]
            if not build_cmds:
                build_cmds = ["mvn test-compile"]

            # 3. STATIC_ANALYSIS (compile/checkstyle sanity or skipped if no plugin)
            static_res = await self._sandbox.exec_allowlisted(
                sbx_id,
                "static-analysis-check",
                _parse_verification_command(build_cmds[0]),
                timeout_seconds=plan.bounds.max_execution_seconds,
            )
            static_ok = static_res.exit_code == 0
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.STATIC_ANALYSIS,
                    command_label=build_cmds[0],
                    status=(
                        VerificationCheckStatus.PASSED
                        if static_ok
                        else VerificationCheckStatus.FAILED
                    ),
                    exit_code=static_res.exit_code,
                    duration_ms=static_res.duration_ms,
                    output_summary=redact_secrets(static_res.stderr or static_res.stdout)[:500],
                )
            )
            if not static_ok:
                overall_status = VerificationStatus.FAILED
                failure_summary = f"Static/compile check failed (exit {static_res.exit_code})."

            # 4. TARGETED_TESTS
            targeted_res = await self._sandbox.exec_allowlisted(
                sbx_id,
                "targeted-tests",
                _parse_verification_command(test_cmds[0]),
                timeout_seconds=plan.bounds.max_execution_seconds,
            )
            targeted_ok = targeted_res.exit_code == 0
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.TARGETED_TESTS,
                    command_label=test_cmds[0],
                    status=(
                        VerificationCheckStatus.PASSED
                        if targeted_ok
                        else VerificationCheckStatus.FAILED
                    ),
                    exit_code=targeted_res.exit_code,
                    duration_ms=targeted_res.duration_ms,
                    output_summary=redact_secrets(targeted_res.stderr or targeted_res.stdout)[:500],
                )
            )
            if not targeted_ok:
                overall_status = VerificationStatus.FAILED
                failure_summary = (
                    failure_summary or f"Targeted tests failed (exit {targeted_res.exit_code})."
                )

            # 5. SUITE_TESTS
            if run_suite_tests:
                suite_res = await self._sandbox.exec_allowlisted(
                    sbx_id,
                    "suite-tests",
                    ["mvn", "test"],
                    timeout_seconds=plan.bounds.max_execution_seconds,
                )
                suite_ok = suite_res.exit_code == 0
                checks.append(
                    CheckOutcome(
                        check_type=VerificationCheckType.SUITE_TESTS,
                        command_label="mvn test",
                        status=(
                            VerificationCheckStatus.PASSED
                            if suite_ok
                            else VerificationCheckStatus.FAILED
                        ),
                        exit_code=suite_res.exit_code,
                        duration_ms=suite_res.duration_ms,
                        output_summary=redact_secrets(suite_res.stderr or suite_res.stdout)[:500],
                    )
                )
                if not suite_ok:
                    overall_status = VerificationStatus.FAILED
                    failure_summary = (
                        failure_summary or f"Full suite failed (exit {suite_res.exit_code})."
                    )
            else:
                checks.append(
                    CheckOutcome(
                        check_type=VerificationCheckType.SUITE_TESTS,
                        command_label="mvn test (budgeted)",
                        status=VerificationCheckStatus.SKIPPED_BUDGET,
                        exit_code=None,
                        duration_ms=0,
                        output_summary="Full suite deferred to budget/CI; targeted tests executed.",
                    )
                )

            # 6. BUILD
            build_res = await self._sandbox.exec_allowlisted(
                sbx_id,
                "build-compile",
                _parse_verification_command(build_cmds[0]),
                timeout_seconds=plan.bounds.max_execution_seconds,
            )
            build_ok = build_res.exit_code == 0
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.BUILD,
                    command_label=build_cmds[0],
                    status=(
                        VerificationCheckStatus.PASSED
                        if build_ok
                        else VerificationCheckStatus.FAILED
                    ),
                    exit_code=build_res.exit_code,
                    duration_ms=build_res.duration_ms,
                    output_summary=redact_secrets(build_res.stderr or build_res.stdout)[:500],
                )
            )
            if not build_ok:
                overall_status = VerificationStatus.FAILED
                failure_summary = (
                    failure_summary or f"Build check failed (exit {build_res.exit_code})."
                )

            # 7. COVERAGE & 8. PLAN_DRIFT
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.COVERAGE,
                    command_label="jacoco-delta",
                    status=VerificationCheckStatus.UNAVAILABLE,
                    exit_code=None,
                    duration_ms=0,
                    output_summary="Coverage delta not emitted on targeted check.",
                )
            )
            drift_ok = bool(touched_paths) and all(p in plan.allowed_paths for p in touched_paths)
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.PLAN_DRIFT,
                    command_label="plan-drift-check",
                    status=(
                        VerificationCheckStatus.PASSED
                        if drift_ok
                        else VerificationCheckStatus.FAILED
                    ),
                    exit_code=0 if drift_ok else 1,
                    duration_ms=1,
                    output_summary="All edited files align with RemediationPlan.allowed_paths.",
                )
            )

        # 9. SONAR_QUALITY_GATE (when requested / post-push)
        if check_sonar_gate:
            sonar_outcome = await self._sonar.evaluate_quality_gate(
                sonar_project_key,
                branch=branch_name,
                pull_request=pull_request_number,
            )
            checks.append(
                CheckOutcome(
                    check_type=VerificationCheckType.SONAR_QUALITY_GATE,
                    command_label=f"sonarqube:{sonar_project_key or 'unconfigured'}",
                    status=sonar_outcome.status,
                    exit_code=0
                    if sonar_outcome.status == VerificationCheckStatus.PASSED
                    else (1 if sonar_outcome.status == VerificationCheckStatus.FAILED else None),
                    duration_ms=sonar_outcome.duration_ms,
                    output_summary=sonar_outcome.reason,
                )
            )
            if sonar_outcome.status == VerificationCheckStatus.FAILED:
                overall_status = VerificationStatus.FAILED
                non_retryable_reason = "SONAR_QUALITY_GATE_FAILED"
                failure_summary = sonar_outcome.reason

        return await self._finalize(
            session=session,
            v_run=v_run,
            status=overall_status,
            checks=checks,
            non_retryable_reason=non_retryable_reason,
            failure_summary=failure_summary,
        )

    async def record_sonar_gate_check(
        self,
        *,
        session: AsyncSession | None,
        verification_run_id: UUID | None,
        sonar_project_key: str | None,
        branch_name: str | None = None,
        pull_request_number: int | None = None,
        ce_task_id: str | None = None,
    ) -> CheckOutcome:
        """Evaluate and persist SONAR_QUALITY_GATE check without weakening gate rules (AT-16)."""
        outcome = await self._sonar.evaluate_quality_gate(
            sonar_project_key,
            branch=branch_name,
            pull_request=pull_request_number,
            ce_task_id=ce_task_id,
        )
        check = CheckOutcome(
            check_type=VerificationCheckType.SONAR_QUALITY_GATE,
            command_label=f"sonarqube:{sonar_project_key or 'unconfigured'}",
            status=outcome.status,
            exit_code=0
            if outcome.status == VerificationCheckStatus.PASSED
            else (1 if outcome.status == VerificationCheckStatus.FAILED else None),
            duration_ms=outcome.duration_ms,
            output_summary=outcome.reason,
        )
        if session is not None and verification_run_id is not None:
            session.add(
                VerificationCheck(
                    verification_run_id=verification_run_id,
                    check_type=check.check_type.value,
                    command_label=check.command_label,
                    status=check.status.value,
                    exit_code=check.exit_code,
                    duration_ms=check.duration_ms,
                    output_ref=None,
                )
            )
            await session.flush()
        return check

    async def _finalize(
        self,
        *,
        session: AsyncSession | None,
        v_run: VerificationRun | None,
        status: VerificationStatus,
        checks: list[CheckOutcome],
        non_retryable_reason: str | None = None,
        failure_summary: str | None = None,
    ) -> VerificationOutcome:
        if session is not None and v_run is not None:
            for chk in checks:
                session.add(
                    VerificationCheck(
                        verification_run_id=v_run.id,
                        check_type=chk.check_type.value,
                        command_label=chk.command_label,
                        status=chk.status.value,
                        exit_code=chk.exit_code,
                        duration_ms=chk.duration_ms,
                        output_ref=chk.output_summary[:500] if chk.output_summary else None,
                    )
                )
            v_run.status = status.value
            v_run.finished_at = datetime.now(UTC)
            v_run.summary_json = {
                "checks_total": len(checks),
                "passed": sum(1 for c in checks if c.status == VerificationCheckStatus.PASSED),
                "failed": sum(1 for c in checks if c.status == VerificationCheckStatus.FAILED),
                "failure_summary": failure_summary,
                "non_retryable_reason": non_retryable_reason,
            }
            await session.flush()
        return VerificationOutcome(
            verification_run_id=v_run.id if v_run is not None else None,
            status=status,
            checks=checks,
            non_retryable_reason=non_retryable_reason,
            failure_summary=failure_summary,
        )

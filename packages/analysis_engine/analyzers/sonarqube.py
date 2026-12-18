"""SonarQube Cloud REST/MCP issue ingestion and Quality Gate client (M6-05 / ADR-012)."""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from packages.domain.config import Settings
from packages.domain.enums import (
    ConfidenceBucket,
    FindingCategory,
    RiskTier,
    Severity,
    VerificationCheckStatus,
)
from packages.domain.logging import redact_secrets
from packages.domain.schemas import NormalizedFinding

_SONAR_SEVERITY_MAP: dict[str, Severity] = {
    "BLOCKER": Severity.CRITICAL,
    "CRITICAL": Severity.HIGH,
    "MAJOR": Severity.MEDIUM,
    "MINOR": Severity.LOW,
    "INFO": Severity.INFO,
}


@dataclass(frozen=True)
class SonarQualityGateOutcome:
    """Deterministic result from evaluating a project's SonarQube Quality Gate."""

    status: VerificationCheckStatus
    project_key: str | None
    gate_status_raw: str | None
    duration_ms: int
    conditions: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""


def _clean_sonar_component_path(component: str, project_key: str | None) -> str:
    if ":" in component:
        prefix, rest = component.split(":", 1)
        if not project_key or prefix == project_key:
            return rest.lstrip("/")
    return component.lstrip("/")


def _sonar_fingerprint(project_key: str, rule_id: str, file_path: str, line: int | None) -> str:
    payload = f"sonarqube|{project_key}|{rule_id}|{file_path}|{line or 0}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_sonar_issues(
    issues: list[dict[str, Any]],
    *,
    project_key: str,
) -> list[NormalizedFinding]:
    """Normalize SonarQube Cloud REST or MCP issue payloads into canonical NormalizedFindings."""
    normalized: list[NormalizedFinding] = []
    for raw in issues:
        status = str(raw.get("status", "OPEN")).upper()
        if status in {"CLOSED", "RESOLVED"}:
            continue

        rule_id = str(raw.get("rule") or raw.get("ruleKey") or "sonar:unknown")
        issue_type = str(raw.get("type") or "CODE_SMELL").upper()
        raw_sev = str(raw.get("severity") or "MAJOR").upper()
        severity = _SONAR_SEVERITY_MAP.get(raw_sev, Severity.MEDIUM)

        component = str(raw.get("component") or raw.get("file") or "unknown")
        file_path = _clean_sonar_component_path(component, project_key) or "unknown"

        text_range = raw.get("textRange") or {}
        start_line = raw.get("line") or text_range.get("startLine")
        end_line = text_range.get("endLine") or start_line
        start_int = int(start_line) if isinstance(start_line, int) and start_line >= 1 else None
        end_int = int(end_line) if isinstance(end_line, int) and end_line >= 1 else start_int
        if start_int is not None and end_int is not None and end_int < start_int:
            end_int = start_int

        if issue_type in {"VULNERABILITY", "SECURITY_HOTSPOT"}:
            category = FindingCategory.RELIABILITY
            risk_tier = RiskTier.HIGH
        elif issue_type == "BUG":
            category = FindingCategory.RELIABILITY
            risk_tier = (
                RiskTier.HIGH if severity in {Severity.CRITICAL, Severity.HIGH} else RiskTier.LOW
            )
        else:
            category = FindingCategory.CODE_QUALITY
            risk_tier = (
                RiskTier.MEDIUM if severity in {Severity.CRITICAL, Severity.HIGH} else RiskTier.LOW
            )

        title = str(raw.get("message") or f"SonarQube rule {rule_id}")[:255]
        if len(title) < 3:
            title = f"SonarQube finding {rule_id}"
        description = str(raw.get("message") or f"SonarQube reported {issue_type} on {file_path}")[
            :4000
        ]
        if len(description) < 3:
            description = f"SonarQube reported {rule_id}."

        issue_key = str(raw.get("key") or "")
        normalized.append(
            NormalizedFinding(
                rule_id=f"SONAR:{rule_id}",
                canonical_rule_id=rule_id,
                category=category,
                title=title,
                description=description,
                file_path=file_path,
                start_line=start_int,
                end_line=end_int,
                severity=severity,
                confidence=0.90,
                confidence_bucket=ConfidenceBucket.HIGH,
                evidence={
                    "analyzer_evidence": {
                        "sonar_issue_key": issue_key,
                        "sonar_type": issue_type,
                        "sonar_severity": raw_sev,
                        "sonar_project_key": project_key,
                        "effort": raw.get("effort"),
                        "tags": list(raw.get("tags") or []),
                    }
                },
                recommended_remediation=f"Resolve SonarQube rule {rule_id} in {file_path}.",
                risk_tier=risk_tier,
                detection_source="sonarqube_cloud",
                fingerprint=_sonar_fingerprint(project_key, rule_id, file_path, start_int),
            )
        )
    return normalized


class SonarQubeClient:
    """Client for SonarQube Cloud issues and unweakened Quality Gate verification."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._host_url = settings.sonar_host_url.rstrip("/")
        self._organization = settings.sonar_organization.strip()
        self._token = settings.sonar_token.get_secret_value().strip()
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._host_url,
            timeout=httpx.Timeout(15.0, connect=5.0),
            headers=self._headers(),
            transport=self._transport,
        )

    async def search_project_issues(
        self,
        project_key: str | None,
        *,
        branch: str | None = None,
        pull_request: int | None = None,
        page_size: int = 100,
    ) -> tuple[list[NormalizedFinding], str]:
        """Fetch open SonarQube issues for a configured project; returns (findings, status)."""
        if not project_key or not project_key.strip():
            return [], "UNAVAILABLE"
        cleaned_key = project_key.strip()
        params: dict[str, Any] = {
            "componentKeys": cleaned_key,
            "resolved": "false",
            "ps": min(max(page_size, 1), 500),
        }
        if pull_request is not None:
            params["pullRequest"] = str(pull_request)
        elif branch:
            params["branch"] = branch

        try:
            async with self._client() as client:
                resp = await client.get("/api/issues/search", params=params)
        except httpx.HTTPError:
            return [], "UNAVAILABLE"

        if resp.status_code >= 400:
            return [], "UNAVAILABLE"

        payload = resp.json()
        raw_issues = list(payload.get("issues") or [])
        return normalize_sonar_issues(raw_issues, project_key=cleaned_key), "OK"

    async def wait_for_ce_task(
        self,
        ce_task_id: str,
        *,
        timeout_seconds: float = 60.0,
        poll_interval: float = 2.0,
    ) -> str:
        """Poll SonarQube Compute Engine background task until SUCCESS/FAILED/CANCELED."""
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            async with self._client() as client:
                resp = await client.get("/api/ce/task", params={"id": ce_task_id})
            if resp.status_code >= 400:
                return "FAILED"
            task = resp.json().get("task") or {}
            status = str(task.get("status") or "").upper()
            if status in {"SUCCESS", "FAILED", "CANCELED"}:
                return status
            await asyncio.sleep(poll_interval)
        return "TIMEOUT"

    async def evaluate_quality_gate(
        self,
        project_key: str | None,
        *,
        branch: str | None = None,
        pull_request: int | None = None,
        ce_task_id: str | None = None,
    ) -> SonarQualityGateOutcome:
        """Evaluate unweakened SonarQube Quality Gate status for a project/branch/PR."""
        start_ns = time.monotonic_ns()
        if not project_key or not project_key.strip():
            return SonarQualityGateOutcome(
                status=VerificationCheckStatus.UNAVAILABLE,
                project_key=None,
                gate_status_raw=None,
                duration_ms=0,
                reason="Repository has no sonar_project_key configured.",
            )

        cleaned_key = project_key.strip()
        if ce_task_id:
            ce_status = await self.wait_for_ce_task(ce_task_id)
            if ce_status != "SUCCESS":
                duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
                return SonarQualityGateOutcome(
                    status=VerificationCheckStatus.FAILED,
                    project_key=cleaned_key,
                    gate_status_raw=ce_status,
                    duration_ms=duration_ms,
                    reason=f"SonarQube Compute Engine task ended with status {ce_status}.",
                )

        params: dict[str, Any] = {"projectKey": cleaned_key}
        if pull_request is not None:
            params["pullRequest"] = str(pull_request)
        elif branch:
            params["branch"] = branch

        try:
            async with self._client() as client:
                resp = await client.get("/api/qualitygates/project_status", params=params)
        except httpx.HTTPError as exc:
            duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
            return SonarQualityGateOutcome(
                status=VerificationCheckStatus.UNAVAILABLE,
                project_key=cleaned_key,
                gate_status_raw=None,
                duration_ms=duration_ms,
                reason=redact_secrets(f"SonarQube transport error: {type(exc).__name__}"),
            )

        duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
        if resp.status_code == 404:
            return SonarQualityGateOutcome(
                status=VerificationCheckStatus.UNAVAILABLE,
                project_key=cleaned_key,
                gate_status_raw=None,
                duration_ms=duration_ms,
                reason="SonarQube project or branch analysis not found.",
            )
        if resp.status_code >= 400:
            return SonarQualityGateOutcome(
                status=VerificationCheckStatus.FAILED,
                project_key=cleaned_key,
                gate_status_raw=f"HTTP_{resp.status_code}",
                duration_ms=duration_ms,
                reason=f"SonarQube Quality Gate query failed with HTTP {resp.status_code}.",
            )

        proj_status = resp.json().get("projectStatus") or {}
        raw_status = str(proj_status.get("status") or "NONE").upper()
        conditions = list(proj_status.get("conditions") or [])
        if raw_status == "OK":
            check_status = VerificationCheckStatus.PASSED
            reason = "SonarQube Quality Gate passed (OK)."
        elif raw_status == "NONE":
            check_status = VerificationCheckStatus.UNAVAILABLE
            reason = "SonarQube Quality Gate status is NONE (no analysis available yet)."
        else:
            check_status = VerificationCheckStatus.FAILED
            reason = f"SonarQube Quality Gate reported {raw_status}."

        return SonarQualityGateOutcome(
            status=check_status,
            project_key=cleaned_key,
            gate_status_raw=raw_status,
            duration_ms=duration_ms,
            conditions=conditions,
            reason=reason,
        )

"""M6 unit tests for schema idempotency guards, SonarQube enum, and sandbox env boundaries."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from packages.domain.db.models import (
    FindingOccurrence,
    GitHubInstallation,
    Repository,
    ScanRun,
    UsageRecord,
    Workspace,
)
from packages.domain.enums import (
    ConfidenceBucket,
    FindingCategory,
    RiskTier,
    ScanTriggerType,
    Severity,
    UsageMetricType,
    VerificationCheckType,
)
from packages.domain.scan_service import _persist_findings, _record_usage_idempotent
from packages.domain.schemas import AutonomyPolicyInput, NormalizedFinding
from packages.sandbox_adapter.allowlist import FORBIDDEN_SANDBOX_ENV_KEYS


def test_m6_enums_and_forbidden_sandbox_env_keys() -> None:
    """Verify SONAR_QUALITY_GATE enum and M6/M7 secret env keys are blocked from sandboxes."""
    assert VerificationCheckType.SONAR_QUALITY_GATE.value == "SONAR_QUALITY_GATE"
    for key in (
        "SONAR_TOKEN",
        "OMEGA_BEARER_TOKEN",
        "CARETAKER_INTERNAL_TOKEN",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "TIRION_LLM_API_KEY",
    ):
        assert key in FORBIDDEN_SANDBOX_ENV_KEYS


@pytest.mark.asyncio
async def test_persist_findings_is_idempotent_across_crash_replay(sqlite_async_session) -> None:
    """AT-17: Re-running _persist_findings for one scan_run_id adds zero duplicate rows."""
    ws = Workspace(name="M6 WS", slug=f"m6-ws-{uuid4().hex[:8]}")
    sqlite_async_session.add(ws)
    await sqlite_async_session.flush()

    inst = GitHubInstallation(
        workspace_id=ws.id,
        installation_id=9001,
        account_login="acme",
        account_type="Organization",
        granted_permissions={"contents": "read"},
    )
    sqlite_async_session.add(inst)
    await sqlite_async_session.flush()

    repo = Repository(
        workspace_id=ws.id,
        installation_id=inst.id,
        github_repo_id=4242,
        owner="acme",
        name="billing",
        default_branch="main",
        selected=True,
    )
    sqlite_async_session.add(repo)
    await sqlite_async_session.flush()

    scan = ScanRun(
        workspace_id=ws.id,
        repository_id=repo.id,
        commit_sha="a" * 40,
        exclusion_hash="b" * 64,
        trigger_type=ScanTriggerType.MANUAL.value,
        status="PRIORITIZING",
    )
    sqlite_async_session.add(scan)
    await sqlite_async_session.flush()

    finding = NormalizedFinding(
        rule_id="JAVA_STRUCT:UNGUARDED_NULL_DEREF",
        canonical_rule_id="CANON:NULL_DEREF",
        category=FindingCategory.RELIABILITY,
        title="Nullable paymentMethod dereference",
        description="Guard nullable paymentMethod before calling getProviderId().",
        file_path="src/main/java/com/acme/SubscriptionService.java",
        start_line=42,
        end_line=42,
        severity=Severity.HIGH,
        confidence=0.9,
        confidence_bucket=ConfidenceBucket.HIGH,
        evidence={"analyzer_evidence": {"symbol": "paymentMethod", "line": 42}},
        recommended_remediation="Add explicit null check.",
        risk_tier=RiskTier.LOW,
        detection_source="java_structural",
        fingerprint="c" * 64,
    )

    policy = AutonomyPolicyInput()
    for _ in range(2):
        await _persist_findings(
            session=sqlite_async_session,
            workspace_id=ws.id,
            repository_id=repo.id,
            scan_run_id=scan.id,
            findings=[finding],
            autonomy_policy=policy,
            sev_counts=Counter(),
            cat_counts=Counter(),
            band_counts=Counter(),
        )
    await sqlite_async_session.commit()

    occs = (
        await sqlite_async_session.execute(
            select(FindingOccurrence).where(FindingOccurrence.scan_run_id == scan.id)
        )
    ).scalars().all()
    assert len(occs) == 1
    assert occs[0].file_path == "src/main/java/com/acme/SubscriptionService.java"


@pytest.mark.asyncio
async def test_record_usage_idempotent_prevents_double_billing(sqlite_async_session) -> None:
    """AT-17 / ADR-016: Repeating a UsageRecord idempotency_key inserts only one row."""
    ws_id = uuid4()
    repo_id = uuid4()
    agent_run_id = uuid4()
    key = f"usage:scan:{uuid4()}:llm_in"

    for _ in range(2):
        await _record_usage_idempotent(
            sqlite_async_session,
            idempotency_key=key,
            workspace_id=ws_id,
            repository_id=repo_id,
            agent_run_id=agent_run_id,
            metric_type=UsageMetricType.LLM_INPUT_TOKENS.value,
            provider="gemini",
            model="gemini-2.5-flash",
            quantity=1250,
            estimated_cost_usd=Decimal("0.000188"),
        )
        await sqlite_async_session.flush()
    await sqlite_async_session.commit()

    rows = (
        await sqlite_async_session.execute(
            select(UsageRecord).where(UsageRecord.idempotency_key == key)
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].quantity == 1250

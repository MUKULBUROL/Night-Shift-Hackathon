"""Unit tests for shared schemas, password hashing, JWT sessions, and error envelopes."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from packages.domain.enums import (
    FindingCategory,
    RiskTier,
    Severity,
    VerificationCheckType,
    WorkspaceRole,
)
from packages.domain.errors import PolicyBlockedError, UnauthorizedError
from packages.domain.identity import (
    decode_session_token,
    hash_password,
    issue_session_token,
    verify_password,
)
from packages.domain.schemas import (
    NormalizedFinding,
    RemediationPlanBounds,
    RemediationPlanContract,
)
from tests.conftest import make_test_settings


def test_password_hash_and_verify() -> None:
    hashed = hash_password("correct-horse-battery-staple")
    assert hashed.startswith("scrypt$")
    assert verify_password("correct-horse-battery-staple", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("anything", None) is False


def test_session_jwt_issue_decode_and_reject_tamper() -> None:
    settings = make_test_settings()
    user_id = uuid4()
    ws_id = uuid4()
    token = issue_session_token(
        user_id=user_id,
        workspace_id=ws_id,
        role=WorkspaceRole.ADMIN,
        settings=settings,
    )
    decoded_user, decoded_ws, decoded_role = decode_session_token(token, settings)
    assert decoded_user == user_id
    assert decoded_ws == ws_id
    assert decoded_role == WorkspaceRole.ADMIN

    other_settings = make_test_settings(
        session_signing_key="different-signing-key-at-least-32-chars"
    )
    with pytest.raises(UnauthorizedError):
        decode_session_token(token, other_settings)


def test_remediation_plan_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        RemediationPlanContract(
            finding_ids=["f1"],
            source_commit_sha="a" * 40,
            policy_version=1,
            risk_tier=RiskTier.LOW,
            problem_statement="Null pointer in cancelSubscription",
            root_cause_hypothesis="paymentMethodId may be null",
            intended_behavior="Throw BusinessValidationException when null",
            allowed_paths=["src/main/java/Service.java"],
            edit_steps=["Add null guard"],
            expected_side_effects="Returns 400 instead of 500",
            required_checks=[VerificationCheckType.DIFF_POLICY, VerificationCheckType.BUILD],
            rollback_considerations="Revert commit",
            bounds=RemediationPlanBounds(),
            stop_conditions=["Needs schema change"],
            unexpected_extra_field="blocked",  # type: ignore[call-arg]
        )


def test_normalized_finding_rejects_inverted_lines() -> None:
    with pytest.raises(ValidationError):
        NormalizedFinding(
            rule_id="JAVA_NULL_DEREF",
            category=FindingCategory.RELIABILITY,
            title="Null dereference",
            description="Possible NPE",
            file_path="src/main/java/App.java",
            start_line=20,
            end_line=10,
            severity=Severity.HIGH,
            confidence=0.9,
            confidence_bucket="HIGH",
            recommended_remediation="Guard null value",
            risk_tier=RiskTier.LOW,
            detection_source="deterministic_ast",
        )


def test_policy_blocked_error_redacts_secrets() -> None:
    err = PolicyBlockedError(
        "Blocked due to key ghs_1234567890abcdef",
        details={"token": "ghp_1234567890abcdef"},
    )
    assert err.status_code == 422
    assert "ghs_" not in err.message
    assert err.details["token"] == "[REDACTED]"

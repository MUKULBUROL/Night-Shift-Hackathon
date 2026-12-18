"""Canonical domain enumerations aligned with DATABASE_SCHEMA.md and LLD.md."""

from enum import StrEnum


class WorkspaceRole(StrEnum):
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"
    VIEWER = "VIEWER"


class InstallationStatus(StrEnum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    REVOKED = "REVOKED"


class WebhookDeliveryStatus(StrEnum):
    PROCESSED = "PROCESSED"
    IGNORED = "IGNORED"
    REJECTED = "REJECTED"


class AutonomyMode(StrEnum):
    ANALYZE_ONLY = "ANALYZE_ONLY"
    MANUAL_APPROVAL = "MANUAL_APPROVAL"
    AUTO_LOW_RISK = "AUTO_LOW_RISK"


class ExclusionRuleType(StrEnum):
    PATH_GLOB = "PATH_GLOB"
    RULE_ID = "RULE_ID"


class ScanTriggerType(StrEnum):
    MANUAL = "MANUAL"
    SCHEDULED = "SCHEDULED"
    PR_WEBHOOK = "PR_WEBHOOK"


class FindingCategory(StrEnum):
    CODE_QUALITY = "CODE_QUALITY"
    RELIABILITY = "RELIABILITY"
    TESTING = "TESTING"


class Severity(StrEnum):
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ConfidenceBucket(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class RiskTier(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class FindingEligibility(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    EXCLUDED = "EXCLUDED"


class FindingStatus(StrEnum):
    OPEN = "OPEN"
    ACCEPTED = "ACCEPTED"
    EXCLUDED = "EXCLUDED"
    FIXED = "FIXED"
    FALSE_POSITIVE = "FALSE_POSITIVE"


class AgentRunStatus(StrEnum):
    QUEUED = "QUEUED"
    PREPARING = "PREPARING"
    CHECKING_OUT = "CHECKING_OUT"
    ANALYZING = "ANALYZING"
    PRIORITIZING = "PRIORITIZING"
    PLANNING = "PLANNING"
    EDITING = "EDITING"
    VERIFYING = "VERIFYING"
    RECOVERING = "RECOVERING"
    PUBLISHING = "PUBLISHING"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class VerificationStatus(StrEnum):
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    INCOMPLETE = "INCOMPLETE"


class VerificationCheckType(StrEnum):
    DIFF_POLICY = "DIFF_POLICY"
    SECRET_SCAN = "SECRET_SCAN"  # noqa: S105
    STATIC_ANALYSIS = "STATIC_ANALYSIS"
    TARGETED_TESTS = "TARGETED_TESTS"
    SUITE_TESTS = "SUITE_TESTS"
    BUILD = "BUILD"
    COVERAGE = "COVERAGE"
    PLAN_DRIFT = "PLAN_DRIFT"
    SONAR_QUALITY_GATE = "SONAR_QUALITY_GATE"


class VerificationCheckStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED_BUDGET = "SKIPPED_BUDGET"
    UNAVAILABLE = "UNAVAILABLE"


class PullRequestState(StrEnum):
    OPEN = "OPEN"
    MERGED = "MERGED"
    CLOSED = "CLOSED"


class ActorType(StrEnum):
    USER = "USER"
    AGENT = "AGENT"
    SYSTEM = "SYSTEM"
    WEBHOOK = "WEBHOOK"


class UsageMetricType(StrEnum):
    LLM_INPUT_TOKENS = "LLM_INPUT_TOKENS"
    LLM_OUTPUT_TOKENS = "LLM_OUTPUT_TOKENS"
    SANDBOX_SECONDS = "SANDBOX_SECONDS"

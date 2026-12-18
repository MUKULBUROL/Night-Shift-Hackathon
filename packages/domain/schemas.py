"""Shared Pydantic schemas for API responses, workflow contracts, and domain payloads."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from packages.domain.enums import (
    AutonomyMode,
    ConfidenceBucket,
    ExclusionRuleType,
    FindingCategory,
    FindingStatus,
    RiskTier,
    Severity,
    VerificationCheckType,
    WorkspaceRole,
)


class StrictSchema(BaseModel):
    """Base schema forbidding unknown fields for strict contract validation."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)


class ErrorDetail(StrictSchema):
    code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(StrictSchema):
    error: ErrorDetail
    request_id: str


class ApiResponse[T](BaseModel):
    model_config = ConfigDict(from_attributes=True)

    data: T
    request_id: str


class PaginationMeta(StrictSchema):
    cursor: str | None = None
    next_cursor: str | None = None
    limit: int = Field(default=25, ge=1, le=200)
    total_estimate: int = Field(default=0, ge=0)


class PaginatedResponse[T](BaseModel):
    model_config = ConfigDict(from_attributes=True)

    data: list[T]
    pagination: PaginationMeta
    request_id: str


class HealthResponse(StrictSchema):
    status: Literal["ok", "degraded"]
    service: str
    environment: str
    checks: dict[str, str]


class SessionCreateRequest(StrictSchema):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=255)


class SessionUserInfo(StrictSchema):
    user_id: UUID
    email: str
    display_name: str
    workspace_id: UUID
    workspace_name: str
    workspace_slug: str
    role: WorkspaceRole


class SessionTokenResponse(StrictSchema):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105
    expires_in_seconds: int
    user: SessionUserInfo


class WorkspaceOverview(StrictSchema):
    id: UUID
    name: str
    slug: str
    plan: str
    llm_consent_granted: bool
    kill_switch_active: bool
    role: WorkspaceRole
    created_at: datetime


class KillSwitchRequest(StrictSchema):
    active: bool
    reason: str | None = Field(default=None, max_length=500)


class AuditEventItem(StrictSchema):
    id: UUID
    workspace_id: UUID
    actor_type: str
    actor_id: str
    action: str
    target_type: str
    target_id: str
    request_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class EntryPointInfo(StrictSchema):
    """Structured architecture entry point discovered during repository reconnaissance."""

    kind: str = Field(min_length=1, max_length=64)
    symbol: str = Field(min_length=1, max_length=300)
    file_path: str = Field(min_length=1, max_length=500)


class RepoProfile(StrictSchema):
    """Structured read-only reconnaissance output defined by repository-onboarding."""

    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    default_branch: str
    primary_language: str
    frameworks: list[str] = Field(default_factory=list)
    build_system: str
    jdk_version: str | None = None
    directory_structure: list[str] = Field(default_factory=list)
    entry_points: list[str] = Field(default_factory=list)
    entry_point_details: list[EntryPointInfo] = Field(default_factory=list)
    dependency_manifests: list[str] = Field(default_factory=list)
    build_commands: list[str] = Field(default_factory=list)
    test_commands: list[str] = Field(default_factory=list)
    lint_configs: list[str] = Field(default_factory=list)
    ci_configs: list[str] = Field(default_factory=list)
    coverage_tool: str | None = None
    test_frameworks: list[str] = Field(default_factory=list)
    package_roots: list[str] = Field(default_factory=list)
    file_counts: dict[str, int] = Field(default_factory=dict)
    recommended_exclusions: list[str] = Field(default_factory=list)


class NormalizedFinding(StrictSchema):
    """Canonical finding payload emitted by deterministic and hybrid analyzers."""

    rule_id: str = Field(min_length=2, max_length=120)
    canonical_rule_id: str | None = Field(default=None, min_length=2, max_length=120)
    category: FindingCategory
    title: str = Field(min_length=3, max_length=255)
    description: str = Field(min_length=3, max_length=4000)
    file_path: str = Field(min_length=1, max_length=500)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    severity: Severity
    confidence: float = Field(ge=0.0, le=1.0)
    confidence_bucket: ConfidenceBucket
    evidence: dict[str, Any] = Field(default_factory=dict)
    recommended_remediation: str = Field(min_length=3, max_length=2000)
    risk_tier: RiskTier
    detection_source: str = Field(min_length=2, max_length=100)
    also_detected_by: list[str] = Field(default_factory=list)
    fingerprint: str | None = Field(default=None, min_length=64, max_length=64)

    @field_validator("end_line")
    @classmethod
    def _validate_line_range(cls, end_line: int | None, info: Any) -> int | None:
        start_line = info.data.get("start_line")
        if start_line is not None and end_line is not None and end_line < start_line:
            raise ValueError("end_line must be >= start_line")
        return end_line


class RemediationPlanBounds(StrictSchema):
    max_changed_files: int = Field(default=3, ge=1, le=10)
    max_diff_lines: int = Field(default=150, ge=1, le=500)
    max_execution_seconds: int = Field(default=300, ge=30, le=1800)
    max_recovery_retries: int = Field(default=2, ge=0, le=3)


class RemediationPlanContract(StrictSchema):
    """Strict RemediationPlan contract aligned with LLD §5."""

    plan_version: str = "1.0"
    finding_ids: list[str] = Field(min_length=1)
    source_commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    policy_version: int = Field(ge=1)
    risk_tier: RiskTier
    problem_statement: str = Field(min_length=5, max_length=2000)
    root_cause_hypothesis: str = Field(min_length=5, max_length=2000)
    intended_behavior: str = Field(min_length=5, max_length=2000)
    allowed_paths: list[str] = Field(min_length=1)
    prohibited_paths: list[str] = Field(default_factory=list)
    edit_steps: list[str] = Field(min_length=1)
    expected_side_effects: str = Field(min_length=1, max_length=1000)
    required_checks: list[VerificationCheckType] = Field(min_length=1)
    verification_commands: list[str] = Field(default_factory=list)
    rollback_considerations: str = Field(min_length=3, max_length=1000)
    bounds: RemediationPlanBounds
    stop_conditions: list[str] = Field(min_length=1)


# --- Milestone 2: GitHub Integration & Repository Connection Schemas ---


class GitHubInstallationCallbackRequest(StrictSchema):
    installation_id: int = Field(gt=0)
    setup_action: str | None = Field(default="install", max_length=32)
    state: str = Field(min_length=16, max_length=1024)


class GitHubInstallationItem(StrictSchema):
    id: UUID
    workspace_id: UUID
    installation_id: int
    account_login: str
    account_type: str
    status: str
    granted_permissions: dict[str, str] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class GitHubAvailableRepoItem(StrictSchema):
    github_repo_id: int
    owner: str
    name: str
    default_branch: str
    private: bool
    primary_language: str | None = None
    already_selected: bool = False


class RepositorySelectRequest(StrictSchema):
    installation_id: UUID
    github_repo_id: int = Field(gt=0)
    confirm_llm_data_consent: bool


class RepositoryItem(StrictSchema):
    id: UUID
    workspace_id: UUID
    installation_id: UUID
    github_repo_id: int
    owner: str
    name: str
    default_branch: str
    primary_language: str | None = None
    selected: bool
    onboarding_completed: bool
    head_commit_sha: str | None = None
    head_commit_message: str | None = None
    created_at: datetime
    updated_at: datetime


class RepositoryFileContent(StrictSchema):
    path: str
    commit_sha: str
    content: str
    size_bytes: int


class ExclusionRuleInput(StrictSchema):
    rule_type: ExclusionRuleType
    pattern: str = Field(min_length=1, max_length=300)
    reason: str | None = Field(default=None, max_length=500)
    enabled: bool = True


class ExclusionRuleItem(ExclusionRuleInput):
    id: UUID
    created_at: datetime


class AutonomyPolicyInput(StrictSchema):
    mode: AutonomyMode = AutonomyMode.AUTO_LOW_RISK
    allowed_categories: list[FindingCategory] = Field(
        default_factory=lambda: [
            FindingCategory.CODE_QUALITY,
            FindingCategory.RELIABILITY,
            FindingCategory.TESTING,
        ]
    )
    max_files_per_pr: int = Field(default=3, ge=1, le=10)
    max_diff_lines: int = Field(default=150, ge=10, le=500)
    max_retries: int = Field(default=2, ge=0, le=3)
    max_concurrent_runs: int = Field(default=1, ge=1, le=5)


class RepositorySettingsUpdateRequest(StrictSchema):
    version: int = Field(ge=1)
    scan_schedule_cron: str | None = Field(default=None, max_length=100)
    pr_trigger_enabled: bool = False
    manual_trigger_enabled: bool = True
    retention_days: int = Field(default=30, ge=1, le=365)
    autonomy_policy: AutonomyPolicyInput
    exclusion_rules: list[ExclusionRuleInput] = Field(default_factory=list)


class RepositorySettingsResponse(StrictSchema):
    repository_id: UUID
    onboarding_completed: bool
    scan_schedule_cron: str | None = None
    pr_trigger_enabled: bool
    manual_trigger_enabled: bool
    retention_days: int
    version: int
    autonomy_policy: AutonomyPolicyInput
    exclusion_rules: list[ExclusionRuleItem]
    updated_at: datetime


# --- Milestone 3: Repository Understanding & Reconnaissance Schemas ---


class RepositoryProfileGenerateRequest(StrictSchema):
    """Optional parameters for triggering read-only repository reconnaissance."""

    commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    branch: str | None = Field(default=None, min_length=1, max_length=255)
    force_refresh: bool = False
    apply_recommended_exclusions: bool = False


class RepositoryProfileResponse(StrictSchema):
    """Persisted repository reconnaissance profile metadata (zero raw source code)."""

    repository_id: UUID
    scan_run_id: UUID | None = None
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    scan_profile: str
    detected_at: datetime
    profile: RepoProfile


class ScanRunItem(StrictSchema):
    """Workspace-scoped scan run status and health summary record."""

    id: UUID
    workspace_id: UUID
    repository_id: UUID
    commit_sha: str
    base_commit_sha: str | None = None
    pr_number: int | None = None
    scan_profile: str
    exclusion_hash: str
    trigger_type: str
    status: str
    health_summary: dict[str, Any] | None = None
    artifact_ref: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


# --- Milestone 5: Issue Detection, Enrichment & Prioritization Schemas ---


class ScanCreateRequest(StrictSchema):
    """Request parameters to initiate an asynchronous repository analysis scan."""

    commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    branch: str | None = Field(default=None, min_length=1, max_length=255)
    scan_profile: str = Field(default="java_mvp_v1", min_length=3, max_length=64)
    force_refresh: bool = False


class ScanEnqueueResponse(StrictSchema):
    """Response returned when a scan run is durably accepted by the ARQ queue."""

    scan_id: UUID
    agent_run_id: UUID
    commit_sha: str
    trigger_type: str
    status: str


class ScanDetailResponse(ScanRunItem):
    """Enriched scan status view exposing analyzer outcomes, coverage, and enrichment."""

    summary_counts: dict[str, Any] = Field(default_factory=dict)
    analyzer_statuses: list[dict[str, Any]] = Field(default_factory=list)
    coverage_summary: dict[str, Any] | None = None
    enrichment_summary: dict[str, Any] | None = None


class FindingItem(StrictSchema):
    """Prioritized canonical finding exposed via scan & repository APIs."""

    id: UUID
    workspace_id: UUID
    repository_id: UUID
    fingerprint: str
    rule_id: str
    canonical_rule_id: str | None = None
    category: str
    title: str
    description: str
    file_path: str
    start_line: int | None = None
    end_line: int | None = None
    severity: str
    confidence: float
    confidence_bucket: str
    priority_score: float
    priority_band: str
    score_breakdown: dict[str, Any] = Field(default_factory=dict)
    risk_tier: str
    eligibility: str
    status: str
    detection_source: str | None = None
    also_detected_by: list[str] = Field(default_factory=list)
    analyzer_evidence: dict[str, Any] = Field(default_factory=dict)
    llm_enrichment: dict[str, Any] | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    updated_at: datetime


# --- Milestone 8: Finding Triage, Remediation, Verification & PR Delivery Schemas ---


class FindingPatchRequest(StrictSchema):
    status: FindingStatus


class FindingOccurrenceItem(StrictSchema):
    id: UUID
    scan_run_id: UUID
    file_path: str
    start_line: int | None = None
    end_line: int | None = None
    evidence_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class FindingDetailResponse(FindingItem):
    occurrences: list[FindingOccurrenceItem] = Field(default_factory=list)
    remediation_ids: list[UUID] = Field(default_factory=list)


class RemediationCreateRequest(StrictSchema):
    source_commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")


class RemediationEnqueueResponse(StrictSchema):
    remediation_id: UUID
    agent_run_id: UUID
    status: str


class VerificationCheckItem(StrictSchema):
    check_type: str
    command_label: str
    status: str
    exit_code: int | None = None
    duration_ms: int
    output_ref: str | None = None


class VerificationRunSummary(StrictSchema):
    id: UUID
    attempt_number: int
    status: str
    summary_json: dict[str, Any] = Field(default_factory=dict)
    checks: list[VerificationCheckItem] = Field(default_factory=list)
    started_at: datetime
    finished_at: datetime | None = None


class PullRequestSummary(StrictSchema):
    id: UUID
    github_pr_number: int
    url: str
    branch_name: str
    base_branch: str
    base_sha: str
    head_sha: str
    state: str
    merged_at: datetime | None = None
    closed_at: datetime | None = None


class RemediationDetailResponse(StrictSchema):
    id: UUID
    workspace_id: UUID
    agent_run_id: UUID
    repository_id: UUID
    finding_id: UUID
    status: str
    source_sha: str
    branch_name: str | None = None
    patch_hash: str | None = None
    retry_count: int
    max_retries: int
    plan: dict[str, Any] | None = None
    policy_approved: bool | None = None
    verification: VerificationRunSummary | None = None
    pull_request: PullRequestSummary | None = None
    created_at: datetime
    updated_at: datetime


class AgentRunItem(StrictSchema):
    id: UUID
    workspace_id: UUID
    repository_id: UUID
    scan_run_id: UUID | None = None
    status: str
    current_step_label: str | None = None
    omega_thread_id: str | None = None
    omega_run_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class AgentRunApproveRequest(StrictSchema):
    approved: bool = True
    note: str | None = Field(default=None, max_length=500)


class AgentRunActionResponse(StrictSchema):
    agent_run_id: UUID
    status: str
    omega_run_id: str | None = None
    remediation_id: UUID | None = None




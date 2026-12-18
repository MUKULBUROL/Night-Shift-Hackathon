export type WorkspaceRole = "ADMIN" | "MEMBER" | "VIEWER";

export interface SessionUserInfo {
  user_id: string;
  email: string;
  display_name: string;
  workspace_id: string;
  workspace_name: string;
  workspace_slug: string;
  role: WorkspaceRole;
}

export interface WorkspaceOverview {
  id: string;
  name: string;
  slug: string;
  plan: string;
  llm_consent_granted: boolean;
  kill_switch_active: boolean;
  role: WorkspaceRole;
  created_at: string;
}

export interface RepositoryItem {
  id: string;
  workspace_id: string;
  installation_id: string;
  github_repo_id: number;
  owner: string;
  name: string;
  default_branch: string;
  primary_language: string | null;
  selected: boolean;
  onboarding_completed: boolean;
  head_commit_sha: string | null;
  head_commit_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScanRunItem {
  id: string;
  workspace_id: string;
  repository_id: string;
  commit_sha: string;
  base_commit_sha: string | null;
  pr_number: number | null;
  scan_profile: string;
  exclusion_hash: string;
  trigger_type: string;
  status: string;
  health_summary: Record<string, unknown> | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface FindingItem {
  id: string;
  workspace_id: string;
  repository_id: string;
  fingerprint: string;
  rule_id: string;
  canonical_rule_id: string | null;
  category: string;
  title: string;
  description: string;
  file_path: string;
  start_line: number | null;
  end_line: number | null;
  severity: string;
  confidence: number;
  confidence_bucket: string;
  priority_score: number;
  priority_band: string;
  score_breakdown: Record<string, unknown>;
  risk_tier: string;
  eligibility: string;
  status: string;
  detection_source: string | null;
  also_detected_by: string[];
  analyzer_evidence: Record<string, unknown>;
  llm_enrichment: Record<string, unknown> | null;
  first_seen_at: string;
  last_seen_at: string;
  updated_at: string;
}

export interface FindingDetailResponse extends FindingItem {
  occurrences: Array<{
    id: string;
    scan_run_id: string;
    file_path: string;
    start_line: number | null;
    end_line: number | null;
    evidence_json: Record<string, unknown>;
    created_at: string;
  }>;
  remediation_ids: string[];
}

export interface AgentRunItem {
  id: string;
  workspace_id: string;
  repository_id: string;
  scan_run_id: string | null;
  status: string;
  current_step_label: string | null;
  omega_thread_id: string | null;
  omega_run_id: string | null;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface VerificationCheckItem {
  check_type: string;
  command_label: string;
  status: string;
  exit_code: number | null;
  duration_ms: number;
  output_ref: string | null;
}

export interface RemediationDetailResponse {
  id: string;
  workspace_id: string;
  agent_run_id: string;
  repository_id: string;
  finding_id: string;
  status: string;
  source_sha: string;
  branch_name: string | null;
  patch_hash: string | null;
  retry_count: number;
  max_retries: number;
  plan: Record<string, unknown> | null;
  policy_approved: boolean | null;
  verification: {
    id: string;
    attempt_number: number;
    status: string;
    summary_json: Record<string, unknown>;
    checks: VerificationCheckItem[];
    started_at: string;
    finished_at: string | null;
  } | null;
  pull_request: {
    id: string;
    github_pr_number: number;
    url: string;
    branch_name: string;
    base_branch: string;
    base_sha: string;
    head_sha: string;
    state: string;
    merged_at: string | null;
    closed_at: string | null;
  } | null;
  created_at: string;
  updated_at: string;
}

export interface RepositorySettingsResponse {
  repository_id: string;
  onboarding_completed: boolean;
  scan_schedule_cron: string | null;
  pr_trigger_enabled: boolean;
  manual_trigger_enabled: boolean;
  retention_days: number;
  version: number;
  autonomy_policy: {
    mode: "ANALYZE_ONLY" | "MANUAL_APPROVAL" | "AUTO_LOW_RISK";
    allowed_categories: string[];
    max_files_per_pr: number;
    max_diff_lines: number;
    max_retries: number;
    max_concurrent_runs: number;
  };
  exclusion_rules: Array<{
    id: string;
    rule_type: "PATH_GLOB" | "RULE_ID";
    pattern: string;
    reason: string | null;
    enabled: boolean;
    created_at: string;
  }>;
  updated_at: string;
}

export interface AuditEventItem {
  id: string;
  workspace_id: string;
  actor_type: string;
  actor_id: string;
  action: string;
  target_type: string;
  target_id: string;
  request_id: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface MorningReportData {
  workspace_id: string;
  window_hours: number;
  generated_at: string;
  scans_completed: number;
  scans_failed: number;
  findings_open: number;
  findings_fixed: number;
  remediations_completed: number;
  remediations_needs_review: number;
  remediations_failed: number;
  prs_awaiting_review: Array<{
    github_pr_number: number;
    url: string;
    branch_name: string;
    state: string;
    remediation_id: string;
  }>;
  markdown_summary: string;
}

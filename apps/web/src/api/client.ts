import type {
  AgentRunItem,
  AuditEventItem,
  FindingDetailResponse,
  FindingItem,
  MorningReportData,
  RemediationDetailResponse,
  RepositoryItem,
  RepositorySettingsResponse,
  ScanRunItem,
  SessionUserInfo,
  WorkspaceOverview,
} from "../types/api";

export class ApiClientError extends Error {
  code: string;
  status: number;

  constructor(message: string, code = "INTERNAL_ERROR", status = 500) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

const TOKEN_STORAGE_KEY = "caretaker_access_token";

export function getStoredToken(): string | null {
  return window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
}

export function setStoredToken(token: string | null): void {
  if (token) {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
  } else {
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  }
}

export function sanitizeApiPath(rawPath: string): string {
  if (!rawPath.startsWith("/") || rawPath.startsWith("//") || rawPath.includes("://")) {
    throw new ApiClientError("Invalid API path.", "VALIDATION_ERROR", 400);
  }
  const pathname = rawPath.split("?", 1)[0];
  if (pathname.split("/").some((seg) => seg === "..")) {
    throw new ApiClientError("Path traversal is not allowed in API path.", "VALIDATION_ERROR", 400);
  }
  return rawPath;
}

async function apiRequest<T>(
  path: string,
  options: RequestInit & { idempotencyKey?: string } = {}
): Promise<T> {
  const safePath = sanitizeApiPath(path);
  const headers = new Headers(options.headers);
  headers.set("Content-Type", "application/json");
  const token = getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (options.idempotencyKey) {
    headers.set("Idempotency-Key", options.idempotencyKey);
  }

  const targetUrl = new URL(`/api/v1${safePath}`, window.location.origin);
  if (targetUrl.origin !== window.location.origin || !targetUrl.pathname.startsWith("/api/v1/")) {
    throw new ApiClientError("Disallowed API request target.", "VALIDATION_ERROR", 400);
  }

  const res = await fetch(targetUrl.toString(), {
    ...options,
    headers,
    credentials: "include",
  });

  const payload = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = payload?.error;
    throw new ApiClientError(
      err?.message || `Request failed with status ${res.status}`,
      err?.code || "HTTP_ERROR",
      res.status
    );
  }
  return (payload?.data ?? payload) as T;
}

export const api = {
  signIn(email: string, password: string) {
    return apiRequest<{ access_token: string; user: SessionUserInfo }>("/auth/session", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
  },
  getSession() {
    return apiRequest<SessionUserInfo>("/auth/session");
  },
  signOut() {
    return apiRequest<{ signed_out: boolean }>("/auth/session", { method: "DELETE" });
  },
  getWorkspace(workspaceId: string) {
    return apiRequest<WorkspaceOverview>(`/workspaces/${workspaceId}`);
  },
  toggleKillSwitch(workspaceId: string, active: boolean, reason?: string) {
    return apiRequest<WorkspaceOverview>(`/workspaces/${workspaceId}/kill-switch`, {
      method: "POST",
      body: JSON.stringify({ active, reason }),
    });
  },
  getMorningReport(workspaceId: string, windowHours = 24) {
    return apiRequest<MorningReportData>(
      `/workspaces/${workspaceId}/morning-report?window_hours=${windowHours}`
    );
  },
  listRepositories() {
    return apiRequest<RepositoryItem[]>("/repositories");
  },
  selectRepository(installationId: string, githubRepoId: number, consent: boolean) {
    return apiRequest<RepositoryItem>("/repositories", {
      method: "POST",
      body: JSON.stringify({
        installation_id: installationId,
        github_repo_id: githubRepoId,
        confirm_llm_data_consent: consent,
      }),
    });
  },
  getRepositorySettings(repoId: string) {
    return apiRequest<RepositorySettingsResponse>(`/repositories/${repoId}/settings`);
  },
  updateRepositorySettings(
    repoId: string,
    payload: {
      version: number;
      scan_schedule_cron: string | null;
      pr_trigger_enabled: boolean;
      manual_trigger_enabled: boolean;
      retention_days: number;
      autonomy_policy: RepositorySettingsResponse["autonomy_policy"];
      exclusion_rules: Array<{
        rule_type: "PATH_GLOB" | "RULE_ID";
        pattern: string;
        reason?: string | null;
        enabled: boolean;
      }>;
    }
  ) {
    return apiRequest<RepositorySettingsResponse>(`/repositories/${repoId}/settings`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },
  triggerProfile(repoId: string) {
    return apiRequest<Record<string, unknown>>(`/repositories/${repoId}/profile`, {
      method: "POST",
      body: JSON.stringify({ apply_recommended_exclusions: true }),
    });
  },
  listRepositoryScans(repoId: string) {
    return apiRequest<ScanRunItem[]>(`/repositories/${repoId}/scans?limit=20`);
  },
  triggerScan(repoId: string, idempotencyKey?: string) {
    return apiRequest<{ scan_id: string; agent_run_id: string; status: string }>(
      `/repositories/${repoId}/scans`,
      {
        method: "POST",
        body: JSON.stringify({ scan_profile: "java_mvp_v1" }),
        idempotencyKey,
      }
    );
  },
  listRepositoryFindings(repoId: string, params = "") {
    return apiRequest<FindingItem[]>(`/repositories/${repoId}/findings${params}`);
  },
  getFinding(findingId: string) {
    return apiRequest<FindingDetailResponse>(`/findings/${findingId}`);
  },
  updateFindingStatus(findingId: string, status: string) {
    return apiRequest<FindingDetailResponse>(`/findings/${findingId}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    });
  },
  requestRemediation(findingId: string, idempotencyKey?: string) {
    return apiRequest<{ remediation_id: string; agent_run_id: string; status: string }>(
      `/findings/${findingId}/remediations`,
      {
        method: "POST",
        body: JSON.stringify({}),
        idempotencyKey,
      }
    );
  },
  getRemediation(remediationId: string) {
    return apiRequest<RemediationDetailResponse>(`/remediations/${remediationId}`);
  },
  listAgentRuns() {
    return apiRequest<AgentRunItem[]>("/agent-runs?limit=50");
  },
  cancelAgentRun(agentRunId: string) {
    return apiRequest<{ agent_run_id: string; status: string }>(
      `/agent-runs/${agentRunId}/cancel`,
      { method: "POST" }
    );
  },
  approveAgentRun(agentRunId: string, approved: boolean, note?: string) {
    return apiRequest<{ agent_run_id: string; status: string }>(
      `/agent-runs/${agentRunId}/approve`,
      {
        method: "POST",
        body: JSON.stringify({ approved, note }),
      }
    );
  },
  listAuditEvents(action?: string) {
    const q = action ? `?action=${encodeURIComponent(action)}` : "";
    return apiRequest<AuditEventItem[]>(`/audit-events${q}`);
  },
};

import { useEffect, useState } from "react";
import { api, ApiClientError } from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import type { AgentRunItem, SessionUserInfo } from "../types/api";

const STEP_LABELS: Record<string, string> = {
  QUEUED: "Queued",
  PREPARING: "Preparing environment",
  CHECKING_OUT: "Fetching pinned commit",
  ANALYZING: "Analyzing codebase",
  PRIORITIZING: "Prioritizing & gating",
  PLANNING: "Planning bounded fix",
  EDITING: "Applying changes in Tirion sandbox",
  VERIFYING: "Running deterministic verification",
  RECOVERING: "Recovering within bounded retries",
  PUBLISHING: "Publishing Pull Request",
  NEEDS_REVIEW: "Awaiting HITL approval",
  COMPLETED: "Completed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
};

interface RunsPageProps {
  user: SessionUserInfo;
}

export function RunsPage({ user }: RunsPageProps) {
  const [runs, setRuns] = useState<AgentRunItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  async function loadRuns() {
    setLoading(true);
    setError(null);
    try {
      setRuns(await api.listAgentRuns());
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load agent runs.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadRuns();
  }, []);

  async function handleCancel(runId: string) {
    setError(null);
    try {
      await api.cancelAgentRun(runId);
      setMsg(`Cancelled agent run ${runId}.`);
      await loadRuns();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Cancel failed.");
    }
  }

  async function handleApprove(runId: string, approved: boolean) {
    setError(null);
    try {
      await api.approveAgentRun(
        runId,
        approved,
        approved ? "Approved via dashboard" : "Dismissed via dashboard"
      );
      setMsg(approved ? `Approved run ${runId} for execution.` : `Dismissed run ${runId}.`);
      await loadRuns();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Approval action failed.");
    }
  }

  return (
    <section>
      <div className="page-header">
        <div>
          <h1 className="page-title">Live Omega Agent Run Timeline</h1>
          <p className="muted" style={{ margin: 0 }}>
            Durable Omega thread/run correlation, pull-the-plug recovery, and HITL interrupts.
          </p>
        </div>
        <button type="button" className="btn" onClick={loadRuns} disabled={loading}>
          Refresh Timeline
        </button>
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {msg && (
        <div className="banner banner-ok" role="status">
          {msg}
        </div>
      )}

      <div className="card table-wrap" aria-live="polite">
        {loading && runs.length === 0 ? (
          <p className="muted">Loading Omega agent runs...</p>
        ) : runs.length === 0 ? (
          <p className="muted">No agent runs recorded yet.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Run ID</th>
                <th>Stage & Status</th>
                <th>Omega Correlation</th>
                <th>Error / Note</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => {
                const isTerminal = ["COMPLETED", "FAILED", "CANCELLED"].includes(run.status);
                return (
                  <tr key={run.id}>
                    <td className="mono">{run.id}</td>
                    <td>
                      <StatusBadge status={run.status} />
                      <div className="muted">
                        {STEP_LABELS[run.status] || run.current_step_label || run.status}
                      </div>
                    </td>
                    <td className="mono">
                      <div>thread: {run.omega_thread_id || "—"}</div>
                      <div>run: {run.omega_run_id || "—"}</div>
                    </td>
                    <td className="muted">{run.error_message || "—"}</td>
                    <td>
                      <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }}>
                        {run.status === "NEEDS_REVIEW" && user.role === "ADMIN" && (
                          <>
                            <button
                              type="button"
                              className="btn btn-primary"
                              onClick={() => handleApprove(run.id, true)}
                            >
                              Approve
                            </button>
                            <button
                              type="button"
                              className="btn"
                              onClick={() => handleApprove(run.id, false)}
                            >
                              Dismiss
                            </button>
                          </>
                        )}
                        {!isTerminal && (
                          <button
                            type="button"
                            className="btn btn-danger"
                            onClick={() => handleCancel(run.id)}
                          >
                            Cancel Run
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

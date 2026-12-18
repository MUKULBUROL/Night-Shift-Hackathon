import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, ApiClientError } from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import type { RemediationDetailResponse } from "../types/api";

export function RemediationDetailPage() {
  const { remediationId } = useParams<{ remediationId: string }>();
  const [detail, setDetail] = useState<RemediationDetailResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!remediationId) return;
    setLoading(true);
    setError(null);
    api
      .getRemediation(remediationId)
      .then(setDetail)
      .catch((err) =>
        setError(err instanceof ApiClientError ? err.message : "Failed to load remediation.")
      )
      .finally(() => setLoading(false));
  }, [remediationId]);

  if (loading) {
    return <p className="muted">Loading remediation and deterministic verification evidence...</p>;
  }
  if (error) {
    return (
      <div className="banner banner-error" role="alert">
        {error}
      </div>
    );
  }
  if (!detail) {
    return <p className="muted">Remediation not found.</p>;
  }

  return (
    <section>
      <div className="page-header">
        <div>
          <h1 className="page-title">Remediation & SonarQube Evidence</h1>
          <div className="mono muted">
            Remediation: {detail.id} · Source SHA: {detail.source_sha}
          </div>
        </div>
        <StatusBadge status={detail.status} />
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Remediation Plan Summary</h2>
        <p className="muted">
          Policy Approved:{" "}
          <strong>{detail.policy_approved === null ? "Pending" : String(detail.policy_approved)}</strong>{" "}
          · Retries used: {detail.retry_count} / {detail.max_retries}
        </p>
        {detail.plan ? (
          <pre
            className="mono"
            style={{ background: "var(--surface-alt)", padding: "0.75rem", borderRadius: "6px" }}
          >
            {JSON.stringify(detail.plan, null, 2)}
          </pre>
        ) : (
          <p className="muted">Plan not yet persisted.</p>
        )}
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Deterministic Verification & SonarQube Gate</h2>
        {!detail.verification ? (
          <p className="muted">Verification has not run yet.</p>
        ) : (
          <>
            <p>
              Attempt #{detail.verification.attempt_number} · Overall:{" "}
              <StatusBadge status={detail.verification.status} />
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Check Type</th>
                    <th>Command / Scope</th>
                    <th>Status</th>
                    <th>Exit Code</th>
                    <th>Duration (ms)</th>
                    <th>Summary</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.verification.checks.map((chk, idx) => (
                    <tr key={`${chk.check_type}-${idx}`}>
                      <td className="mono">{chk.check_type}</td>
                      <td className="mono">{chk.command_label}</td>
                      <td>
                        <StatusBadge status={chk.status} />
                      </td>
                      <td className="mono">{chk.exit_code ?? "n/a"}</td>
                      <td className="mono">{chk.duration_ms}</td>
                      <td className="muted">{chk.output_ref || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>GitHub Pull Request (Human Merge Required)</h2>
        {!detail.pull_request ? (
          <p className="muted">
            No PR published yet. Pull Requests are opened strictly after deterministic verification
            and SonarQube Quality Gate pass.
          </p>
        ) : (
          <div>
            <p>
              <strong>PR #{detail.pull_request.github_pr_number}</strong> ·{" "}
              <StatusBadge status={detail.pull_request.state} />
            </p>
            <p className="mono">
              Branch: {detail.pull_request.branch_name} → {detail.pull_request.base_branch}
            </p>
            <a
              href={detail.pull_request.url}
              target="_blank"
              rel="noreferrer"
              className="btn btn-primary"
              style={{ textDecoration: "none" }}
            >
              Inspect Pull Request on GitHub
            </a>
          </div>
        )}
      </div>
    </section>
  );
}

import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiClientError } from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import type { FindingDetailResponse, FindingItem, RepositoryItem } from "../types/api";

interface FindingsPageProps {
  selectedRepo: RepositoryItem | null;
}

export function FindingsPage({ selectedRepo }: FindingsPageProps) {
  const navigate = useNavigate();
  const [findings, setFindings] = useState<FindingItem[]>([]);
  const [category, setCategory] = useState("");
  const [severity, setSeverity] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeDetail, setActiveDetail] = useState<FindingDetailResponse | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);

  async function loadFindings() {
    if (!selectedRepo) return;
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams();
      if (category) qs.set("category", category);
      if (severity) qs.set("severity", severity);
      if (statusFilter) qs.set("status", statusFilter);
      qs.set("limit", "50");
      const rows = await api.listRepositoryFindings(selectedRepo.id, `?${qs.toString()}`);
      setFindings(rows);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load findings.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadFindings();
  }, [selectedRepo?.id, category, severity, statusFilter]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setActiveDetail(null);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  async function openDetail(findingId: string) {
    setActionMsg(null);
    try {
      const detail = await api.getFinding(findingId);
      setActiveDetail(detail);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Could not load finding details.");
    }
  }

  async function handleStatusUpdate(findingId: string, nextStatus: string) {
    setError(null);
    try {
      const updated = await api.updateFindingStatus(findingId, nextStatus);
      setActiveDetail(updated);
      setActionMsg(`Finding updated to ${nextStatus}.`);
      await loadFindings();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Could not update finding status.");
    }
  }

  async function handleRequestRemediation(findingId: string) {
    setError(null);
    try {
      const res = await api.requestRemediation(findingId, `rem-${findingId}-${Date.now()}`);
      setActionMsg(`Remediation ${res.remediation_id} queued (${res.status}).`);
      navigate(`/remediations/${res.remediation_id}`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Remediation blocked or failed.");
    }
  }

  if (!selectedRepo) {
    return (
      <section className="card">
        <h1 className="page-title">Findings & Triage</h1>
        <p className="muted">Select or onboard a repository first.</p>
      </section>
    );
  }

  const filtered = findings.filter((f) => {
    if (!search.trim()) return true;
    const q = search.trim().toLowerCase();
    return (
      f.title.toLowerCase().includes(q) ||
      f.file_path.toLowerCase().includes(q) ||
      f.rule_id.toLowerCase().includes(q)
    );
  });

  return (
    <section>
      <div className="page-header">
        <div>
          <h1 className="page-title">Findings & Prioritization</h1>
          <p className="muted" style={{ margin: 0 }}>
            Deterministic ranking across Java analyzers and SonarQube Cloud issues.
          </p>
        </div>
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {actionMsg && (
        <div className="banner banner-ok" role="status">
          {actionMsg}
        </div>
      )}

      <div className="card" style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
        <div>
          <label htmlFor="f-search">Search</label>
          <input
            id="f-search"
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Title, rule, path..."
          />
        </div>
        <div>
          <label htmlFor="f-cat">Category</label>
          <select id="f-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="">All Categories</option>
            <option value="RELIABILITY">RELIABILITY</option>
            <option value="CODE_QUALITY">CODE_QUALITY</option>
            <option value="TESTING">TESTING</option>
          </select>
        </div>
        <div>
          <label htmlFor="f-sev">Severity</label>
          <select id="f-sev" value={severity} onChange={(e) => setSeverity(e.target.value)}>
            <option value="">All Severities</option>
            <option value="CRITICAL">CRITICAL</option>
            <option value="HIGH">HIGH</option>
            <option value="MEDIUM">MEDIUM</option>
            <option value="LOW">LOW</option>
          </select>
        </div>
        <div>
          <label htmlFor="f-status">Status</label>
          <select
            id="f-status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All Statuses</option>
            <option value="OPEN">OPEN</option>
            <option value="ACCEPTED">ACCEPTED</option>
            <option value="EXCLUDED">EXCLUDED</option>
            <option value="FIXED">FIXED</option>
            <option value="FALSE_POSITIVE">FALSE_POSITIVE</option>
          </select>
        </div>
      </div>

      <div className="card table-wrap">
        {loading ? (
          <p className="muted">Loading findings...</p>
        ) : filtered.length === 0 ? (
          <p className="muted">
            {findings.length === 0
              ? "Clean baseline: 0 findings recorded for this repository."
              : "No findings match current filters."}
          </p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Title & Rule</th>
                <th>Category</th>
                <th>Severity</th>
                <th>Confidence</th>
                <th>Score</th>
                <th>Eligibility</th>
                <th>Status</th>
                <th>Location</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((f) => (
                <tr key={f.id}>
                  <td>
                    <button
                      type="button"
                      className="btn"
                      style={{ border: "none", padding: 0, textAlign: "left" }}
                      onClick={() => openDetail(f.id)}
                    >
                      {f.title}
                    </button>
                    <div className="mono muted">{f.rule_id}</div>
                  </td>
                  <td>{f.category}</td>
                  <td>
                    <StatusBadge status={f.severity} />
                  </td>
                  <td>{f.confidence_bucket}</td>
                  <td className="mono">{f.priority_score.toFixed(1)}</td>
                  <td>
                    <StatusBadge status={f.eligibility} />
                  </td>
                  <td>
                    <StatusBadge status={f.status} />
                  </td>
                  <td className="mono">
                    {f.file_path}
                    {f.start_line ? `:${f.start_line}` : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {activeDetail && (
        <div
          className="drawer-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Finding Details"
        >
          <button
            type="button"
            aria-label="Close finding details drawer"
            onClick={() => setActiveDetail(null)}
            style={{
              position: "fixed",
              inset: 0,
              background: "transparent",
              border: "none",
              cursor: "default",
              padding: 0,
            }}
          />
          <div className="drawer-panel" style={{ position: "relative", zIndex: 1 }}>
            <div className="page-header">
              <div>
                <h2 style={{ margin: 0 }}>{activeDetail.title}</h2>
                <div className="mono muted">{activeDetail.rule_id}</div>
              </div>
              <button type="button" className="btn" onClick={() => setActiveDetail(null)}>
                Close (Esc)
              </button>
            </div>

            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "1rem" }}>
              <StatusBadge status={activeDetail.severity} />
              <StatusBadge status={activeDetail.eligibility} />
              <StatusBadge status={activeDetail.status} />
            </div>

            <p>{activeDetail.description}</p>
            <p className="mono">
              {activeDetail.file_path}
              {activeDetail.start_line ? `:${activeDetail.start_line}` : ""}
            </p>

            <h3>Priority Score Breakdown ({activeDetail.priority_score.toFixed(1)} / 100)</h3>
            <pre
              className="mono"
              style={{ background: "var(--surface-alt)", padding: "0.75rem", borderRadius: "6px" }}
            >
              {JSON.stringify(activeDetail.score_breakdown, null, 2)}
            </pre>

            {activeDetail.remediation_ids.length > 0 && (
              <div style={{ marginBottom: "1rem" }}>
                <h3>Remediations</h3>
                {activeDetail.remediation_ids.map((rid) => (
                  <div key={rid}>
                    <Link to={`/remediations/${rid}`} className="mono">
                      View Remediation {rid}
                    </Link>
                  </div>
                ))}
              </div>
            )}

            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginTop: "1.25rem" }}>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => handleRequestRemediation(activeDetail.id)}
              >
                Request Remediation
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => handleStatusUpdate(activeDetail.id, "ACCEPTED")}
              >
                Acknowledge
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => handleStatusUpdate(activeDetail.id, "EXCLUDED")}
              >
                Exclude
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => handleStatusUpdate(activeDetail.id, "FALSE_POSITIVE")}
              >
                False Positive
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

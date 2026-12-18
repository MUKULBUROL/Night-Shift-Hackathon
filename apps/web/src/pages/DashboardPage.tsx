import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiClientError } from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import type {
  FindingItem,
  MorningReportData,
  RepositoryItem,
  ScanRunItem,
  SessionUserInfo,
} from "../types/api";

interface DashboardPageProps {
  user: SessionUserInfo;
  selectedRepo: RepositoryItem | null;
}

export function DashboardPage({ user, selectedRepo }: DashboardPageProps) {
  const [scans, setScans] = useState<ScanRunItem[]>([]);
  const [findings, setFindings] = useState<FindingItem[]>([]);
  const [report, setReport] = useState<MorningReportData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [scanMsg, setScanMsg] = useState<string | null>(null);

  async function loadDashboard() {
    if (!selectedRepo) return;
    setLoading(true);
    setError(null);
    try {
      const [scanRows, findingRows, morning] = await Promise.all([
        api.listRepositoryScans(selectedRepo.id),
        api.listRepositoryFindings(selectedRepo.id, "?limit=10"),
        api.getMorningReport(user.workspace_id),
      ]);
      setScans(scanRows);
      setFindings(findingRows);
      setReport(morning);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load dashboard.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadDashboard();
  }, [selectedRepo?.id, user.workspace_id]);

  async function handleTriggerScan() {
    if (!selectedRepo) return;
    setScanMsg(null);
    setError(null);
    try {
      const res = await api.triggerScan(selectedRepo.id, `manual-${selectedRepo.id}-${Date.now()}`);
      setScanMsg(`Scan ${res.scan_id} queued (${res.status}).`);
      await loadDashboard();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Could not trigger manual scan.");
    }
  }

  if (!selectedRepo) {
    return (
      <section className="card">
        <h1 className="page-title">Workspace Health Overview</h1>
        <p className="muted">
          No repositories are onboarded yet. Complete the 4-step Guided Onboarding Wizard to
          connect a repository.
        </p>
        <Link to="/onboarding" className="btn btn-primary" style={{ textDecoration: "none" }}>
          Start Onboarding Wizard
        </Link>
      </section>
    );
  }

  const latestScan = scans[0] ?? null;
  const openCount = findings.filter((f) => f.status === "OPEN").length;
  const eligibleTop = findings.filter((f) => f.eligibility === "ELIGIBLE").slice(0, 5);

  return (
    <section>
      <div className="page-header">
        <div>
          <h1 className="page-title">
            {selectedRepo.owner}/{selectedRepo.name}
          </h1>
          <div className="muted">
            Default branch: <span className="mono">{selectedRepo.default_branch}</span> · Language:{" "}
            {selectedRepo.primary_language || "Java"} · Last SHA:{" "}
            <span className="mono">{latestScan?.commit_sha.slice(0, 8) || "None"}</span>
          </div>
        </div>
        <button
          type="button"
          className="btn btn-primary"
          onClick={handleTriggerScan}
          disabled={loading}
        >
          Run Manual Scan
        </button>
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {scanMsg && (
        <div className="banner banner-ok" role="status">
          {scanMsg}
        </div>
      )}

      {!latestScan && !loading && (
        <div className="banner banner-warn">
          No scan runs recorded yet. Click <strong>Run Manual Scan</strong> to establish a
          deterministic baseline.
        </div>
      )}

      {latestScan?.status === "PARTIAL" && (
        <div className="banner banner-warn">
          Latest scan completed with <strong>PARTIAL</strong> status (some optional enrichment or
          coverage metrics were unavailable).
        </div>
      )}

      <div className="grid-kpis">
        <div className="card">
          <div className="muted">Latest Scan Status</div>
          <div className="kpi-value">
            {latestScan ? <StatusBadge status={latestScan.status} /> : "NONE"}
          </div>
          <div className="muted">
            {latestScan ? `Profile: ${latestScan.scan_profile}` : "Awaiting baseline scan"}
          </div>
        </div>

        <div className="card">
          <div className="muted">Open Findings (Top Page)</div>
          <div className="kpi-value">{openCount}</div>
          <div className="muted">
            {report ? `${report.findings_fixed} total fixed` : "Deterministic rank"}
          </div>
        </div>

        <div className="card">
          <div className="muted">Night Shift PRs Ready</div>
          <div className="kpi-value">{report ? report.remediations_completed : 0}</div>
          <div className="muted">
            {report ? `${report.remediations_needs_review} awaiting HITL review` : "—"}
          </div>
        </div>

        <div className="card">
          <div className="muted">Health Calibration</div>
          <div className="kpi-value">Calibrating</div>
          <div className="muted">Exact indicator counts shown before composite scoring</div>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: "1.05rem" }}>Top Recommended Actions</h2>
        {loading ? (
          <p className="muted">Loading prioritized findings...</p>
        ) : eligibleTop.length === 0 ? (
          <p className="muted">
            No auto-eligible open findings on the current baseline. Inspect{" "}
            <Link to="/findings">all findings</Link> for `NEEDS_REVIEW` or manual items.
          </p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Finding</th>
                  <th>Severity</th>
                  <th>Priority</th>
                  <th>Risk</th>
                  <th>Location</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {eligibleTop.map((f) => (
                  <tr key={f.id}>
                    <td>
                      <strong>{f.title}</strong>
                      <div className="mono muted">{f.rule_id}</div>
                    </td>
                    <td>
                      <StatusBadge status={f.severity} />
                    </td>
                    <td className="mono">{f.priority_score.toFixed(1)}</td>
                    <td>{f.risk_tier}</td>
                    <td className="mono">
                      {f.file_path}
                      {f.start_line ? `:${f.start_line}` : ""}
                    </td>
                    <td>
                      <Link to="/findings" className="btn" style={{ textDecoration: "none" }}>
                        Inspect
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {report && (
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: "1.05rem" }}>Morning Report (Last 24h)</h2>
          <pre
            className="mono"
            style={{
              whiteSpace: "pre-wrap",
              background: "var(--surface-alt)",
              padding: "0.75rem",
              borderRadius: "6px",
              margin: 0,
            }}
          >
            {report.markdown_summary}
          </pre>
        </div>
      )}
    </section>
  );
}

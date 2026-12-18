import { useEffect, useState, type FormEvent } from "react";
import { api, ApiClientError } from "../api/client";
import type {
  AuditEventItem,
  RepositoryItem,
  RepositorySettingsResponse,
  SessionUserInfo,
} from "../types/api";

interface SettingsAndAuditPageProps {
  user: SessionUserInfo;
  selectedRepo: RepositoryItem | null;
}

export function SettingsAndAuditPage({ user, selectedRepo }: SettingsAndAuditPageProps) {
  const [settings, setSettings] = useState<RepositorySettingsResponse | null>(null);
  const [cronExpr, setCronExpr] = useState("");
  const [prTrigger, setPrTrigger] = useState(false);
  const [mode, setMode] = useState<"ANALYZE_ONLY" | "MANUAL_APPROVAL" | "AUTO_LOW_RISK">(
    "AUTO_LOW_RISK"
  );
  const [auditEvents, setAuditEvents] = useState<AuditEventItem[]>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadAll() {
    setError(null);
    try {
      if (selectedRepo) {
        const s = await api.getRepositorySettings(selectedRepo.id);
        setSettings(s);
        setCronExpr(s.scan_schedule_cron ?? "");
        setPrTrigger(s.pr_trigger_enabled);
        setMode(s.autonomy_policy.mode);
      }
      if (user.role === "ADMIN") {
        setAuditEvents(await api.listAuditEvents());
      }
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load settings.");
    }
  }

  useEffect(() => {
    void loadAll();
  }, [selectedRepo?.id, user.role]);

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    if (!selectedRepo || !settings) return;
    setError(null);
    setMsg(null);
    try {
      const updated = await api.updateRepositorySettings(selectedRepo.id, {
        version: settings.version,
        scan_schedule_cron: cronExpr.trim() || null,
        pr_trigger_enabled: prTrigger,
        manual_trigger_enabled: settings.manual_trigger_enabled,
        retention_days: settings.retention_days,
        autonomy_policy: {
          ...settings.autonomy_policy,
          mode,
        },
        exclusion_rules: settings.exclusion_rules.map((r) => ({
          rule_type: r.rule_type,
          pattern: r.pattern,
          reason: r.reason,
          enabled: r.enabled,
        })),
      });
      setSettings(updated);
      setMsg(`Saved repository settings (version ${updated.version}).`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Settings save failed.");
    }
  }

  return (
    <section>
      <div className="page-header">
        <div>
          <h1 className="page-title">Settings, Schedule & Audit Trail</h1>
          <p className="muted" style={{ margin: 0 }}>
            Optimistic-locked repository policies, Night Shift cron schedule, and immutable audit log.
          </p>
        </div>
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

      {selectedRepo && settings && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>
            Repository Policy ({selectedRepo.owner}/{selectedRepo.name})
          </h2>
          <form onSubmit={handleSave}>
            <div className="form-row">
              <label htmlFor="s-mode">Autonomy Mode</label>
              <select
                id="s-mode"
                value={mode}
                onChange={(e) =>
                  setMode(
                    e.target.value as "ANALYZE_ONLY" | "MANUAL_APPROVAL" | "AUTO_LOW_RISK"
                  )
                }
                disabled={user.role !== "ADMIN"}
              >
                <option value="AUTO_LOW_RISK">AUTO_LOW_RISK</option>
                <option value="MANUAL_APPROVAL">MANUAL_APPROVAL</option>
                <option value="ANALYZE_ONLY">ANALYZE_ONLY</option>
              </select>
            </div>
            <div className="form-row">
              <label htmlFor="s-cron">Night Shift Scan Schedule (5-field UTC Cron)</label>
              <input
                id="s-cron"
                type="text"
                className="mono"
                value={cronExpr}
                onChange={(e) => setCronExpr(e.target.value)}
                placeholder="0 3 * * *"
                disabled={user.role !== "ADMIN"}
              />
            </div>
            <div style={{ marginBottom: "1rem" }}>
              <label style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
                <input
                  type="checkbox"
                  checked={prTrigger}
                  onChange={(e) => setPrTrigger(e.target.checked)}
                  disabled={user.role !== "ADMIN"}
                />
                Enable PR Webhook Scans
              </label>
            </div>
            {user.role === "ADMIN" && (
              <button type="submit" className="btn btn-primary">
                Save Settings (v{settings.version})
              </button>
            )}
          </form>
        </div>
      )}

      <div className="card table-wrap">
        <h2 style={{ marginTop: 0 }}>Workspace Audit Log</h2>
        {user.role !== "ADMIN" ? (
          <p className="muted">Audit events are visible to workspace ADMIN users only.</p>
        ) : auditEvents.length === 0 ? (
          <p className="muted">No audit events recorded yet.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Timestamp</th>
                <th>Actor</th>
                <th>Action</th>
                <th>Target</th>
              </tr>
            </thead>
            <tbody>
              {auditEvents.map((ev) => (
                <tr key={ev.id}>
                  <td className="mono">{ev.created_at}</td>
                  <td>
                    {ev.actor_type} ({ev.actor_id})
                  </td>
                  <td className="mono">{ev.action}</td>
                  <td className="mono">
                    {ev.target_type}:{ev.target_id}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

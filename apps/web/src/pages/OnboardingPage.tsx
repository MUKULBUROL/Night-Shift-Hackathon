import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiClientError } from "../api/client";
import type { RepositoryItem } from "../types/api";

interface OnboardingPageProps {
  repositories: RepositoryItem[];
  onRefreshRepos: () => Promise<void>;
}

export function OnboardingPage({ repositories, onRefreshRepos }: OnboardingPageProps) {
  const navigate = useNavigate();
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);
  const [installationId, setInstallationId] = useState("");
  const [githubRepoId, setGithubRepoId] = useState("");
  const [consent, setConsent] = useState(false);
  const [selectedRepoId, setSelectedRepoId] = useState(repositories[0]?.id ?? "");

  const [mode, setMode] = useState<"ANALYZE_ONLY" | "MANUAL_APPROVAL" | "AUTO_LOW_RISK">(
    "AUTO_LOW_RISK"
  );
  const [maxFiles, setMaxFiles] = useState(3);
  const [maxDiffLines, setMaxDiffLines] = useState(150);
  const [exclusionsText, setExclusionsText] = useState(
    "**/generated/**\nsrc/main/resources/db/migration/**\npom.xml"
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  async function handleSelectRepo(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const repo = await api.selectRepository(
        installationId.trim(),
        Number(githubRepoId),
        consent
      );
      setSelectedRepoId(repo.id);
      await onRefreshRepos();
      setStep(3);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to select repository.");
    } finally {
      setBusy(false);
    }
  }

  async function handleSavePolicy(e: FormEvent) {
    e.preventDefault();
    if (!selectedRepoId) {
      setError("Select or choose an existing repository first.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const current = await api.getRepositorySettings(selectedRepoId);
      const rules = exclusionsText
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean)
        .map((pattern) => ({
          rule_type: "PATH_GLOB" as const,
          pattern,
          reason: "Configured in onboarding wizard",
          enabled: true,
        }));
      await api.updateRepositorySettings(selectedRepoId, {
        version: current.version,
        scan_schedule_cron: current.scan_schedule_cron,
        pr_trigger_enabled: true,
        manual_trigger_enabled: true,
        retention_days: current.retention_days,
        autonomy_policy: {
          mode,
          allowed_categories: ["CODE_QUALITY", "RELIABILITY", "TESTING"],
          max_files_per_pr: maxFiles,
          max_diff_lines: maxDiffLines,
          max_retries: 2,
          max_concurrent_runs: 1,
        },
        exclusion_rules: rules,
      });
      setStep(4);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save autonomy policy.");
    } finally {
      setBusy(false);
    }
  }

  async function handleStartBaseline() {
    if (!selectedRepoId) return;
    setBusy(true);
    setError(null);
    try {
      await api.triggerProfile(selectedRepoId);
      const scan = await api.triggerScan(selectedRepoId, `onboard-${selectedRepoId}`);
      setStatusMsg(`Baseline scan ${scan.scan_id} queued!`);
      navigate("/runs");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to start baseline scan.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section>
      <div className="page-header">
        <div>
          <h1 className="page-title">Guided Repository Onboarding Wizard</h1>
          <p className="muted" style={{ margin: 0 }}>
            Step {step} of 4 · Least-privilege GitHub App, safety bounds, and baseline scan.
          </p>
        </div>
      </div>

      {error && (
        <div className="banner banner-error" role="alert">
          {error}
        </div>
      )}
      {statusMsg && (
        <div className="banner banner-ok" role="status">
          {statusMsg}
        </div>
      )}

      {step === 1 && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Step 1: Connect Least-Privilege GitHub App</h2>
          <p className="muted">
            Codebase Caretaker requests selected-repository access only (
            <code>contents:write</code>, <code>pull_requests:write</code>,{" "}
            <code>metadata:read</code>) and never enables auto-merge or default-branch writes.
          </p>
          <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
            <button type="button" className="btn btn-primary" onClick={() => setStep(2)}>
              Continue to Repository Selection
            </button>
          </div>
        </div>
      )}

      {step === 2 && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Step 2: Select Repository & Confirm LLM Consent</h2>
          {repositories.length > 0 && (
            <div className="form-row">
              <label htmlFor="existing-repo">Or configure an already-connected repository</label>
              <div style={{ display: "flex", gap: "0.5rem" }}>
                <select
                  id="existing-repo"
                  value={selectedRepoId}
                  onChange={(e) => setSelectedRepoId(e.target.value)}
                >
                  {repositories.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.owner}/{r.name}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => setStep(3)}
                  disabled={!selectedRepoId}
                >
                  Configure Selected
                </button>
              </div>
            </div>
          )}

          <hr style={{ margin: "1rem 0", border: "none", borderTop: "1px solid var(--border)" }} />

          <form onSubmit={handleSelectRepo}>
            <div className="form-row">
              <label htmlFor="inst-uuid">Workspace Installation UUID</label>
              <input
                id="inst-uuid"
                type="text"
                required
                value={installationId}
                onChange={(e) => setInstallationId(e.target.value)}
                placeholder="884a1c10-2e3b-4c5d-9e11-223344556677"
              />
            </div>
            <div className="form-row">
              <label htmlFor="gh-repo-id">GitHub Repository ID</label>
              <input
                id="gh-repo-id"
                type="number"
                required
                value={githubRepoId}
                onChange={(e) => setGithubRepoId(e.target.value)}
                placeholder="918273645"
              />
            </div>
            <div style={{ marginBottom: "1rem" }}>
              <label style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
                <input
                  type="checkbox"
                  checked={consent}
                  onChange={(e) => setConsent(e.target.checked)}
                  required
                />
                I confirm explicit consent for redacted code snippets to use the configured LLM
                gateway / Control-Plane Tirion proxy.
              </label>
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Registering..." : "Register Repository"}
            </button>
          </form>
        </div>
      )}

      {step === 3 && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Step 3: Configure Safety & Autonomy Policy</h2>
          <form onSubmit={handleSavePolicy}>
            <div className="form-row">
              <label htmlFor="autonomy-mode">Autonomy Mode</label>
              <select
                id="autonomy-mode"
                value={mode}
                onChange={(e) =>
                  setMode(
                    e.target.value as "ANALYZE_ONLY" | "MANUAL_APPROVAL" | "AUTO_LOW_RISK"
                  )
                }
              >
                <option value="AUTO_LOW_RISK">Autonomous Low-Risk Fixes (Recommended)</option>
                <option value="MANUAL_APPROVAL">PR on Manual Approval (HITL)</option>
                <option value="ANALYZE_ONLY">Analyze Only</option>
              </select>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "1rem" }}>
              <div className="form-row">
                <label htmlFor="max-files">Max Files Per PR</label>
                <input
                  id="max-files"
                  type="number"
                  min={1}
                  max={10}
                  value={maxFiles}
                  onChange={(e) => setMaxFiles(Number(e.target.value))}
                />
              </div>
              <div className="form-row">
                <label htmlFor="max-diff">Max Diff Lines</label>
                <input
                  id="max-diff"
                  type="number"
                  min={10}
                  max={500}
                  value={maxDiffLines}
                  onChange={(e) => setMaxDiffLines(Number(e.target.value))}
                />
              </div>
            </div>
            <div className="form-row">
              <label htmlFor="excl-globs">Protected / Excluded Path Globs (one per line)</label>
              <textarea
                id="excl-globs"
                rows={4}
                className="mono"
                value={exclusionsText}
                onChange={(e) => setExclusionsText(e.target.value)}
              />
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Saving..." : "Save Policy & Continue"}
            </button>
          </form>
        </div>
      )}

      {step === 4 && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Step 4: Run Baseline Reconnaissance & Scan</h2>
          <p className="muted">
            Caretaker will inspect the pinned commit read-only, build the Java/Maven profile, run
            offline SpotBugs/PMD/Checkstyle/JaCoCo + SonarQube issue ingestion, and rank findings.
          </p>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleStartBaseline}
            disabled={busy}
          >
            {busy ? "Starting Baseline Scan..." : "Start Baseline Scan"}
          </button>
        </div>
      )}
    </section>
  );
}

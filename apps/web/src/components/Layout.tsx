import type { ReactNode } from "react";
import { NavLink } from "react-router-dom";
import type { RepositoryItem, SessionUserInfo, WorkspaceOverview } from "../types/api";
import { StatusBadge } from "./StatusBadge";

interface LayoutProps {
  user: SessionUserInfo;
  workspace: WorkspaceOverview | null;
  repositories: RepositoryItem[];
  selectedRepoId: string;
  onSelectRepo: (repoId: string) => void;
  onToggleKillSwitch: () => void;
  onSignOut: () => void;
  children: ReactNode;
}

export function Layout({
  user,
  workspace,
  repositories,
  selectedRepoId,
  onSelectRepo,
  onToggleKillSwitch,
  onSignOut,
  children,
}: LayoutProps) {
  const killActive = Boolean(workspace?.kill_switch_active);

  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <div className="app-shell">
        <header className="topbar">
          <div className="topbar-brand">
            Codebase Caretaker · <span className="mono">{user.workspace_name}</span>
          </div>
          <div className="topbar-controls">
            <label htmlFor="repo-selector" className="muted" style={{ color: "#cbd5e1" }}>
              Repository
            </label>
            <select
              id="repo-selector"
              value={selectedRepoId}
              onChange={(e) => onSelectRepo(e.target.value)}
            >
              {repositories.length === 0 && <option value="">No repositories selected</option>}
              {repositories.map((repo) => (
                <option key={repo.id} value={repo.id}>
                  {repo.owner}/{repo.name}
                </option>
              ))}
            </select>

            <StatusBadge status={killActive ? "PAUSED" : "ACTIVE"} />
            {user.role === "ADMIN" && (
              <button
                type="button"
                className={killActive ? "btn btn-primary" : "btn btn-danger"}
                onClick={onToggleKillSwitch}
              >
                {killActive ? "Resume Autonomy" : "Emergency Kill Switch"}
              </button>
            )}
            <span className="mono" style={{ color: "#cbd5e1" }}>
              {user.display_name} ({user.role})
            </span>
            <button type="button" className="btn" onClick={onSignOut}>
              Sign Out
            </button>
          </div>
        </header>

        <nav className="sidebar" aria-label="Primary navigation">
          <NavLink to="/" end className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}>
            Health Overview
          </NavLink>
          <NavLink
            to="/onboarding"
            className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
          >
            Onboarding Wizard
          </NavLink>
          <NavLink
            to="/findings"
            className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
          >
            Findings & Triage
          </NavLink>
          <NavLink to="/runs" className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}>
            Omega Run Timeline
          </NavLink>
          <NavLink
            to="/settings"
            className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
          >
            Settings & Audit Log
          </NavLink>
        </nav>

        <main id="main-content" className="main-content">
          {killActive && (
            <div className="banner banner-error" role="alert">
              <strong>Emergency Kill Switch Active:</strong> New scans, webhooks, and Omega/Tirion
              remediation runs are paused for this workspace.
            </div>
          )}
          {children}
        </main>
      </div>
    </>
  );
}

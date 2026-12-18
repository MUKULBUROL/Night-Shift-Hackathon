import { useEffect, useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { api, setStoredToken } from "./api/client";
import { Layout } from "./components/Layout";
import { DashboardPage } from "./pages/DashboardPage";
import { FindingsPage } from "./pages/FindingsPage";
import { LoginPage } from "./pages/LoginPage";
import { OnboardingPage } from "./pages/OnboardingPage";
import { RemediationDetailPage } from "./pages/RemediationDetailPage";
import { RunsPage } from "./pages/RunsPage";
import { SettingsAndAuditPage } from "./pages/SettingsAndAuditPage";
import type { RepositoryItem, SessionUserInfo, WorkspaceOverview } from "./types/api";

export function App() {
  const [user, setUser] = useState<SessionUserInfo | null>(null);
  const [checkingSession, setCheckingSession] = useState(true);
  const [workspace, setWorkspace] = useState<WorkspaceOverview | null>(null);
  const [repositories, setRepositories] = useState<RepositoryItem[]>([]);
  const [selectedRepoId, setSelectedRepoId] = useState("");

  async function loadWorkspaceContext(activeUser: SessionUserInfo) {
    const [ws, repos] = await Promise.all([
      api.getWorkspace(activeUser.workspace_id),
      api.listRepositories(),
    ]);
    setWorkspace(ws);
    setRepositories(repos);
    setSelectedRepoId((prev) =>
      prev && repos.some((r) => r.id === prev) ? prev : (repos[0]?.id ?? "")
    );
  }

  useEffect(() => {
    api
      .getSession()
      .then(async (u) => {
        setUser(u);
        await loadWorkspaceContext(u);
      })
      .catch(() => setUser(null))
      .finally(() => setCheckingSession(false));
  }, []);

  if (checkingSession) {
    return (
      <main style={{ padding: "2rem" }}>
        <p className="muted">Checking workspace session...</p>
      </main>
    );
  }

  if (!user) {
    return (
      <LoginPage
        onSignedIn={async (u) => {
          setUser(u);
          await loadWorkspaceContext(u);
        }}
      />
    );
  }

  const selectedRepo = repositories.find((r) => r.id === selectedRepoId) ?? null;

  async function handleToggleKillSwitch() {
    if (!workspace || !user) return;
    const nextState = !workspace.kill_switch_active;
    const updated = await api.toggleKillSwitch(
      workspace.id,
      nextState,
      nextState ? "Toggled from dashboard" : "Resumed from dashboard"
    );
    setWorkspace(updated);
  }

  async function handleSignOut() {
    await api.signOut().catch(() => {});
    setStoredToken(null);
    setUser(null);
    setWorkspace(null);
    setRepositories([]);
  }

  return (
    <BrowserRouter>
      <Layout
        user={user}
        workspace={workspace}
        repositories={repositories}
        selectedRepoId={selectedRepoId}
        onSelectRepo={setSelectedRepoId}
        onToggleKillSwitch={handleToggleKillSwitch}
        onSignOut={handleSignOut}
      >
        <Routes>
          <Route path="/" element={<DashboardPage user={user} selectedRepo={selectedRepo} />} />
          <Route
            path="/onboarding"
            element={
              <OnboardingPage
                repositories={repositories}
                onRefreshRepos={() => loadWorkspaceContext(user)}
              />
            }
          />
          <Route path="/findings" element={<FindingsPage selectedRepo={selectedRepo} />} />
          <Route path="/runs" element={<RunsPage user={user} />} />
          <Route path="/remediations/:remediationId" element={<RemediationDetailPage />} />
          <Route
            path="/settings"
            element={<SettingsAndAuditPage user={user} selectedRepo={selectedRepo} />}
          />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Layout>
    </BrowserRouter>
  );
}

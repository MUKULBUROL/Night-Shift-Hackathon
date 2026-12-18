import { useState, type FormEvent } from "react";
import { api, ApiClientError, setStoredToken } from "../api/client";
import type { SessionUserInfo } from "../types/api";

interface LoginPageProps {
  onSignedIn: (user: SessionUserInfo) => void;
}

export function LoginPage({ onSignedIn }: LoginPageProps) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError(null);
    try {
      const result = await api.signIn(email.trim(), password);
      setStoredToken(result.access_token);
      onSignedIn(result.user);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to sign in.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main
      style={{
        minHeight: "100vh",
        display: "grid",
        placeItems: "center",
        padding: "1.5rem",
      }}
    >
      <section className="card" style={{ width: "min(420px, 100%)", padding: "2rem" }}>
        <h1 className="page-title" style={{ marginBottom: "0.35rem" }}>
          Codebase Caretaker
        </h1>
        <p className="muted" style={{ marginTop: 0, marginBottom: "1.25rem" }}>
          Sign in to your workspace Control Plane.
        </p>

        {error && (
          <div className="banner banner-error" role="alert">
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit}>
          <div className="form-row">
            <label htmlFor="login-email">Work Email</label>
            <input
              id="login-email"
              type="email"
              required
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="cto@acme.dev"
            />
          </div>
          <div className="form-row">
            <label htmlFor="login-password">Password</label>
            <input
              id="login-password"
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          <button
            type="submit"
            className="btn btn-primary"
            style={{ width: "100%", justifyContent: "center" }}
            disabled={loading}
          >
            {loading ? "Signing in..." : "Sign In"}
          </button>
        </form>
      </section>
    </main>
  );
}

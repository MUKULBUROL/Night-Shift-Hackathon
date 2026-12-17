# Data Flow and Trust Boundaries

**Status:** Security & Architecture Boundary Specification

---

## 1. Trust Zones

Codebase Caretaker separates execution into four explicit trust zones. **Crossing a trust boundary requires explicit validation, schema enforcement, or credential scoping.**

```mermaid
flowchart TB
    subgraph TZ1["Zone 1: Untrusted External Input"]
        UserBrowser["Web Browser / User Input"]
        GHWebhook["GitHub Webhooks"]
        RepoContent["Customer Repo Code, Comments, Build Scripts"]
    end

    subgraph TZ2["Zone 2: Control Plane (Trusted Platform)"]
        API["Control Plane API (Auth, RBAC, HMAC)"]
        Orch["Orchestrator & Policy Engine"]
        DB["PostgreSQL (Workspace-Scoped)"]
        Vault["Secrets Manager (App Key, LLM Keys)"]
        LLM["LLM Gateway (Out-of-Sandbox)"]
    end

    subgraph TZ3["Zone 3: Execution Plane (Untrusted Code Sandbox)"]
        SBX["Ephemeral Non-Root Sandbox (No Platform Secrets, Restricted Egress)"]
    end

    subgraph TZ4["Zone 4: External Providers"]
        GHAPI["GitHub REST/Git API"]
        LLMAPI["External LLM Provider API"]
        Obj["Private Object Storage"]
    end

    UserBrowser -->|"TLS + Session/JWT + RBAC"| API
    GHWebhook -->|"TLS + HMAC-SHA256 + Delivery Dedupe"| API
    API --> Orch
    Orch <--> DB
    Orch <-->|"Schema-Validated Context Only (No Secrets)"| LLM
    LLM <-->|"TLS + Provider Key from Vault"| LLMAPI
    Orch -->|"Allowlisted Commands + Pinned SHA"| SBX
    RepoContent -->|"Checked out inside Sandbox ONLY"| SBX
    SBX -->|"Redacted Logs & Artifacts"| Obj
    Vault -.->|"Short-Lived Scoped Token Only"| SBX
    Orch -->|"Verified Patch + PR Payload"| GHAPI
```

---

## 2. Boundary Controls Matrix

| Boundary Crossing | Direction | Threat Mitigated | Mandatory Control |
| --- | --- | --- | --- |
| **Zone 1 → Zone 2 (User HTTP)** | Browser → API | Cross-workspace IDOR, XSS, CSRF | Session/JWT auth + server-side `workspace_id` check on every query; strict input validation. |
| **Zone 1 → Zone 2 (Webhooks)** | GitHub → API | Webhook spoofing, replay attack | Constant-time `X-Hub-Signature-256` HMAC check on raw body; unique `X-GitHub-Delivery` deduplication. |
| **Zone 3 → Zone 2 (Repo Content)** | Sandbox → Orchestrator / LLM | Prompt injection, path traversal, log injection | Treat repo text/logs as untrusted data; wrap in XML/delimiters; validate all paths against repo root & `allowed_paths`; strip secrets before storing or sending to LLM. |
| **Zone 2 → Zone 3 (Provisioning)** | Orchestrator → Sandbox | Secret theft, host escape | Never pass LLM API keys, GitHub App private key, or DB credentials into sandbox env. Inject only a single-repo, short-lived installation token (read-only for scan; write only during push step if push occurs from sandbox or ideally push via GitHub API/scoped helper). |
| **Zone 3 → Zone 4 (Sandbox Egress)** | Sandbox → Internet | SSRF, data exfiltration, C2 callback | Default-deny outbound network; block cloud metadata IPs (`169.254.169.254`, `10.0.0.0/8`, `127.0.0.0/8`); allowlist only GitHub Git endpoint (checkout) and approved package registries (Maven Central / Gradle). |
| **Zone 2 → Zone 4 (LLM Provider)** | LLM Gateway → Provider | Accidental secret/PII leakage | Run deterministic secret redaction on context snippets before prompt assembly; enforce customer LLM consent flag before external calls. |
| **Zone 2 → Zone 4 (GitHub Write)** | PR Publisher → GitHub | Force-push to `main`, wrong repo write | Verify target repo `selected = true`, `branch != default_branch`, `verification_run.status == PASSED`, and `policy` approval immediately prior to push. |

---

## 3. Secret Flow Isolation Rule

- **GitHub App Private Key (`.pem`):** Exists **only** in Secrets Manager and Control Plane memory when signing JWTs to request short-lived installation access tokens (`POST /app/installations/{id}/access_tokens`). **Never** enters a sandbox or database column.
- **LLM API Keys:** Exist **only** in the Control Plane `LLMGateway` process. **Never** injected into sandbox containers or visible to repository build scripts (`pom.xml` / `build.gradle`).
- **Database & Redis Credentials:** Accessible **only** to Control Plane API/Worker, never to the Execution Plane.
- **Ephemeral Git Token:** Scoped strictly to `repositories: [target_repo_id]`, expires automatically (`<= 1h`, destroyed immediately on sandbox teardown), and scrubbed from all captured git stdout/stderr logs.

# GitHub Organization, Repositories & App Setup Guide

**Purpose:** Step-by-step instructions for connecting the two local repositories to GitHub and configuring the least-privilege **Codebase Caretaker GitHub App** for local/dev testing.

> **Why manual steps are listed here:** `gh` CLI is not installed in the current environment, and creating a GitHub Organization and GitHub App requires authenticated browser actions.

---

## 1. Create GitHub Organization & Push Both Repositories

1. Create a GitHub organization (e.g., `codebase-caretaker-dev` or your hackathon org) at `https://github.com/organizations/plan`.
2. Create two repositories inside the org:
   - **`codebase-caretaker`** (Private/Public, empty — do not initialize with README)
   - **`saas-subscription-billing-backend`** (Private/Public, empty — do not initialize with README)
3. Push both locally initialized repositories:

```bash
# 1. Main Codebase Caretaker repo
cd /home/devcontainers/Projects/Active/Night-shift-hacka
git remote add origin git@github.com:<your-org>/codebase-caretaker.git
git push -u origin main

# 2. Separate Sample Target repo
cd /home/devcontainers/Projects/Active/saas-subscription-billing-backend
git remote add origin git@github.com:<your-org>/saas-subscription-billing-backend.git
git push -u origin main
```

4. **Configure Branch Protection on `saas-subscription-billing-backend` (`main`):**
   - Enable **Require a pull request before merging**.
   - Disallow force pushes and direct pushes by apps where supported.

---

## 2. Register the Sandbox GitHub App (Least Privilege)

Navigate to **GitHub Organization Settings → Developer settings → GitHub Apps → New GitHub App**:

| Setting | Value |
| --- | --- |
| **GitHub App Name** | `codebase-caretaker-dev-<initials>` |
| **Homepage URL** | `http://localhost:5173` |
| **Callback URL** | `http://localhost:5173/github/callback` (and/or `http://localhost:8000/api/v1/github/installations/callback`) |
| **Setup URL** | `http://localhost:5173/onboarding` |
| **Webhook URL** | Your local tunnel URL (e.g., `https://<tunnel-domain>/api/v1/webhooks/github`) during M1 webhook testing |
| **Webhook Secret** | Generate strong random string (`openssl rand -hex 32`) → put in `.env` as `GITHUB_WEBHOOK_SECRET` |

### Repository Permissions (Verify Against Live GitHub UI — `OD-07`)
- **Contents:** `Read & write` (read-only tokens minted for scans; write tokens minted only in `PR Publisher`)
- **Metadata:** `Read-only` (mandatory)
- **Pull requests:** `Read & write`
- **All other Repository / Organization / Account permissions:** `No access`

### Subscribe to Events
- `pull_request`
- `installation`
- `installation_repositories`

---

## 3. Install App & Wire Local Secrets

1. Generate and download a **Private Key (`.pem`)** from the GitHub App settings page.
2. Save it locally outside git tracking (e.g., `./secrets/github-app.private-key.pem` — verify `secrets/` or `*.pem` is gitignored!).
3. Install the GitHub App on **`<your-org>`** choosing **Only select repositories** → select **`saas-subscription-billing-backend` only** (`FR-02`).
4. Copy `.env.example` to `.env` in `Night-shift-hacka` and populate `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH`, `GITHUB_WEBHOOK_SECRET`, and `GEMINI_API_KEY`.

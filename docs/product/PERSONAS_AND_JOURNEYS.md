# User Personas and User Journeys

**Status:** Baseline Product Specification (`Confirmed` personas + detailed operational journeys)

---

## 1. User Personas

### 1.1 Primary Buyer: Startup Founder / CTO (`Confirmed`)
- **Profile:** Technical co-founder or CTO at an early-stage startup (2–10 engineers), GitHub-centric, actively shipping features every week without a dedicated platform, QA, or DevEx team.
- **Goals:** Keep delivery velocity high without accumulating silent reliability bugs or untestable code; get clear visibility into codebase health; retain strict guardrails over what AI can touch.
- **Pain Points:** No time to triage noisy static-analysis backlogs; worried about AI agents breaking production, leaking secrets, or pushing unreviewed commits to `main`.
- **What Success Looks Like:** Weekly or PR-triggered scans surface top risks in plain engineering terms; small, well-tested Caretaker PRs arrive ready for a 2-minute human review and merge.

### 1.2 Secondary User: Engineering Lead / Senior Developer (`Confirmed`)
- **Profile:** Tech lead or senior backend/full-stack engineer responsible for code reviews, CI reliability, and mentoring junior developers.
- **Goals:** Eliminate tedious cleanup (dead code, missing unit tests, fragile null/exception handling) with reviewable diffs and real test logs—never unverified claims.
- **Pain Points:** AI review bots that only leave comments ("you should add tests here") still force humans to write the fix; overly broad AI refactors fail CI or touch unrelated files.
- **What Success Looks Like:** Deterministic verification evidence attached directly to the PR; easy ability to exclude noisy paths/rules or pause autonomy on sensitive modules.

---

## 2. End-to-End User Journeys

### Journey 1: Guided First-Time Repository Onboarding (`Confirmed`)

```mermaid
sequenceDiagram
    actor User as Founder / CTO
    participant UI as Web Dashboard
    participant API as Control Plane API
    participant GH as GitHub App
    participant SBX as Isolated Sandbox

    User->>UI: 1. Create account & workspace
    UI->>API: POST /api/v1/workspaces (or default workspace)
    User->>UI: 2. Click "Connect GitHub App"
    UI->>GH: Redirect to GitHub App installation (selected repos)
    GH-->>API: Installation callback + installation_id
    User->>UI: 3. Select target repository
    API->>GH: Verify repo permissions & default branch
    User->>UI: 4. Configure autonomy policy, exclusions & limits
    API->>API: Save autonomy_policy & exclusion_rules
    User->>UI: 5. Start baseline scan
    API->>SBX: Enqueue scan_run at pinned HEAD commit_sha
    SBX-->>API: Normalized findings & baseline metrics
    API-->>UI: Display health overview & ranked findings
    User->>UI: 6. Enable scheduled / PR-triggered scans
```

**Key Guardrail:** Scans do **not** start automatically upon GitHub installation until the user completes repository selection and reviews autonomy/exclusion settings (Guided Onboarding, `Confirmed`).

---

### Journey 2: Manual, Scheduled, and PR-Triggered Analysis
1. **Trigger:**
   - *Manual:* User clicks **Run Scan** in the dashboard (`POST /api/v1/repositories/{id}/scans`).
   - *Scheduled:* Scheduler enqueues `repository.scan.requested` for repositories with an active cron/interval schedule against current default-branch `HEAD` SHA.
   - *PR-Triggered:* GitHub sends `pull_request` (`opened` / `synchronize`) webhook to `POST /api/v1/webhooks/github`; API verifies HMAC signature, deduplicates `X-GitHub-Delivery`, and enqueues scoped analysis for the PR `head.sha`.
2. **Execution:** Worker spins up ephemeral sandbox, checks out pinned `commit_sha`, detects Java/Maven/Gradle build config, runs deterministic analyzers + bounded LLM contextual diagnosis, normalizes and deduplicates findings.
3. **Outcome:** Dashboard updates scan timeline, health trend delta, and newly opened/resolved findings. On PR triggers (future/optional comment mode or dashboard status), findings are scoped to the PR diff and base commit.

---

### Journey 3: Finding Triage, Prioritization Adjustment, and Exclusion
1. User opens **Findings** view and filters by category (`CODE_QUALITY`, `RELIABILITY`, `TESTING`), severity, or eligibility.
2. User inspects a finding's detail: file/line location, deterministic tool output, rationale, priority score breakdown, and why it is or isn't eligible for auto-remediation.
3. User exercises hybrid control (`PATCH /api/v1/findings/{id}` or `PATCH /api/v1/repositories/{id}/settings`):
   - Marks a noisy finding as `FALSE_POSITIVE` or `EXCLUDED`.
   - Adds a path pattern (e.g., `src/main/java/**/legacy/**`) or rule ID to `exclusion_rules`.
   - Approves an eligible finding for remediation (`POST /api/v1/findings/{id}/remediations`).

---

### Journey 4: Autonomous Bounded Remediation & PR Delivery
1. Orchestrator selects an eligible finding (via manual trigger or policy-driven autonomous queue).
2. **Planning:** Planning component generates a strict `remediation_plan` (allowed files, prohibited paths, edit intent, required checks, max files/diff lines/retries).
3. **Policy Gate:** Policy Engine validates plan against `autonomy_policy` and `exclusion_rules`. High-risk or out-of-bounds plans transition to `NEEDS_REVIEW` without touching code.
4. **Isolated Edit & Verification:** Sandbox Manager provisions a fresh sandbox at pinned `source_sha`, applies the constrained patch inside allowed paths only, and runs `VerificationRun`:
   - Diff & secret scan
   - Linter/formatter/static checks
   - Targeted module tests + budgeted suite + build (`mvn test` / `gradle test`)
5. **Bounded Recovery (if checks fail):** Orchestrator allows up to configured max repair attempts (`Proposed Default: 2`) without widening file scope or permissions. If recovery exhausts, run transitions cleanly to `FAILED` or `NEEDS_REVIEW`, preserving logs and destroying the sandbox.
6. **PR Publication (only after all required checks pass):** PR Publisher creates branch `caretaker/<finding-short-id>-<slug>`, pushes commits using short-lived installation token, opens a GitHub PR with problem summary, changed files, raw verification evidence, risk level, and rollback notes.
7. **Human Review & Merge:** Engineering Lead reviews the PR on GitHub and merges or closes it. Webhook updates PR state in Caretaker; Caretaker **never** merges automatically.

---

### Journey 5: Workspace Offboarding & Data Deletion
1. Workspace Admin navigates to **Settings → Data Retention & Workspace**.
2. Admin requests repository disconnection or full workspace deletion.
3. System cancels active runs safely, destroys any live sandboxes, revokes/deletes stored installation references (or instructs GitHub App uninstall), purges retained artifacts/findings according to retention rules, and writes a final immutable deletion `audit_event`.

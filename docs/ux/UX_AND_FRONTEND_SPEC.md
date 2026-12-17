# Frontend & UX Specification: Codebase Caretaker

**Status:** Baseline UX Specification (`Confirmed` UX principles + detailed screen & state specs)

---

## 1. UX Principles (`Confirmed`)

1. **Clarity for Non-Specialist CTOs:** Translate technical debt into clear impact, effort, and health trends without requiring deep static-analysis expertise.
2. **Evidence Over Hype:** Show exact file/line citations, raw deterministic check outcomes, and transparent priority factors—never unexplained "AI magic scores."
3. **Visible, Reversible Autonomy:** Make autonomy mode, exclusion rules, and change caps prominently visible and easy to toggle or pause.
4. **Live Operational Transparency:** Show step-by-step run progress (`Preparing environment` → `Understanding repository` → ... → `Publishing PR`) without exposing raw chain-of-thought.
5. **Clear Lifecycle Separation:** Visually separate **Detected**, **Planned**, **Changed**, **Verified**, and **Merged** states.
6. **GitHub Is the Merge Source of Truth:** Caretaker displays PR status and verification evidence; code review comments and merges happen on GitHub.

---

## 2. Information Architecture & Navigation

```mermaid
flowchart TD
    Auth["Auth (Sign In / Sign Up)"] --> WS["Workspace Switcher / Overview"]
    WS --> Onboard["Guided Onboarding Wizard"]
    WS --> Dash["Workspace & Repo Health Dashboard"]
    Dash --> Repos["Repositories List"]
    Repos --> RepoDetail["Repository Detail"]
    RepoDetail --> Overview["Health Overview & Trends"]
    RepoDetail --> Findings["Findings & Prioritization"]
    RepoDetail --> Runs["Agent Runs & Live Timeline"]
    RepoDetail --> Remediations["Remediations & PR Review"]
    RepoDetail --> RepoSettings["Autonomy, Exclusions & Schedule"]
    WS --> Audit["Audit Trail & Usage"]
    WS --> GlobalSettings["Workspace Members, GitHub App & Retention"]
```

### Primary Navigation Structure
- **Top Bar:** Workspace selector, Global Kill Switch / Pause indicator (Admin), User profile menu.
- **Left Sidebar (Desktop) / Collapsible Drawer (Tablet):**
  - **Dashboard** (cross-repo health summary & open Caretaker PRs)
  - **Repositories** (with sub-navigation when a repo is selected: *Overview*, *Findings*, *Runs*, *Remediations / PRs*, *Settings*)
  - **Audit Log**
  - **Workspace Settings** (Members, GitHub Installations, Data Retention)

---

## 3. Core Page Specifications

### 3.1 Guided Repository Onboarding (`/onboarding`)
4-step linear wizard before any scan or remediation can run (`FR-03`):
1. **Connect GitHub App:** Status check + button redirecting to GitHub App installation flow (explicitly explaining selected-repo least-privilege scopes).
2. **Select Repository:** Pick one or more authorized repositories; shows detected default branch and primary language preview; warns if unsupported language.
3. **Configure Safety & Autonomy Policy:**
   - Autonomy Mode: *Analyze Only*, *PR on Manual Approval*, or *Autonomous Low-Risk Fixes* (`Proposed Default`).
   - Allowed Categories: toggle `CODE_QUALITY`, `RELIABILITY`, `TESTING`.
   - Exclusion Patterns: pre-populated sensible defaults (e.g., `**/generated/**`, `**/migrations/**`) + custom glob input.
   - Change Limits: max files per PR, max diff lines, max retries (`2`).
   - External LLM Consent notice (`Confirmed` security requirement).
4. **Start Baseline Scan:** Summary card + **Start Baseline Scan** CTA transitioning directly to live run timeline.

### 3.2 Repository Health Overview (`/repositories/:id`)
- **Health Summary Header:** Repo name, default branch, last scanned `commit_sha` (short SHA linking to GitHub), comparability badge, and **Run Manual Scan** button.
- **KPI Cards:**
  - Composite Health Index (if enabled) with explicit formula/methodology drawer + *"Experimental / Calibrating"* label until benchmark calibrated.
  - Open Findings by Category (`Code Quality`, `Reliability`, `Testing`) & Severity (`CRITICAL`..`LOW`).
  - Test Coverage % (or `"Coverage plugin not detected"` if unavailable).
  - Open Caretaker PRs & PR Acceptance summary.
- **Trend View:** Line/bar delta vs. previous comparable scan (`commit_sha` + rule profile match indicator).
- **Top Recommended Actions:** Top 3–5 eligible findings ranked by `priority_score`, showing estimated effort, risk tier, and one-click **Inspect Plan / Remediate**.

### 3.3 Findings & Prioritization (`/repositories/:id/findings`)
- **Filter Bar:** Search, Category, Severity, Status (`OPEN`, `ACCEPTED`, `EXCLUDED`, `FIXED`, `FALSE_POSITIVE`), Eligibility (`Eligible`, `Needs Review`, `Policy Blocked`).
- **Findings Table:** Columns for Title & Rule ID, Category, Severity badge, Confidence bucket (`High` / `Medium` / `Low` — avoid fake 2-decimal precision until calibrated), Priority Score, File/Line, Eligibility, Status.
- **Finding Detail Slide-over / Page (`/findings/:id`):**
  - Full problem explanation ("Why this matters").
  - File path + line range + deterministic evidence snippet (read-only).
  - Transparent Priority Score breakdown (Impact 30%, Confidence 25%, Scope 15%, Risk Reduction 15%, Effort/Reversibility 15%).
  - Remediation Eligibility explanation (why eligible or which policy rule blocks it).
  - Actions: **Request Remediation**, **Exclude Path/Rule**, **Mark False Positive**, **Acknowledge/Accept**.

### 3.4 Agent Run Timeline (`/repositories/:id/runs/:runId`)
- **Live Stepper:** Maps directly to backend state machine:
  1. *Preparing environment* (`PREPARING`)
  2. *Fetching pinned commit* (`CHECKING_OUT`)
  3. *Analyzing codebase* (`ANALYZING`)
  4. *Prioritizing & gating* (`PRIORITIZING`)
  5. *Planning bounded fix* (`PLANNING`)
  6. *Applying changes in sandbox* (`EDITING`)
  7. *Running deterministic verification* (`VERIFYING`)
  8. *Recovering* (`RECOVERING`, shown if triggered with `attempt X of Y`)
  9. *Publishing Pull Request* (`PUBLISHING`)
  10. *Terminal Outcome* (`COMPLETED` / `NEEDS_REVIEW` / `FAILED` / `CANCELLED`)
- **Rule:** Show concise stage summaries, timestamps, elapsed time, and captured tool command results—never expose hidden LLM chain-of-thought.
- **Cancel Action:** Active runs expose a **Cancel Run** button triggering safe sandbox termination.

### 3.5 Remediation & Pull Request Review Experience (`/remediations/:id`)
Separates the lifecycle cleanly:
- **Plan Summary:** Finding addressed, source `commit_sha`, allowed paths, intended change, max bounds.
- **Diff & Changed Files:** File list, additions/deletions count, bounded diff preview (when permitted by retention settings).
- **Verification Evidence Panel (Mandatory):** Table of every `verification_check` (`DIFF_POLICY`, `SECRET_SCAN`, `STATIC_ANALYSIS`, `TARGETED_TESTS`, `BUILD`, `COVERAGE`) showing exact command label, exit code (`0` vs non-zero), duration, and expandable redacted log snippet.
- **GitHub PR Card:** Branch name, PR `#number`, link to GitHub PR, current GitHub state (`OPEN`, `MERGED`, `CLOSED`), known limitations/risks, and rollback instructions.

### 3.6 Settings, Permissions & Audit (`/repositories/:id/settings`, `/audit`)
- **Autonomy & Exclusions:** Mode selector, category toggles, path/rule exclusions, file/diff/retry caps, scan schedule (cron/preset) and PR-trigger toggle.
- **Data Retention:** Artifact/log TTL selector (showing default minimal retention policy) and repository disconnect/purge action.
- **GitHub Permissions Inspector:** Displays currently granted vs. required permissions; highlights any missing permission (`GITHUB_PERMISSION_DENIED`) with direct GitHub link to update.
- **Audit Trail (`/audit`):** Filterable table of `audit_events` (`timestamp`, `actor`, `action`, `target`, `metadata summary`).

---

## 4. UI State Matrix (Required for Every View)

| View | Loading State | Empty State | Error / Blocked State | Partial / Warning State | Success State |
| --- | --- | --- | --- | --- | --- |
| **Onboarding** | Skeleton repo list while querying GitHub App API. | No repos granted: explain how to grant selected repo in GitHub. | Invalid callback or missing permissions: clear banner + Retry / Reconnect GitHub. | Unsupported language detected: allow save as read-only or warn before scan. | Guided config saved; baseline scan queued and opened. |
| **Health Overview** | Metric card & chart skeletons. | Newly connected, 0 scans: prominent "Run Baseline Scan" card. | Last scan `FAILED` / `GITHUB_PERMISSION_DENIED`: alert banner preserving previous valid scan data. | Coverage unavailable or scan timed out partially: yellow info banner explaining missing metric. | Up-to-date health indicators, comparable trend delta, ranked top actions. |
| **Findings List** | Table row skeletons (preserve header/filters). | 0 open findings (or 0 matching filters): distinguish "Clean baseline" vs "Clear filters". | API error: inline retry card without wiping current filter state. | Some findings marked `NEEDS_REVIEW` or uncalibrated score notice. | Paginated, sortable, filterable list with detail drawer. |
| **Agent Run Timeline** | Initial run fetch spinner. | N/A (run always has `QUEUED` event). | `FAILED` / `POLICY_BLOCKED`: red/amber terminal card with exact error code, remediation hint, and logs. | `RECOVERING` retry in progress or `VERIFICATION_INCOMPLETE` badge. | `COMPLETED` card linking to verified PR or completed scan findings. |
| **Remediation / PR** | Plan & check-table skeletons. | No remediations run yet: explain eligibility rules and how to trigger. | Verification failed or PR publication failed: retain patch/logs, show why PR was not opened. | PR opened for manual-only/medium-risk item with explicit risk disclosure banner. | All required deterministic checks passed (`exit 0`); live GitHub PR link. |

---

## 5. Responsive & Accessibility Requirements

- **Responsive Breakpoints (`Confirmed`):** Desktop-first engineering dashboard (`>= 1280px` multi-column layout), cleanly usable on laptop (`1024px–1279px`) and tablet (`768px–1023px`, collapsible sidebar, horizontal-scroll safe tables). Mobile (`< 768px`) should remain readable for status triage without broken overflow.
- **Accessibility (WCAG 2.1 AA Target, `Proposed Default` standard):**
  - Full keyboard navigation (`Tab`, `Shift+Tab`, `Enter`/`Space`, `Esc` to close drawers/modals) with visible `:focus-visible` outlines.
  - Semantic HTML landmarks (`<nav>`, `<main>`, `<header>`), proper `<label>` associations, and `aria-live="polite"` regions for live agent-run state updates.
  - **Never communicate status by color alone:** Every severity, verification pass/fail, and run state badge pairs color with an icon and explicit text label (e.g., `✓ Passed`, `✕ Failed`, `⚠ Needs Review`).
  - Maintain $\ge 4.5:1$ text contrast and readable monospace fonts for file paths, commit SHAs, and command logs.

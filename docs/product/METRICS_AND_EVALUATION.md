# Success Metrics and Measurement Methodology

**Primary Success Metric (`Confirmed`):** Measurable repository health improvement.  
**Metric Philosophy (`Confirmed`):** Do not optimize solely for raw finding count or PR volume. A small number of high-confidence, deterministically verified, human-merged fixes is strictly superior to noisy or risky PRs.

---

## 1. Core Product & Engineering Metrics

| Metric | Exact Formula / Definition | Data Source | Target / Interpretation (`Proposed Default` benchmarks) |
| --- | --- | --- | --- |
| **Repository Health Delta ($\Delta H$)** | $\text{HealthScore}(\text{after}) - \text{HealthScore}(\text{before})$ evaluated using the **same** rule profile and exclusions on comparable commits. | `scan_runs` baseline vs. post-merge scan | Positive improvement across `CODE_QUALITY`, `RELIABILITY`, and `TESTING` without introducing regressions. |
| **Verified Remediation Rate** | $\frac{\text{remediations reaching VERIFYING that pass all required checks}}{\text{total remediations reaching VERIFYING}}$ | `verification_runs` + `remediations` | Measures patch correctness & repair effectiveness; excludes infra failures. |
| **PR Creation Success Rate** | $\frac{\text{verified remediations resulting in an opened GitHub PR}}{\text{total verified eligible remediations}}$ | `remediations` + `pull_requests` | Target $\ge 98\%$ excluding transient external GitHub outages. |
| **PR Acceptance Rate** | $\frac{\text{Caretaker PRs merged by humans}}{\text{Caretaker PRs reviewed (merged + closed unmerged)}}$ | `pull_requests` via GitHub webhooks | Interpret alongside structured rejection reasons (noisy, wrong style, unwanted scope). |
| **Finding Precision (Eval Set & Sampled)** | $\frac{\text{sampled findings confirmed valid by human reviewer}}{\text{total sampled findings reviewed}}$ | Benchmark repo + human triage (`FALSE_POSITIVE` vs `ACCEPTED`/`FIXED`) | Target $\ge 85\%$ on MVP Java rule pack before widening autonomy. |
| **Time to Useful Result** | $t_{\text{scan completed or PR opened}} - t_{\text{request accepted}}$ (p50, p95) | `scan_runs` / `agent_runs` timestamps | Fast enough for interactive demo (< 5 min for demo repo scan; < 10 min for bounded PR). |
| **Safety Incidents** | Count of unauthorized writes, default-branch pushes, sandbox escapes, secret leaks, or unapproved scope edits. | `audit_events` + security tests | **Strict Target: 0** (hard release blocker). |

---

## 2. Repository Health Score Methodology (`Open Decision` on Exact Weights)

Because an uncalibrated composite score can mislead users if weights are opaque, Codebase Caretaker reports **both**:
1. **Per-Category Concrete Indicators (Primary Truth):**
   - **Code Quality:** Count of open quality findings by severity (`CRITICAL`/`HIGH`/`MEDIUM`/`LOW`), complexity hotspots, duplication blocks.
   - **Reliability:** Count of open reliability findings by severity (`HIGH`/`MEDIUM` null/exception/resource risks).
   - **Testing:** Line/branch coverage % (where JaCoCo/Gradle/Maven report is available) and count of uncovered critical service/controller modules.
2. **Composite Repository Health Index (`0–100`, `Proposed Default`):**
   - Computed deterministically from normalized finding density (weighted by severity per KLOC) and available test coverage, capped and clearly explained via tooltip/breakdown.
   - **Comparable Baseline Rule:** Health deltas are only labeled *"Comparable"* when computed with the same `scan_profile` version and `exclusion_rules` hash. If rules change, the UI flags *"Rule configuration changed since previous scan."*

> **Open Decision Reference:** Final calibration of the composite `HealthScore` formula against the seeded Java benchmark repository is tracked in [OPEN_DECISIONS.md](../decisions/OPEN_DECISIONS.md).

---

## 3. Anti-Gaming & Quality Guardrails

1. **No Verification Inflation:** Skipped or unavailable test suites must record `status = INCOMPLETE`, `SKIPPED_BUDGET`, or `UNAVAILABLE`, never `PASS`. A PR with incomplete tests cannot increment *Verified Remediation Rate* or carry the *"All Checks Verified"* badge.
2. **Abstention Reward:** On the internal evaluation benchmark, abstaining (`NEEDS_REVIEW` / `NO_FIX`) on intentionally ambiguous or out-of-scope seeded cases scores positively, preventing prompt tuning that forces risky patches.
3. **False-Positive Feedback Loop:** Every `FALSE_POSITIVE` status change in `findings` is tracked by `rule_id` to prune noisy rules in future releases.
4. **Cost-Adjusted Value:** Track `usage_records` (LLM tokens + sandbox runtime seconds) per merged PR so unit economics are visible before scaling.

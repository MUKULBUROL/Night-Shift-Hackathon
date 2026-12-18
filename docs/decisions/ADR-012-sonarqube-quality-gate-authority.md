# ADR-012: SonarQube as Authoritative Quality Gate

- **Status:** Accepted (Approved by Product Owner 2026-12-18; Live Cloud Gate Check Pending Repo/Token Setup)
- **Date:** 2026-12-18
- **Amends / Extends:** [ADR-004](ADR-004-hybrid-deterministic-llm-orchestration.md), [ADR-008](ADR-008-github-app-least-privilege-and-pr-delivery.md)
- **Related Open Decisions:** `OD-06`, `OD-16`

## Context

Night Shift mandates that **SonarQube Cloud** be connected to the project's public GitHub repository, that `main` passes the unweakened SonarQube quality gate, and that Omega agent workflows consume SonarQube issues and gate results before PR promotion.

Meanwhile, M5 already implemented deterministic offline Java analyzers inside `DockerSandboxAdapter`: SpotBugs 4.8.6.4, PMD 3.25.0, Checkstyle 3.5.0, JaCoCo 0.8.12, and `JavaStructuralChecks`. In addition, real customer repositories onboarded by early-stage startups (as well as our local sample repo `saas-subscription-billing-backend` before SonarQube onboarding) often **do not yet have an existing SonarQube Cloud project**.

## Options Considered

1. **Dual-Layer Complementary Architecture with Explicit Unconfigured-Repo Handling (Recommended):**
   - **Codebase Caretaker Repository (`Night-shift-hacka`):** Mandatory SonarQube Cloud binding via GitHub Actions CI + GitHub PR Checks (`sonar-project.properties` + `SONAR_TOKEN` in GitHub Secrets). `main` and PRs must pass the unweakened Quality Gate.
   - **Target Repositories WITH an Existing SonarQube Project (`sonar_project_key` configured / SonarQube Cloud GitHub app active):**
     1. Ingest open SonarQube issues during scan/triage via SonarQube MCP Server (`search_sonar_issues_in_projects`) or REST API.
     2. After `--network=none` offline checks pass and `PRPublisher` pushes `caretaker/*` branch, poll SonarQube Cloud Compute Engine (`GET /api/ce/task`) and Quality Gate (`GET /api/qualitygates/project_status?projectKey=...&pullRequest=...` or `branch=...`) + GitHub Check Run status.
     3. Enforce `SONAR_QUALITY_GATE == PASSED` (`status == "OK"`) before promoting/marking the PR ready; `ERROR` deterministically blocks delivery (`VERIFICATION_FAILED` / `NEEDS_REVIEW`, `AT-16`).
   - **Target Repositories WITHOUT an Existing SonarQube Project:**
     - **Rule (`AT-09` / `AT-12` Honesty):** Never fabricate `SONAR_QUALITY_GATE = PASSED`.
     - **Default Mode (No SonarQube Opt-In):** Persist `VerificationCheck(check_type="SONAR_QUALITY_GATE", status="UNAVAILABLE", command_label="sonarqube-not-configured")`, require 100% pass on the offline deterministic Java verification suite (`DIFF_POLICY`, `SECRET_SCAN`, `STATIC_ANALYSIS`, `TARGETED_TESTS`, `BUILD`), and disclose *"SonarQube project not configured for target repository; verified via offline deterministic Java analyzer pack"* in the PR evidence table and UI.
     - **Opt-In Provisioned Mode (Customer Consents + Caretaker `SONAR_ORG`/`SONAR_TOKEN` Configured):** Caretaker provisions/binds a SonarQube project during onboarding (`POST /api/projects/create` or user-supplied `sonar_project_key`) and executes `sonar-scanner` in a dedicated **post-`DIFF_POLICY` scanner container** (strictly separate from untrusted `mvn test` so `SONAR_TOKEN` is never exposed to repo build scripts), then polls `ce/task` + `qualitygates/project_status` as a real `PASSED`/`FAILED` gate.
2. **Replace All M5 Local Analyzers with SonarQube Only:**
   - **Rejected:** Breaks `--network=none` offline verification (`test_eval_saas_billing_sandbox.py`) and leaves repos without SonarQube unanalyzable.
3. **Require Every Customer Repo to Pre-Create SonarQube Manually Before Onboarding:**
   - **Rejected:** Creates onboarding friction for 2–10 person startup ICPs and fails on unconfigured demo repos.

## Decision (Proposed for Approval)

Adopt **Option 1**:
1. **SonarQube Cloud** is the authoritative external Quality Gate for Codebase Caretaker (`main` and PRs) and for target repositories with SonarQube enabled (`SONAR_QUALITY_GATE`).
2. **M5 offline Java analyzers** remain mandatory for `--network=none` pre-push verification (`SpotBugs`, `PMD`, `Checkstyle`, `JaCoCo`, `JavaStructuralChecks`).
3. **Unconfigured customer repos** record `SONAR_QUALITY_GATE = UNAVAILABLE` honestly (never `PASSED`) and rely on the offline deterministic suite with explicit PR/UI disclosure, unless the customer opts into Caretaker-managed SonarQube project scanning (`sonar_project_key`).
4. **Never weaken gates (`AT-09`, `AT-16`):** `sonar-project.properties` and CI quality-gate configs are added to default `prohibited_paths` for autonomous Tirion edits.

## Consequences & Current Verification Status

- **Positive:** Satisfies Night Shift Rule 5 and scoring criteria while gracefully supporting startup repositories without existing SonarQube setups.
- **Live Proof Status (External Blocker):** Local workspace currently has no GitHub remote (`git remote -v` empty), no `SONAR_TOKEN`, and no `sonar-scanner`. Proving a live SonarQube Cloud analysis + GitHub PR check requires pushing the repository to GitHub, creating the SonarQube Cloud project, and supplying `SONAR_TOKEN` in CI/Control-Plane secrets (`M6-02`).

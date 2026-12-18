---
name: sonarqube-quality-gate
description: Integrate SonarQube Cloud project checks, SonarQube MCP Server issue queries, and authoritative unweakened Quality Gate verification into Codebase Caretaker CI and target-repository delivery workflows.
---

# SonarQube Quality Gate & Issue Integration

## Authority & Non-Negotiable Rules
- **Never Weaken Quality Gates:** Never modify, disable, or relax SonarQube Quality Gate conditions, exclusions, or `sonar-project.properties` to make a failing branch or PR pass.
- **Authoritative External Gate:** `SONAR_QUALITY_GATE` (`get_project_quality_gate_status` == `OK`/`PASSED`) is a deterministic, non-overridable gate for `main` branch health and target-repo PR readiness (`ADR-012`).
- **Keep Offline Analyzers Complementary:** Retain M5's offline Java analyzers (SpotBugs, PMD, Checkstyle, JaCoCo, structural checks) inside `--network=none` sandboxes for fast pre-push feedback; do not bypass them or expose `SONAR_TOKEN` inside untrusted build containers.

## Procedure
1. **Project & CI Binding:** Ensure `sonar-project.properties` and GitHub Actions CI run SonarQube Cloud analysis on `main` and pull requests with `SONAR_TOKEN` stored strictly in CI/Control-Plane secrets.
2. **Issue Ingestion:** Query open issues via SonarQube MCP Server (`SONARQUBE_TOOLSETS="issues,quality-gates"` → `search_sonar_issues_in_projects`) or REST API and normalize them alongside local deterministic findings.
3. **Quality Gate Check (`SONAR_QUALITY_GATE`):** After verification passes locally and a feature branch (`caretaker/*`) is pushed, if SonarQube is configured for the target repo (`sonar_project_key`), poll SonarQube Cloud background task completion (`ce/task`) and retrieve `get_project_quality_gate_status` for the branch/PR. If the customer repository has no SonarQube project configured, record `SONAR_QUALITY_GATE` as `UNAVAILABLE` honestly (never `PASSED`) and disclose offline verification scope (`ADR-012`).
4. **Evidence & Failure Handling:** Persist status (`PASSED`, `FAILED`, or `UNAVAILABLE`) into `verification_checks`. If a configured gate reports `ERROR` or `FAILED`, block PR promotion/merge readiness and surface failing conditions honestly.

## Verification Step
Verify `AT-16`: confirm a failing SonarQube Quality Gate deterministically blocks PR readiness (`VERIFICATION_FAILED` / `NEEDS_REVIEW`), and confirm Codebase Caretaker's own `main` branch passes SonarQube Cloud without custom gate dilution.

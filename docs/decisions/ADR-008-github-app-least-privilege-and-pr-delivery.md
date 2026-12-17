# ADR-008: Least-Privilege GitHub App & Branch-Only PR Delivery

- **Status:** Accepted (`Confirmed` integration model; manifest verification `OD-07` open)
- **Date:** 2026-12-17

## Context
Granting broad personal access tokens (PATs) or organization-wide OAuth scopes creates unacceptable blast radius for early-stage startups and violates least-privilege onboarding.

## Decision
1. Integrate exclusively via a **GitHub App** installed on **selected repositories by default** (`FR-01`, `FR-02`).
2. Separate read vs. write token minting:
   - Analysis/checkout receives short-lived tokens scoped to `contents:read` for a single `github_repo_id`.
   - `PR Publisher` mints short-lived `contents:write` + `pull_requests:write` tokens **only** after `verification_run.status == PASSED` and Policy Engine clearance.
3. Hard-block any push targeting `default_branch` (`AT-08`) and never merge PRs automatically (`Confirmed`).
4. Verify exact GitHub App API permissions during Milestone M1 (`OD-07`).

## Consequences
- **Positive:** Narrow blast radius, auditable bot attribution on PRs, clean HMAC webhook support.
- **Negative:** Requires GitHub App registration, `.pem` secret management, and installation callback handling.

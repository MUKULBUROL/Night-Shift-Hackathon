# ADR-004: Hybrid Deterministic + LLM Orchestration State Machine

- **Status:** Accepted (`Confirmed` product & architecture direction; analyzer selection `OD-06` open)
- **Date:** 2026-12-17

## Context
Pure static linters produce noisy findings without fixing them; pure autonomous LLM loops hallucinate file paths, expand scope unsafely, or falsely declare tests passing.

## Decision
Implement an explicit **deterministic state machine** (`QUEUED` → `PREPARING` → `CHECKING_OUT` → `ANALYZING` → `PRIORITIZING` → `PLANNING` → `EDITING` → `VERIFYING` ↔ `RECOVERING` → `PUBLISHING` → `COMPLETED` / `NEEDS_REVIEW` / `FAILED` / `CANCELLED`) where:
1. Deterministic tools (`OD-06`: e.g., SpotBugs, PMD, Checkstyle, Maven/Gradle, JaCoCo) gather baseline facts and run all verification gates.
2. LLMs run only as bounded, schema-validated components for contextual diagnosis, remediation planning, and patch generation.
3. Policy gating, priority scoring, diff validation, and PR publication are 100% deterministic.

## Consequences
- **Positive:** Reproducible runs, strict safety boundaries, zero unverified PRs, easy auditability.
- **Negative:** Requires designing clear JSON schemas and running a small analyzer POC (`OD-06`) to calibrate rule noise on the Java demo repository.

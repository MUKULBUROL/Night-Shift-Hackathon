# ADR-007: Provider-Neutral LLM Gateway & Structured Output Validation

- **Status:** Accepted (`OD-04` Locked for MVP in Phase 0)
- **Date:** 2026-12-17

## Context
Relying on raw provider SDK calls scattered across orchestrator modules makes model upgrades, token metering, prompt versioning, secret redaction, and schema validation brittle.

## Decision
Route **all** LLM interactions exclusively through `LLMGateway` inside the Control Plane (`AI_AGENT_ARCHITECTURE.md §4`):
1. Enforce secret redaction before sending any code context externally.
2. Require explicit customer consent (`workspaces.llm_consent_granted = true`).
3. Validate every model output against strict JSON Schemas (`additionalProperties: false`) and grounded repository file paths.
4. Meter every call into `usage_records` and enforce per-run token caps.
5. Use **Gemini API** (`OD-04` locked for MVP) as the primary provider behind `LLMGateway`, keeping the provider swappable via adapter configuration without touching `domain` or `agent` state logic.

## Consequences
- **Positive:** Zero vendor lock-in, centralized cost controls, deterministic rejection of malformed model outputs.
- **Negative:** Requires maintaining versioned prompt templates and JSON schemas in `agent-assets/`.

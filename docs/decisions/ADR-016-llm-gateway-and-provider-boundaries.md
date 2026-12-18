# ADR-016: Existing LLMGateway, Prompt Scrubbing, Consent, and Workspace Budgets

- **Status:** Accepted (Approved by Product Owner 2026-12-18)
- **Date:** 2026-12-18
- **Amends / Extends:** [ADR-007](ADR-007-llm-provider-abstraction-and-context.md)
- **Related Open Decisions:** `OD-04`, `OD-08`

## Context

In M5, Codebase Caretaker implemented a verified Python `LLMGateway` (`packages/agent_orchestrator/gemini_gateway.py`, `mock_llm.py`, `scrubber.py`, `validation.py`, `enrichment.py`) featuring provider neutrality, mandatory `workspaces.llm_consent_granted` checks, secret redaction (`scrubber.py`), strict JSON Schema validation, per-scan caps (`llm_max_requests_per_scan`, `llm_max_tokens_per_scan`), and `UsageRecord` persistence.

With Omega ([ADR-009](ADR-009-omega-execution-ownership.md)) and Tirion ([ADR-011](ADR-011-tirion-supervised-coding-worker.md)) entering the architecture, three runtimes can consume models: (1) Python `LLMGateway`, (2) Omega runtime agents (`Planner`, `Triage`, `Morning Reporter`), and (3) Tirion CLI (`Solver` coding worker inside `caretaker-sandbox-tirion`). Without unified governance, prompts could bypass scrubbing/consent, raw provider API keys could leak into Tirion containers, and workspace token budgets could be bypassed.

## Decision (Proposed for Approval)

Enforce **centralized Control-Plane LLM governance** across all three runtimes without deleting M5's `LLMGateway`:

1. **Consent Enforcement (`workspaces.llm_consent_granted`):**
   - Checked deterministically in Control Plane before **any** scan enrichment (`SKIPPED_NO_CONSENT`), **any** Omega LLM workflow step, or **any** Tirion code-gen launch (`POLICY_BLOCKED` / `NEEDS_REVIEW`).
   - Re-verified on every outbound request at the Control-Plane LLM Proxy layer.
2. **Prompt Scrubbing Across Python, Omega, and Tirion:**
   - **Python (`LLMGateway`):** Continues using `scrubber.py` (`redact_secrets`, `sanitize_untrusted_value`, `<UNTRUSTED_REPOSITORY_DATA>` framing) for `DIAGNOSIS`, `PLAN`, and `RECOVER` structured inference.
   - **Omega Agents (`Planner`, `Triage`, `Morning Reporter`):** Do **not** hold raw upstream LLM keys or send raw unscrubbed repository files directly to external providers. Omega's `Planner` generates `RemediationPlan` via an authenticated Control-Plane `LLMGateway(task_type="PLAN")` tool step (`scrubber.py` + `RemediationPlanContract` Pydantic validation + `PolicyEvaluator` gate), resolving the earlier M6 open question. Any Omega-native model call (e.g., `Triage` / `Morning Reporter` summarization) runs only on already-scrubbed structured metadata/summaries or via the Control-Plane LLM Proxy.
   - **Tirion (`caretaker-sandbox-tirion`):** Protected by three layers: (a) secret files (`.env*`, `*.pem`, `*.key`) are blocked/absent in the staged workspace, (b) Tirion's built-in `[redaction]` (`enabled = true`, `reveal_prompting = "never_ask"`) and telemetry/trace opt-outs are locked ON in `$TIRION_HOME/config/user-settings.toml`, and (c) Tirion's `openai_compatible` `base_url` points to a **Control-Plane LLM Egress Proxy** (`http://control-plane-llm-proxy:.../v1`) using an ephemeral scoped proxy token—so the Control Plane scrubs outbound request payloads (`redact_secrets`) before forwarding to Gemini/OpenAI/Ollama, and **raw upstream LLM API keys never enter the Tirion container**.
3. **Unified Usage Tracking (`usage_records`):**
   - Control Plane persists `LLM_INPUT_TOKENS`, `LLM_OUTPUT_TOKENS`, and `SANDBOX_SECONDS` into PostgreSQL `usage_records` across all three emitters (Python `LLMGateway`, Omega internal LLM calls, and Tirion `result-json` / LLM Proxy telemetry).
   - Add an `idempotency_key` column/unique index on `usage_records` (in M6 migration `0002`, e.g., `usage:<agent_run_id>:<step>:<attempt>`) so Omega `SIGKILL` superstep replay never double-bills.
4. **Two-Tier Budget Enforcement (Per-Run + Workspace Quota):**
   - **Per-Run Caps:** `llm_max_requests_per_scan` (`20`), `llm_max_tokens_per_scan` (`100_000`), and Tirion `--max-model-requests` / `--timeout` (`300s`).
   - **Workspace Budgets:** Before dispatching any `LLMGateway` call, Omega LLM step, or Tirion session—and inside the Control-Plane LLM Proxy—query rolling workspace consumption from `usage_records` against configured workspace daily/monthly token & USD caps (`workspace_daily_token_limit`, `workspace_daily_cost_usd_limit`). Exceeding budget fails closed cleanly with `BUDGET_EXCEEDED` (`audit_events` logged, active run halted).

## Consequences

- **Positive:** Preserves 100% of M5 `LLMGateway` and existing tests; guarantees zero raw upstream LLM keys inside Tirion containers; enforces single-source consent, secret scrubbing, and workspace cost caps across Python, Omega, and Tirion.
- **Negative:** Requires adding a lightweight Control-Plane LLM Proxy endpoint (`/internal/v1/llm-proxy/...`) for Tirion `openai_compatible` traffic and adding `usage_records.idempotency_key` + workspace budget settings in M6 migration `0002`.

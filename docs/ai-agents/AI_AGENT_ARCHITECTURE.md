# AI & Agent Architecture: Codebase Caretaker

**Status:** Post-M5 Reconciled AI Orchestration & Safety Specification (`LLMGateway` M5 implemented; Omega Runtime, Supervised Tirion Worker, and SonarQube Gate `PROPOSED` in [ADR-009](../decisions/ADR-009-omega-execution-ownership.md)–[ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md))

---

## 1. Hybrid AI Strategy (`Confirmed`)

Codebase Caretaker uses a **Hybrid Orchestrator + Specialized Components** architecture that pairs deterministic engineering tools with bounded LLM reasoning:

- **Deterministic Tools Own:** Git checkout, language/build detection, AST/file inventory, static analysis (`Checkstyle`, `SpotBugs`, `PMD`), test execution (`Maven`/`Gradle`), coverage (`JaCoCo`), diff/path validation (`DIFF_POLICY`), secret scanning, priority score calculation, policy gating (`PolicyEvaluator`), **SonarQube Quality Gate** evaluation (`SONAR_QUALITY_GATE`), and GitHub PR API calls (`PRPublisher`).
- **Omega Durable Agent Runtime Owns (`PROPOSED` M6):** Multi-step workflow state & `after_superstep` checkpoints in PostgreSQL (`omega_studio.*`), Planner–Solver–Verifier coordination (`defineWorkflow` / `omega serve`), triage handoffs (`requireApproval`), Morning Report generation, and CLI subagent supervision (`SubagentSupervisor` → Control-Plane Tirion sandbox bridge, with zero Docker socket in Omega).
- **Tirion Coding Worker Owns (`PROPOSED` M7):** Bounded code + unit test generation (`tirion --in-process --ephemeral --shell-sandbox external --access-profile caretaker --prompt-permission-mode fail-on-ask --deny-tool shell --format result-json`) inside an isolated code-gen container strictly constrained to `RemediationPlan.allowed_paths`, `max_diff_lines`, and Control-Plane LLM Proxy scrubbing/budgets.
- **Control-Plane `LLMGateway` Owns (M5 Implemented):** Provider-neutral, secret-scrubbed, consent-checked, JSON-Schema-validated single-shot inference (such as M5 `DIAGNOSIS` finding enrichment).

**Core Rule (`Confirmed`):** Neither `LLMGateway`, Omega agents, nor Tirion are the authority for security policy, file permissions, or verification/quality-gate success.

---

## 2. Deterministic vs. LLM Decision Matrix

| Decision / Step | Owner | Why |
| --- | --- | --- |
| Which files exist & what build system is used | **Deterministic** | Fast, exact, immune to hallucination. |
| Whether a path is excluded or protected | **Deterministic Policy Engine** | Hard security boundary; never delegated to prompt instructions. |
| Priority score calculation | **Deterministic Formula** | Transparent, reproducible ranking ([LLD §4](../architecture/LLD.md)). |
| Finding eligibility (`ELIGIBLE` vs `NEEDS_REVIEW`) | **Deterministic Policy Engine** | Enforces `autonomy_policy` risk tiers and confidence thresholds. |
| Diagnosing subtle logic/exception/test gaps | **Hybrid (Tools + LLM)** | Tools catch structural patterns; LLM understands business/method intent. |
| Authoring `RemediationPlan` | **Omega Planner → `LLMGateway(task_type="PLAN")` + `PolicyEvaluator`** | Planner invokes Control-Plane `LLMGateway` (reusing `scrubber.py` & `RemediationPlanContract`); `PolicyEvaluator` validates deterministically ([ADR-016](../decisions/ADR-016-llm-gateway-and-provider-boundaries.md)). |
| Generating bounded code & test edits | **Tirion CLI (`SubagentSupervisor`)** | Supervised headless execution inside isolated workspace container (`tirion --prompt ... --format result-json`). |
| Plan & diff compliance validation | **Deterministic Validator (`DIFF_POLICY`)** | Verifies schema, `allowed_paths`, `max_diff_lines`, and zero secrets before offline verification. |
| Whether tests/build/SonarQube passed | **Deterministic `VerificationRunner` + SonarQube** | Only actual `exit_code == 0` and `SONAR_QUALITY_GATE == PASSED` count; LLM/Tirion claims ignored. |
| Whether to retry (`RECOVERING`) or stop | **Deterministic Orchestrator** | Enforces `max_recovery_retries` and forbids retrying policy/auth errors. |
| Branch push & PR publication | **Deterministic PR Publisher** | Only executes after `verification_run.status == PASSED`. |

---

## 3. Specialized Agent Component Contracts

| Component | Inputs | Outputs (Schema-Validated) | Constraints |
| --- | --- | --- | --- |
| **Repository Analyst** | File tree, `pom.xml`/`build.gradle`, key class signatures (excluding secrets/generated dirs) | `RepoMap` (modules, packages, Spring controllers/services/repositories, test patterns) | Read-only; token-budgeted context. |
| **Diagnosis Component** | `RepoMap`, deterministic analyzer output, bounded source slices | `CandidateFinding[]` (`category`, `title`, `file_path`, `lines`, `confidence`, `rationale`) | Must cite real existing `file_path` and line range; dropped if hallucinated. |
| **Prioritization Component** | Deduplicated `Finding[]`, `autonomy_policy`, `exclusion_rules` | Ranked findings with `priority_score` + `score_breakdown` | Pure deterministic computation. |
| **Planning Component** | Selected `Finding`, relevant source/test slices, `autonomy_policy` | `RemediationPlan` JSON ([LLD §5](../architecture/LLD.md)) | Cannot expand beyond policy `max_files_per_pr` or touch `prohibited_paths`. |
| **Remediation Component** | Approved `RemediationPlan`, exact file contents of `allowed_paths`, optional failure log on retry | Unified diff / file edit operations for `allowed_paths` only | Cannot execute arbitrary host commands or touch unlisted files. |
| **Verification Component** | Sandbox worktree + `RemediationPlan` | `VerificationRun` + `VerificationCheck[]` | Pure deterministic execution inside sandbox. |

---

## 4. Model-Provider Abstraction (`LLMGateway`)

To prevent vendor lock-in while keeping primary MVP provider as an explicit `Open Decision` ([ADR-007](../decisions/ADR-007-llm-provider-abstraction-and-context.md)):

```python
# Illustrative Provider-Neutral Interface Contract
class LLMGateway:
    def generate_structured(
        self,
        task_type: Literal["REPO_MAP", "DIAGNOSIS", "PLAN", "PATCH", "RECOVER"],
        prompt_version: str,
        system_instructions: str,
        untrusted_context: dict,
        output_json_schema: dict,
        max_input_tokens: int,
        max_output_tokens: int,
        temperature: float = 0.0,
    ) -> LLMResult:
        """
        1. Redacts secret patterns in untrusted_context before dispatch.
        2. Enforces per-run token & cost budgets.
        3. Calls configured primary provider (with optional fallback if enabled).
        4. Validates response against output_json_schema; retries schema fix <= 1 time.
        5. Emits UsageRecord (input_tokens, output_tokens, model, latency, cost_usd).
        """
```

- **Prompt Versioning:** All system prompts live under version control (`agent-assets/prompts/<task>/<version>.md`), and `agent_runs` logs the `prompt_version` + `model` used for every step.
- **No Hidden Chain-of-Thought Storage:** Store structured rationales, decisions, and tool evidence; do not stream raw internal reasoning tokens to the dashboard.

---

## 5. Context Construction & Token Budget Strategy

1. **Deterministic Filtering First:** Exclude `target/`, `build/`, `.git/`, `node_modules/`, lockfiles, binary assets, and any user-configured `exclusion_rules` before building context.
2. **Secret Scrubbing Before Prompting:** Run secret patterns over any file snippet before sending to `LLMGateway`. If a secret is detected in source, redact `[REDACTED_SECRET]` and flag appropriately.
3. **Hierarchical Retrieval (`Proposed Default` Budgets):**
   - *Repo Map:* Directory tree + build manifest + Spring stereotypes (`@RestController`, `@Service`, `@Repository`) compressed into a compact index (`<= 6k tokens`).
   - *Diagnosis Slice:* Target class + direct collaborators/interfaces + corresponding `*Test.java` (`<= 16k tokens` per batch).
   - *Remediation Slice:* Full text of `allowed_paths` + relevant domain exceptions/DTO signatures (`<= 24k tokens`).
4. **Path Grounding Check:** Any finding or plan citing a `file_path` not present in the exact `commit_sha` inventory is discarded immediately.

---

## 6. Tool Execution Permissions

The LLM never executes raw shell commands. All actions pass through the Orchestrator's allowlisted adapter layer:

| Tool / Action | Allowed in Scan? | Allowed in Remediation? | Enforcement |
| --- | --- | --- | --- |
| `read_file(path, start, end)` | Yes (non-excluded) | Yes | Path traversal & secret-file (`.env`, `*.pem`) blocklist enforced deterministically. |
| `search_code(query, glob)` | Yes | Yes | Runs inside sandbox workspace; bounded result count. |
| `run_static_analyzer(profile)` | Yes | Yes (verification) | Fixed command template; no arbitrary shell flags from LLM. |
| `run_tests(test_selector)` | Baseline only | Yes (verification) | Strict regex on `test_selector` (`^[A-Za-z0-9_.*#$]+$`); prevents command injection. |
| `apply_patch(allowed_paths, diff)` | **No** | Yes | Rejected if any file is outside `plan.allowed_paths` or exceeds `max_diff_lines`. |
| `git_push_and_create_pr(...)` | **No** | **PR Publisher only** | Never exposed as an LLM tool; triggered deterministically after `VerificationRun == PASSED`. |

---

## 7. Confidence, Risk Scoring & Human Escalation Rules

### 7.1 Risk Tiers (`Confirmed` Autonomy Boundaries)

- **`LOW` Risk (Autonomous Eligible):** Localized code quality cleanup (dead private method, duplicate helper inside one class), adding missing unit tests without modifying production behavior, simple null/argument guard with clear test coverage.
- **`MEDIUM` Risk (Eligible Only If Policy Permits + Verified + Disclosed):** Multi-file refactoring within bounded `max_files_per_pr`, exception-handling normalization across service boundaries. PR explicitly carries a Medium-Risk Disclosure banner.
- **`HIGH` Risk (Never Auto-Applied in MVP → `NEEDS_REVIEW`):** Database schema/migration changes, auth/security-sensitive code, build file (`pom.xml`/`build.gradle`) changes, public API contract breaking changes, or edits exceeding `max_files_per_pr` / `max_diff_lines`.

### 7.2 Confidence Calibration Rule

- Present confidence in the UI as calibrated buckets (`HIGH`, `MEDIUM`, `LOW`) rather than misleading precision (e.g., `0.873`) until evaluated against the seeded benchmark dataset ([METRICS_AND_EVALUATION.md](../product/METRICS_AND_EVALUATION.md)).
- Findings below the policy confidence threshold (`Proposed Default: < 0.70` for `RELIABILITY`) are never queued for autonomous remediation.

### 7.3 Mandatory Human Escalation (`NEEDS_REVIEW`) Triggers

The Orchestrator **must** stop and transition to `NEEDS_REVIEW` whenever:

1. Finding or plan falls into `HIGH` risk or touches security/auth/migration/dependency files.
2. Required fix exceeds `max_files_per_pr` or `max_diff_lines`.
3. Baseline tests already fail on `source_commit_sha` (cannot isolate whether failure is pre-existing or caused by patch).
4. Verification cannot run required tests (`VERIFICATION_INCOMPLETE`).
5. Bounded recovery (`RECOVERING`) determines the fix requires widening `allowed_paths`.
6. Low confidence or ambiguous domain behavior where multiple incompatible interpretations exist.

---

## 8. Prompt & Output Validation Pipeline

1. **Strict JSON Schema Validation:** All structured LLM outputs (`CandidateFinding`, `RemediationPlan`, `PatchProposal`) are validated using strict JSON Schema (`additionalProperties: false`).
2. **Semantic Sanity Checks:**
   - Verify `start_line <= end_line` and lines exist in target file.
   - Verify `allowed_paths` are non-empty, exist in repo (or are new test files under `src/test/**`), and contain zero `exclusion_rules` matches.
   - Verify unified diff parses cleanly and applies with zero fuzz/rejects in sandbox.
3. **Failure Handling:** On schema validation failure, retry once with the exact validation error message (`temperature = 0`). On second failure, transition cleanly to `FAILED` (`INVALID_MODEL_OUTPUT`)—never execute unvalidated patches.

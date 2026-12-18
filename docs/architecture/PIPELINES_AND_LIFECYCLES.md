# Pipelines and Lifecycles: Analysis & Remediation

**Status:** Post-M5 Reconciled Specification (M5 Analysis Pipeline implemented in Python; Target `M6`–`M8` sequences integrate Omega durable checkpoints, Tirion worker, and SonarQube Quality Gate)

---

## 1. Repository Analysis Pipeline

The Repository Analysis Pipeline runs inside an ephemeral sandbox against an exact `commit_sha` to produce normalized, deduplicated findings and reproducible health indicators.

```mermaid
sequenceDiagram
    participant API as Control Plane API
    participant W as ARQ / Omega Workflow
    participant GH as GitHub API
    participant SBX as DockerSandboxAdapter
    participant AE as Analysis Engine
    participant SQ as SonarQube MCP/API
    participant LLM as LLMGateway
    participant DB as PostgreSQL

    API->>W: Enqueue & start Omega scan workflow (idempotency_key)
    W->>DB: Persist QUEUED & after_superstep checkpoint
    W->>SBX: Provision --network=none sandbox
    W->>GH: Mint short-lived read-only installation token
    W->>SBX: Checkout pinned commit_sha via egress-proxy
    SBX->>AE: Detect language/build (pom.xml / build.gradle)
    AE->>SBX: Run SpotBugs/PMD/Checkstyle/JaCoCo & structural checks
    SBX-->>AE: Raw tool outputs + redacted file inventory
    AE->>LLM: Bounded contextual enrichment (consent + budget checked)
    LLM-->>AE: Structured enrichment (JSON validated)
    W->>SQ: Fetch open SonarQube issues (if connected)
    W->>DB: Idempotent upsert Finding & FindingOccurrence + checkpoint
    W->>SBX: Destroy sandbox unconditionally
```

### Stage-by-Stage Contracts

| Stage | Inputs | Outputs | Deterministic vs. LLM | Failure / Fallback |
| --- | --- | --- | --- | --- |
| **1. Snapshot & Checkout** | `repo_url`, `commit_sha`, short-lived read token | Clean detached worktree at `commit_sha` | 100% Deterministic | Invalid SHA / permission error → `FAILED` (`GITHUB_PERMISSION_DENIED`) |
| **2. Repo Reconnaissance** | File tree, `pom.xml` / `build.gradle`, `src/main` vs `src/test` | `RepoProfile` (Java version, build tool, modules, test runner, excluded paths) | 100% Deterministic | No Maven/Gradle/Java build → `REPOSITORY_UNSUPPORTED` |
| **3. Static & Test Baseline** | `RepoProfile`, `exclusion_rules` | Raw tool findings, baseline test/compile status, coverage (if JaCoCo present) | 100% Deterministic | Tool timeout → partial findings flagged `ANALYSIS_TIMEOUT` |
| **4. Contextual Diagnosis** | `RepoProfile`, bounded AST/code slices, static tool hints | Candidate `RELIABILITY` & `TESTING` findings with confidence & rationale | LLM + JSON Schema Validator | Schema invalid / provider down → keep deterministic findings only; mark partial |
| **5. Normalization & Dedupe** | Raw static + LLM findings | Canonical `Finding` + `FindingOccurrence` rows (`rule_id`, `file_path`, `lines`) | 100% Deterministic | Malformed paths (outside repo / excluded) dropped |
| **6. Prioritization & Gating** | `Finding[]`, `autonomy_policy`, `exclusion_rules` | Ranked `priority_score`, `eligibility_status` (`ELIGIBLE`, `NEEDS_REVIEW`, `EXCLUDED`) | 100% Deterministic | Ambiguous/high-risk items marked `NEEDS_REVIEW` |

---

## 2. Remediation Lifecycle

Once a finding is selected (automatically by policy or manually by an authorized user), the Remediation Lifecycle executes a strictly bounded change-verify-deliver loop:

```mermaid
sequenceDiagram
    participant OM as Omega Workflow (Planner/Solver/Verifier)
    participant PE as PolicyEvaluator
    participant TSBX as Tirion Code-Gen Container
    participant VSBX as Offline Verification Sandbox
    participant VE as VerificationRunner
    participant SQ as SonarQube Quality Gate
    participant GH as GitHub API
    participant DB as PostgreSQL

    OM->>PE: Check finding eligibility & autonomy_policy
    alt Not Eligible / High Risk
        PE-->>OM: Block (NEEDS_REVIEW) + Omega HITL interrupt
        OM->>DB: Persist NEEDS_REVIEW + checkpoint + audit_event
    else Eligible
        OM->>PE: Generate & validate RemediationPlan (allowed_paths, bounds)
        OM->>DB: Save workflow.checkpointed (after_superstep)
        OM->>TSBX: Supervise Tirion (--prompt, allowed_paths only, no GH/DB secrets)
        TSBX-->>OM: Unified diff + result-json usage
        OM->>DB: Save checkpoint + UsageRecord
        OM->>VSBX: Checkout source_sha & apply DIFF_POLICY-validated diff
        OM->>VE: Run DIFF_POLICY -> SECRET_SCAN -> STATIC -> TESTS -> BUILD
        alt Verification FAILS & retries < max
            OM->>TSBX: Bounded RECOVERING repair (redacted logs, same allowed_paths)
            OM->>VE: Re-run offline verification pipeline
        else Offline Verification PASSES
            OM->>GH: Push caretaker/{id}-{slug} (short-lived write token)
            OM->>SQ: Poll SONAR_QUALITY_GATE on PR/branch
            alt SonarQube Quality Gate PASSED
                OM->>GH: Open / mark PR ready with evidence + SonarQube status
                OM->>DB: Persist pull_requests, COMPLETED, checkpoint, audit_event
            else SonarQube Quality Gate FAILED
                OM->>DB: Block promotion -> NEEDS_REVIEW / FAILED (never weaken gate)
            end
        else Verification FAILS & retries exhausted
            OM->>DB: Persist FAILED + redacted logs
        end
        OM->>TSBX: Destroy Tirion container unconditionally
        OM->>VSBX: Destroy Verification container unconditionally
    end
```

### Pull Request State Synchronization Lifecycle
- After PR creation (`pull_requests.state = OPEN`), GitHub `pull_request` webhooks (`closed`, `merged`, `reopened`) update `pull_requests.state` and `findings.status` (`FIXED` when merged).
- Caretaker **never** pushes additional commits onto a PR after a human adds commits unless an explicit future re-run workflow is triggered; in the MVP, PRs are one-shot verified deliverables.
- If a PR is closed without merging, Caretaker records the outcome for `Acceptance Rate` analytics and does **not** immediately re-open an identical PR for the same `(finding_id, commit_sha)` unless the user explicitly resets it.

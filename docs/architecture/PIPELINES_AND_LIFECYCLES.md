# Pipelines and Lifecycles: Analysis & Remediation

**Status:** Baseline Architecture Specification

---

## 1. Repository Analysis Pipeline

The Repository Analysis Pipeline runs inside an ephemeral sandbox against an exact `commit_sha` to produce normalized, deduplicated findings and reproducible health indicators.

```mermaid
sequenceDiagram
    participant API as Control Plane API
    participant W as Orchestrator Worker
    participant GH as GitHub API
    participant SBX as Isolated Sandbox
    participant AE as Analysis Engine
    participant LLM as LLM Gateway
    participant DB as PostgreSQL

    API->>W: Enqueue repository.scan.requested
    W->>DB: Transition scan_run -> PREPARING
    W->>SBX: Provision sandbox (CPU/RAM/disk/no-egress-secrets)
    W->>GH: Mint short-lived read-only installation token
    W->>SBX: Checkout pinned commit_sha (shallow clone)
    W->>DB: Transition -> ANALYZING
    SBX->>AE: Detect language/build (pom.xml / build.gradle)
    AE->>SBX: Run deterministic tools (AST/SpotBugs/PMD/Checkstyle/Test discovery)
    SBX-->>AE: Raw tool outputs + redacted file inventory
    AE->>LLM: Bounded contextual diagnosis (untrusted repo snippets + schema)
    LLM-->>AE: Structured candidate findings (JSON validated)
    AE->>DB: Normalize, deduplicate & score findings
    W->>DB: Compute baseline metrics & mark scan_run COMPLETED
    W->>SBX: Destroy sandbox & revoke token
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
    participant W as Orchestrator Worker
    participant PE as Policy Engine
    participant LLM as LLM Gateway
    participant SBX as Isolated Sandbox
    participant VE as Verification Engine
    participant GH as GitHub API
    participant DB as PostgreSQL

    W->>PE: Check finding eligibility & autonomy_policy
    alt Not Eligible / High Risk
        PE-->>W: Block (NEEDS_REVIEW)
        W->>DB: Persist NEEDS_REVIEW + audit_event
    else Eligible
        W->>LLM: Generate structured RemediationPlan
        LLM-->>W: Plan JSON (allowed_paths, checks, bounds)
        W->>PE: Validate Plan against policy & exclusions
        W->>SBX: Provision fresh sandbox at source_commit_sha
        W->>LLM: Generate constrained diff for allowed_paths
        W->>SBX: Apply patch in worktree
        W->>VE: Run DIFF_POLICY -> SECRET_SCAN -> STATIC -> TESTS -> BUILD
        alt Verification FAILS & retries < max
            W->>LLM: Provide redacted failure output (RECOVERING)
            W->>SBX: Apply repair diff (same allowed_paths)
            W->>VE: Re-run full verification pipeline
        else Verification PASSES
            W->>GH: Mint short-lived write token (contents:write, pull_requests:write)
            W->>GH: Push branch caretaker/{id}-{slug} & open PR with evidence
            W->>DB: Persist pull_request, COMPLETED, audit_event
        else Verification FAILS & retries exhausted
            W->>DB: Persist FAILED + redacted logs
        end
        W->>SBX: Unconditional sandbox.cleanup
    end
```

### Pull Request State Synchronization Lifecycle
- After PR creation (`pull_requests.state = OPEN`), GitHub `pull_request` webhooks (`closed`, `merged`, `reopened`) update `pull_requests.state` and `findings.status` (`FIXED` when merged).
- Caretaker **never** pushes additional commits onto a PR after a human adds commits unless an explicit future re-run workflow is triggered; in the MVP, PRs are one-shot verified deliverables.
- If a PR is closed without merging, Caretaker records the outcome for `Acceptance Rate` analytics and does **not** immediately re-open an identical PR for the same `(finding_id, commit_sha)` unless the user explicitly resets it.

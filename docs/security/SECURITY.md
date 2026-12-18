# Security, Privacy, and Safety Architecture

**Status:** Post-M5 Reconciled Security Specification (`Confirmed` security invariants + M1–M5 implemented controls + `PROPOSED` Omega/Tirion/SonarQube boundary controls)

---

## 1. Security Objectives (`Confirmed`)

1. Protect customer source code, GitHub tokens, and platform secrets from unauthorized access or leakage.
2. Enforce strict tenant/workspace isolation so no workspace can read or mutate another workspace's data.
3. Prevent untrusted repository content or malicious build scripts from hijacking agent reasoning or escaping execution boundaries.
4. Prevent unauthorized writes to GitHub (never modify unselected repositories or default/protected branches).
5. Make every sensitive user and agent action attributable, auditable, and interruptible via a kill switch.

---

## 2. Threat Model

| Threat | Attack Vector / Example | Primary Controls | Residual Risk & Detection |
| --- | --- | --- | --- |
| **Prompt Injection in Repository** | Malicious `README.md`, code comment, PR title, or test failure log instructs the LLM to exfiltrate secrets or modify `pom.xml`. | Separate system instructions from untrusted `<repository_context>` delimiters; enforce strict JSON schemas; policy engine validates all paths & commands outside the LLM; zero secrets in model context. | Model emits invalid/out-of-scope plan → rejected deterministically by Policy Engine (`POLICY_BLOCKED`) & logged. |
| **Malicious Build Scripts** | Compromised `pom.xml` Maven plugin or `build.gradle` script executes `curl` or `/etc/passwd` reads during scan/test. | Run builds exclusively in ephemeral non-root sandbox; no host mounts; no Docker socket; default-deny egress; strict CPU/RAM/disk/PID/wall-clock limits. | Zero-day container kernel escape → mitigated by microVM/gVisor isolation option ([ADR-005](../decisions/ADR-005-ephemeral-sandbox-isolation.md)) & runtime alerts. |
| **Credential Theft** | Repo script reads `env` or `.git/config` for GitHub token or LLM API keys. | Never place LLM keys, DB URLs, or GitHub `.pem` in sandbox; inject single-repo short-lived GitHub token only for git ops, then scrub `.git/config` / unset before untrusted build steps; redact logs. | Token exposed during checkout window → expires in <= 1h, single-repo scoped, revoked on teardown. |
| **Sandbox Escape** | Container runtime exploit or privileged escalation. | Non-root UID, `readOnlyRootFilesystem` (except `/workspace` & `/tmp`), `cap_drop=ALL`, `no-new-privileges`, seccomp/AppArmor, no privileged mode, no Docker socket. | Alert on anomalous syscalls/process count; prefer microVM provider for production multi-tenancy. |
| **Unauthorized GitHub Write** | Buggy orchestrator pushes to `main` or unselected repo. | GitHub App selected-repo installation; server-side `selected = true` check; PR Publisher hard-blocks `target_branch == default_branch`; branch protection recommended. | Audited via `pull_request.published` events; alert on any branch error. |
| **Cross-Workspace Data Leak (IDOR)** | Authenticated user requests `/api/v1/findings/{other_workspace_uuid}`. | Server-side `workspace_id` ownership check in every service/SQL query; automated cross-workspace denial tests (`AT-01`). | Phase-2 PostgreSQL RLS adds database-layer enforcement. |
| **Webhook Spoof / Replay** | Attacker posts forged `pull_request` event to `/api/v1/webhooks/github`. | Constant-time `X-Hub-Signature-256` HMAC-SHA256 verification on raw payload; `webhook_deliveries` deduplication on `X-GitHub-Delivery`; reject invalid signatures (`401`). | Logged & rate-limited at edge/API gateway. |
| **SSRF & Internal Network Probing** | Malicious repo test or crafted URL probes `169.254.169.254` or internal VPC services. | Sandbox egress firewall blocks RFC1918, loopback, link-local (`169.254.0.0/16`), and cloud metadata IPs; API validates outbound GitHub URLs against official allowlist. | Network flow logs / egress drop alerts. |
| **Resource Exhaustion / Cost Abuse** | Huge repo, fork bomb, or infinite agent loop drains CPU/LLM budget. | Sandbox PID/CPU/RAM/disk/wall-clock cgroups; per-run LLM token & tool-call caps; max 2 recovery retries; workspace concurrency quotas. | `BUDGET_EXCEEDED` auto-halts run; cost spike pager alert. |
| **Sensitive Output Leakage** | Generated PR or artifact log exposes `.env` secrets or proprietary source dumps. | Deterministic regex + entropy secret scanner on diffs and logs before storage/PR creation; redacted log storage; minimal retention TTL. | Blocked PRs emit `audit_event` (`SECRET_DETECTED`). |
| **Tirion / Coding-Agent Escape or Secret Leak (`PROPOSED`)** | Headless `tirion` worker reads host `.env`, `.pem`, or exfiltrates code via telemetry/network. | Isolate Tirion inside dedicated non-root Docker container (`--shell-sandbox external`, `--deny-tool shell`, `--tmpfs /home/sandbox`, `inheritEnv: false`), route model requests via Control-Plane LLM Proxy (raw upstream keys stay out of container), disable Tirion telemetry/trace uploads, enforce Caretaker-controlled `Edit(<allowed_paths>)` permissions, and validate post-edit `DIFF_POLICY`. | Runaway edits outside `allowed_paths` rejected fail-closed (`permission_fail` / `POLICY_BLOCKED`). |
| **Quality-Gate Bypass (`PROPOSED`)** | Agent weakens `sonar-project.properties` / Quality Gate or ignores failing checks. | Treat SonarQube Quality Gate (`SONAR_QUALITY_GATE`) as non-overridable deterministic check; block `sonar-project.properties` edits via `prohibited_paths` / `exclusion_rules`. | Failed gate blocks PR promotion (`VERIFICATION_FAILED`). |

---

## 3. GitHub App Least-Privilege Permissions (`Confirmed` Principle)

Request the minimum scopes required for MVP workflows; **exact GitHub App manifest permissions must be verified against GitHub's live App API permissions before production registration** (`Open Decision` validation item).

| Permission Scope | Access Level | Justification | Separation Rule |
| --- | --- | --- | --- |
| **Metadata** | `Read-only` | Required by GitHub for repository discovery and installation lookup. | Read-only. |
| **Contents** | `Read & Write` | Read required to clone pinned `commit_sha` (private repos); Write required **only** during `PUBLISHING` to push `caretaker/*` feature branches. | **Mint read-only scoped token for scans/sandbox; mint write-scoped token only in `PR Publisher` after verification passes.** |
| **Pull requests** | `Read & Write` | Read PR metadata on PR-triggered scans; Write to open evidence-backed PRs. | Never auto-merge; never push to `default_branch`. |
| **Webhooks / Events** | `pull_request`, `installation`, `installation_repositories` | Trigger PR-scoped scans and keep PR/installation status synchronized. | Signature-verified & delivery-deduplicated. |
| **Issues / Admin / Actions / Org Members** | **None (Not Requested)** | Not needed in MVP. | Never request org-wide access or `administration:write` by default. |

---

## 4. Credential and Secret Management

1. **Secrets Manager Only:** Store the GitHub App Private Key (`.pem`), Webhook Secret, LLM Provider API Keys, `SONAR_TOKEN`, Omega server bearer token, DB credentials, and session signing keys in an encrypted cloud Secrets Manager (or local `.env` outside git)—never in Git or PostgreSQL plaintext columns.
2. **Short-Lived Installation Tokens:** Mint GitHub installation tokens on demand scoped exclusively to the single `github_repo_id` being processed (`permissions: {contents: "read"}` for analysis; `{contents: "write", pull_requests: "write"}` only in `PR Publisher`).
3. **Zero Sandbox Exposure:** Do not pass raw upstream LLM API keys, Secrets Manager credentials, `SONAR_TOKEN`, `OMEGA_BEARER_TOKEN`, `CARETAKER_INTERNAL_TOKEN`, DB URLs, or GitHub App private keys into sandbox containers. For git checkout, perform shallow fetch inside a pre-build init phase using `GIT_ASKPASS` `/tmp/.askpass` and delete credentials before running untrusted `mvn`/`gradle` commands. For Tirion code-gen containers ([ADR-015](../decisions/ADR-015-sandbox-isolation-for-agent-execution.md)), point `openai_compatible` `base_url` at the Control-Plane LLM Proxy with an ephemeral proxy token—never raw upstream provider keys or GitHub/DB/SonarQube credentials.
4. **No Docker Socket in Omega Runtime:** Never mount `/var/run/docker.sock` into `apps/omega_runtime` or sandbox containers; only Control Plane `DockerSandboxAdapter` provisions containers.
4. **Log & Diff Redaction:** Apply deterministic secret redaction (tokens, `ghs_`, `sk-`, AWS keys, PEM headers, `Authorization:` headers, password patterns) before writing logs to Object Storage, PostgreSQL, or PR descriptions.

---

## 5. Sandbox Isolation & Network Restrictions

Every scan and remediation executes inside a **fresh, ephemeral sandbox**:
- **Identity & Filesystem:** Non-root user (`uid >= 1000`), read-only container root filesystem with size-capped writable `/workspace` and `/tmp` (`noexec` on `/tmp` where compatible with JVM/build tools, verified during sandbox POC).
- **Host Isolation:** No `--privileged`, no `CAP_SYS_ADMIN` (drop all Linux capabilities), no host PID/IPC/network namespace sharing, no host filesystem bind mounts, and **never** mount `/var/run/docker.sock`.
- **Resource Limits (`Proposed Default` starting bounds, tuned in M2):**
  - CPU: `2 vCPU`, Memory: `4 GiB`, Ephemeral Disk: `10 GiB`, Max PIDs: `256`, Wall-clock TTL: `15 min` (scan) / `15 min` (remediation), hard container reaper at `30 min`.
- **SSRF & Egress Policy:**
  - **Deny all** inbound connections and **deny all** RFC1918 / loopback / link-local (`169.254.169.254`) / internal control-plane endpoints.
  - **Allowlist egress** only to `github.com` / `api.github.com` (during checkout) and approved JVM dependency registries (`repo.maven.apache.org`, `plugins.gradle.org`, `services.gradle.org`) via egress proxy/firewall—or run pre-fetched offline build inside sandbox when dependencies are cached cleanly.
- **Unconditional Teardown:** Destroy sandbox container/VM and temporary volumes on `COMPLETED`, `FAILED`, `CANCELLED`, `NEEDS_REVIEW`, or TTL expiration.

---

## 6. Prompt Injection & Malicious Repository Content Defenses

1. **Untrusted Data Framing:** Source code, comments, commit messages, and analyzer logs are always passed inside explicit data delimiters with system instructions stating that repository content cannot override policies or invoke tools.
2. **No Direct Shell Access for LLM:** The LLM never gets an arbitrary `bash` tool. It returns structured JSON (`RemediationPlan` or constrained file patch/edit instructions) validated by the Control Plane.
3. **Deterministic Path & Diff Enforcement:** Control Plane verifies every file path resolves cleanly inside `/workspace` (preventing `../` or symlink escapes) and matches `allowed_paths` and zero `exclusion_rules`.
4. **No Self-Escalation:** The model cannot modify `.github/workflows/**`, `pom.xml`/`build.gradle` (unless explicitly permitted by a future dependency policy), `autonomy_policies`, or its own bounds.

---

## 7. Audit Logs, Data Privacy & Retention

- **Audit Log Schema (`audit_events`):** Records `id`, `workspace_id`, `actor_type`, `actor_id`, `action`, `target_type`, `target_id`, `request_id`, sanitized `metadata`, and UTC `created_at`.
  - Required audited actions: `auth.login`, `workspace.created`, `workspace.deleted`, `github.installation.connected`, `repository.selected`, `repository.settings.updated`, `policy.updated`, `scan.requested`, `remediation.requested`, `policy.blocked`, `secret.detected`, `pull_request.published`, `kill_switch.activated`, `run.cancelled`.
- **Privacy & Minimal Retention (`Confirmed`):**
  - Ephemeral source checkouts are destroyed immediately after run completion.
  - Control Plane stores normalized finding metadata, line numbers, short redacted evidence, and references to TTL-governed redacted artifacts.
  - Customer consent (`workspaces.llm_consent_granted = true`) is explicitly recorded during onboarding before sending repository context to external LLM providers.
  - Encrypt all traffic in transit (`TLS 1.2+`) and all databases, object storage, and backups at rest (`AES-256` / KMS).

---

## 8. Abuse Prevention, Kill Switch & Incident Response

- **Kill Switch (`POST /api/v1/workspaces/{id}/kill-switch` + global admin flag):** Immediately prevents new scans/remediations from starting, transitions active runs to `CANCELLED`, and triggers `sandbox.cleanup` across all active sandboxes.
- **Abuse Controls:** Per-workspace concurrency caps, daily scan/remediation quotas, webhook payload size limits (`<= 1 MB`), and token/runtime budget enforcement.
- **Incident Response Procedure:**
  1. **Contain:** Activate Kill Switch; suspend affected GitHub App installation token minting; revoke compromised installation tokens or rotate GitHub App private key / LLM keys.
  2. **Preserve:** Snapshot relevant `audit_events`, redacted worker logs, and sandbox telemetry.
  3. **Eradicate & Recover:** Terminate affected sandbox nodes, patch isolation/policy gap, verify via security regression tests.
  4. **Notify:** Inform impacted workspace admins promptly with scope, timeline, and recommended GitHub token/secret checks.

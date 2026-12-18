# ADR-015: Sandbox Isolation Boundaries for Omega and Tirion Execution

- **Status:** Accepted (Approved by Product Owner 2026-12-18; PoC Verified)
- **Date:** 2026-12-18
- **Amends / Extends:** [ADR-005](ADR-005-ephemeral-sandbox-isolation.md)
- **Related Open Decisions:** `OD-03`, `OD-14`, `OD-15`

## Context

[ADR-005](ADR-005-ephemeral-sandbox-isolation.md) locked **Hardened Ephemeral Docker Sandboxes** (`DockerSandboxAdapter`) for all customer repository checkouts, static analysis, and Maven/Gradle builds (`non-root UID 10001`, `read_only=True`, `cap_drop=["ALL"]`, `no-new-privileges`, `network_disabled=True` post-checkout, `egress-proxy` for GitHub HTTPS checkout only, no `/var/run/docker.sock`, no platform secrets).

Adopting Omega + Tirion introduces two architectural tensions:
1. **Avoiding Unrestricted Docker Access in Omega Runtime:** Mounting `/var/run/docker.sock` or granting raw `docker` CLI access to `apps/omega_runtime` (`omega serve`) would give the Node.js agent runtime root-equivalent control over the host Docker daemon.
2. **Tirion Model Access vs. Offline Untrusted Builds:** Tirion (`tirion --prompt`) needs HTTP/HTTPS access to an LLM endpoint while editing `/workspace`, whereas untrusted `mvn test` / SpotBugs / PMD builds must remain strictly `--network=none` so malicious `pom.xml` plugins or JUnit tests cannot probe external endpoints or exfiltrate source code.

## Options Considered

1. **Control-Plane Sandbox Service + Two-Phase Isolated Docker Boundary (Recommended):**
   - **Zero Docker Access in Omega Runtime:** `apps/omega_runtime` (`omega serve`) NEVER mounts `/var/run/docker.sock`, NEVER executes raw `docker run`, and NEVER uses host `LocalSandbox`. Instead, Python's `DockerSandboxAdapter` (`packages/sandbox_adapter`) remains the **sole Docker provisioner**, exposed to Omega solely via a narrow, authenticated Control-Plane internal bridge (`POST /internal/v1/sandboxes/scan`, `POST /internal/v1/tirion/execute`, `POST /internal/v1/tirion/{session_id}/cancel` with `X-Caretaker-Internal-Token`). Omega's `SubagentSupervisor` wraps this bridge via a `ControlPlaneTirionSandbox` adapter implementing Omega's `Sandbox` interface—preserving `SubagentSupervisor` timeout/cancellation tracking without giving Omega Docker privileges.
   - **Phase A — Tirion Code-Gen Container (`caretaker-sandbox-tirion`):** Ephemeral non-root container (`10001:10001`, `--read-only`, `--tmpfs /workspace`, `--tmpfs /tmp`, `--tmpfs /home/sandbox`, `cap_drop=ALL`, `no-new-privileges`, `pids_limit=256`) on an `--internal` Docker network (`caretaker_tirion_internal`) whose **only** reachable endpoint is the **Control-Plane LLM Egress Proxy** (`ADR-016`). Contains `tirion` + `git` only (shell/Maven tools disabled via `--deny-tool shell` and `[access_profiles.caretaker] shell = "deny"`), zero GitHub `.pem`/DB/Redis/`SONAR_TOKEN`/raw upstream LLM keys, and telemetry/traces disabled.
   - **Phase B — Offline Verification Container (`caretaker-sandbox-java:latest`):** Existing `DockerSandboxAdapter` (`--network=none` post-checkout, GitHub checkout only via `egress-proxy`, zero LLM keys) checks out clean pinned `source_sha`, applies only the `DIFF_POLICY`-validated unified diff from Phase A, and executes `SECRET_SCAN`, `STATIC_ANALYSIS`, `TARGETED_TESTS`, `SUITE_TESTS`, `BUILD`, and `COVERAGE`.
2. **Mount `/var/run/docker.sock` into Omega Runtime:**
   - **Rejected:** Grants unrestricted Docker daemon access to the agent runtime.
3. **Single Container with LLM Egress Enabled During `mvn test`:**
   - **Rejected:** Allows untrusted `pom.xml` / test code to reach the LLM endpoint or exfiltrate code.

## Decision (Proposed for Approval)

Adopt **Option 1**:
1. **Python Control Plane (`DockerSandboxAdapter`) is the sole Docker daemon client.** Omega runtime has zero Docker socket or CLI privileges and interacts with sandboxes only through narrow, schema-validated Control-Plane internal endpoints (`X-Caretaker-Internal-Token`).
2. **Two-phase sandbox isolation:** Tirion runs in a `caretaker-sandbox-tirion` container (`--internal` network → Control-Plane LLM Proxy only, `--shell-sandbox external`, `--deny-tool shell`, writable `--tmpfs /home/sandbox`, zero GitHub/DB/Sonar secrets), and all builds/tests/analyzers run in the existing `--network=none` `DockerSandboxAdapter` verification container.
3. **Extend `FORBIDDEN_SANDBOX_ENV_KEYS`:** Add `SONAR_TOKEN`, `OMEGA_BEARER_TOKEN`, `CARETAKER_INTERNAL_TOKEN`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, and `TIRION_LLM_API_KEY` (where upstream keys are isolated in Control Plane) to `packages/sandbox_adapter/allowlist.py` and verify via `AT-06`/`AT-15`.

## Consequences

- **Positive:** Completely preserves M4/M5 `--network=none` build security (`AT-04`–`AT-06`, `AT-13`), eliminates Docker-socket exposure in Omega, and integrates cleanly with Omega `SubagentSupervisor` (`AT-15`).
- **Negative:** Adds one narrow Control-Plane internal HTTP bridge for sandbox/Tirion operations and requires maintaining `caretaker-sandbox-tirion` alongside `caretaker-sandbox-java:latest`.

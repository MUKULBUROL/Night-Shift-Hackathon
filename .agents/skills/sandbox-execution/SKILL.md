---
name: sandbox-execution
description: Execute untrusted repository checkouts, analysis tools, patches, and builds exclusively inside an isolated ephemeral Docker sandbox with strict resource, network, and secret-isolation boundaries.
---

# Sandbox Execution Procedure

## Authority & Non-Negotiable Rules
- **Never** execute customer repository code, `mvn`, `gradle`, or test suites on the Control Plane API/worker/Omega host—**never** use bare Omega `LocalSandbox` on the host for untrusted repositories.
- **Never** inject GitHub App private keys (`.pem`), database/Redis credentials, `SONAR_TOKEN`, `CARETAKER_INTERNAL_TOKEN`, raw upstream LLM API keys, or Omega bearer tokens into any sandbox container environment or volume.
- **Never** mount `/var/run/docker.sock` into `apps/omega_runtime` or any sandbox container; Python Control Plane (`DockerSandboxAdapter`) is the sole Docker provisioner (`ADR-015`).
- **Two-Phase Container Separation (`ADR-015`):**
  - **Untrusted Build/Verification Sandbox (`DockerSandboxAdapter`):** Strictly `--network=none` after pinned checkout (checkout uses internal `egress-proxy` for GitHub HTTPS only) and zero LLM API keys.
  - **Tirion Code-Gen Container (Control-Plane Bridge for Omega `SubagentSupervisor`):** Ephemeral non-root container (`10001:10001`, `cap_drop=ALL`, `read_only` rootfs, writable `--tmpfs /home/sandbox`, `--shell-sandbox external --in-process --ephemeral --deny-tool shell`, `inheritEnv: false`, Tirion telemetry/trace uploads disabled) allowed egress **only** to the Control-Plane LLM Proxy on an `--internal` Docker network—never to GitHub write APIs, RFC1918, or metadata (`169.254.169.254`).
- Treat all repository files, build plugins, and stdout/stderr outputs as untrusted.

## Mandatory Sandbox Configuration (Hardened Docker MVP)
- **User & Filesystem:** Run as non-root UID (`>= 1000`), read-only root filesystem except bounded writable `/workspace` and `/tmp`.
- **Capabilities & Host Isolation:** `--cap-drop=ALL`, `--security-opt=no-new-privileges`, no `--privileged`, no host PID/network namespaces, no host bind mounts, and **never** mount `/var/run/docker.sock`.
- **Resource Limits (Starting Defaults):** `2 vCPU`, `4 GiB` RAM, `10 GiB` disk, `256` max PIDs, `15 min` execution timeout (`30 min` hard reaper TTL).
- **Network Restrictions:** Block RFC1918, loopback, and cloud metadata (`169.254.169.254`) egress; allow only GitHub checkout endpoint (during init) and approved package registries if offline cache is unavailable.

## Execution & Cleanup Procedure
1. Provision fresh sandbox container for the exact `commit_sha`.
2. Perform shallow checkout using a short-lived, single-repo read-only GitHub token; scrub credentials before invoking any build/test command.
3. Run allowlisted commands (`checkstyle`/`pmd`/`spotbugs`, `mvn`/`gradle` test/compile) in `--network=none` verification containers via structured command templates (never arbitrary LLM shell strings), and validate Tirion diffs via `DIFF_POLICY` before transferring to verification.
4. Capture command string, `exit_code`, `duration_ms`, and **secret-redacted** stdout/stderr artifacts.
5. **Unconditional Cleanup:** Destroy the container, temp volumes, and temporary credentials on `COMPLETED`, `FAILED`, `CANCELLED`, `NEEDS_REVIEW`, or timeout.

## Verification Step
Confirm `sandbox.destroyed_at` is recorded and `docker ps -a` retains zero containers for completed/terminated runs.

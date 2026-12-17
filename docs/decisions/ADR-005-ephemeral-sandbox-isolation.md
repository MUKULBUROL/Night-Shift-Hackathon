# ADR-005: Ephemeral Isolated Cloud Sandbox Execution

- **Status:** Accepted (`OD-03` Locked for MVP in Phase 0)
- **Date:** 2026-12-17

## Context
Analyzing and verifying customer repositories requires checking out source code and running untrusted build scripts (`mvn`, `gradle`, JUnit tests). Executing arbitrary repository code inside the Control Plane API or shared worker host risks credential theft, host filesystem tampering, and lateral network attacks.

## Options Considered
1. **Local subprocesses on Worker host:** Fast, but violates security isolation (`AT-05`, `AT-06`). **Rejected.**
2. **Hardened Ephemeral Docker Containers on dedicated runner host:** Non-root, `cap_drop=ALL`, read-only rootfs, no Docker socket, strict cgroups + egress firewall. Practical for hackathon/single-tenant MVP if managed microVMs are unavailable, though shares host kernel.
3. **Managed MicroVM / Firecracker Sandbox (e.g., E2B / Modal / Fly Machines / Kata):** Hardware-virtualized kernel isolation per run, automatic TTL cleanup, fast boot.

## Decision
Require **all** customer repository checkout, analysis, patching, and verification commands to run exclusively inside an **ephemeral isolated sandbox** behind `SandboxAdapter` (`Confirmed`). For Phase 0 MVP/hackathon, use **Option 2 (Hardened Ephemeral Docker Sandbox)** with non-root UID, `cap_drop=ALL`, read-only rootfs, no Docker socket, strict cgroup limits, and egress firewall (`OD-03` locked for MVP), preserving `SandboxAdapter` to swap in **Option 3 (Managed MicroVM)** for multi-tenant production.

## Consequences
- **Positive:** Zero customer code execution in Control Plane; clean secret separation; repeatable pinned-SHA environment.
- **Negative:** Adds provisioning latency and sandbox adapter integration testing (`AT-05`, `AT-06`, `AT-13`).

# Project Skills Manifest

| Skill | Path | Status | Scope | Notes |
| --- | --- | --- | --- | --- |
| `repository-onboarding` | `.agents/skills/repository-onboarding/SKILL.md` | Authored (v1.1) | Project-local | Read-only repo reconnaissance (incl. SonarQube/Omega detection) |
| `remediation-policy` | `.agents/skills/remediation-policy/SKILL.md` | Authored (v1.1) | Project-local | Risk tiers, exclusions, Omega/Tirion escalation gate |
| `sandbox-execution` | `.agents/skills/sandbox-execution/SKILL.md` | Authored (v1.1) | Project-local | Hardened Docker offline verification + isolated Tirion container rules |
| `fix-verification` | `.agents/skills/fix-verification/SKILL.md` | Authored (v1.1) | Project-local | Deterministic checks + authoritative `SONAR_QUALITY_GATE` |
| `github-pr-delivery` | `.agents/skills/github-pr-delivery/SKILL.md` | Authored (v1.1) | Project-local | Dedicated branch + evidence PR gated on local checks + SonarQube |
| `omega-durable-workflows` | `.agents/skills/omega-durable-workflows/SKILL.md` | Authored (v1.0) | Project-local | Crash-safe Omega supersteps, PG checkpoints, pull-the-plug recovery |
| `sonarqube-quality-gate` | `.agents/skills/sonarqube-quality-gate/SKILL.md` | Authored (v1.0) | Project-local | SonarQube Cloud CI gate, MCP issue query, unweakened gate enforcement |
| `web-design-guidelines` | Global user skill (`~/.agents/skills/web-design-guidelines/SKILL.md`) | Available externally | User-global | UI accessibility/review during M9 (`apps/web`) |

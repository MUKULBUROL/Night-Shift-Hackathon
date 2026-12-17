# Codebase Caretaker

**Autonomous AI Engineering Agent for Early-Stage Startups**

Codebase Caretaker connects to selected GitHub repositories via a least-privilege GitHub App, analyzes codebases in isolated cloud sandboxes using deterministic engineering tools and LLM reasoning, prioritizes actionable findings, implements bounded fixes, verifies them deterministically, and opens evidence-backed GitHub Pull Requests without ever merging automatically.

> **Repository Status:** Documentation & Architecture Specification Phase (no application source code implemented yet).  
> **Start Here:** See [docs/README.md](docs/README.md) for the complete documentation index, authority hierarchy, and implementation guide for engineers and AI coding agents.

## Core Workflow

```
Repository Understanding → Issue Detection → Prioritization → Remediation Planning → Code Changes → Deterministic Verification → GitHub Pull Request
```

## Documentation Structure

- **[docs/README.md](docs/README.md)** — Master navigation, document authority, and terminology glossary
- **[docs/product/](docs/product/)** — PRD, personas, user journeys, requirements, acceptance criteria, and metrics
- **[docs/architecture/](docs/architecture/)** — HLD, LLD, pipelines, lifecycles, and trust boundaries
- **[docs/database/](docs/database/)** — ERD, PostgreSQL schema, indexes, and retention rules
- **[docs/api/](docs/api/)** — REST API contracts, webhooks, auth, and error envelopes
- **[docs/security/](docs/security/)** — Threat model, sandbox isolation, GitHub App permissions, and incident response
- **[docs/ai-agents/](docs/ai-agents/)** — Agent orchestration, deterministic vs. LLM boundaries, scoring, and safety
- **[docs/ux/](docs/ux/)** — Information architecture, dashboard views, states, and accessibility
- **[docs/engineering/](docs/engineering/)** — Repo layout, local dev, CI/CD, and testing/evaluation strategy
- **[docs/operations/](docs/operations/)** — Deployment topology, observability, cost controls, and runbooks
- **[docs/decisions/](docs/decisions/)** — Architecture Decision Records (ADRs) and prioritized Open Decisions
- **[docs/implementation/](docs/implementation/)** — Coding-agent guide, Antigravity skills contract, and completion report

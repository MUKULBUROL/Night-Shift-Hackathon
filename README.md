# Codebase Caretaker

**Autonomous AI Engineering Agent for Early-Stage Startups**

Codebase Caretaker connects to selected GitHub repositories via a least-privilege GitHub App, analyzes codebases in isolated cloud sandboxes using deterministic engineering tools and LLM reasoning, prioritizes actionable findings, implements bounded fixes, verifies them deterministically, and opens evidence-backed GitHub Pull Requests without ever merging automatically.

> **Repository Status:** **Milestones M1–M10 Implemented & Locally Verified** (`ruff`, `mypy` on 82 files, `92 passed, 0 failed` pytest incl. live Postgres & offline Docker Java scan, `apps/omega_runtime` Node 22 `11/11` tests + live `omega serve` & `SIGKILL` recovery, `apps/web` TypeScript + Vite build, live Gemini `gemini-3.5-flash-lite` enrichment, `caretaker-sandbox-tirion:latest` built with `tirion 0.5.0.983`). External setup remaining: stop/remap port `6379` for `caretaker-redis`, install GitHub App on target repo, push GitHub remote + SonarQube Cloud analyses, run 6-hour soak & record demo video.
> **Start Here:** See [docs/README.md](docs/README.md) for the documentation index and [IMPLEMENTATION_BACKLOG.md](docs/implementation/IMPLEMENTATION_BACKLOG.md) for the M1–M10 breakdown.

## Architecture & Agents

Codebase Caretaker pairs a **FastAPI + PostgreSQL + ARQ Control Plane** with **Omega (`apps/omega_runtime`, Node >= 22.18.0)** durable workflows, **Supervised Tirion (`packages/sandbox_adapter/tirion_adapter.py`)** inside isolated Docker containers, and **SonarQube Cloud (`packages/analysis_engine/analyzers/sonarqube.py`)** unweakened Quality Gates:

- **Omega Durable Workflows (`apps/omega_runtime/`):**
  - `caretaker-scan-workflow`: linear idempotent supersteps (`prepare_and_analyze` → `sonar_ingest_and_triage` → `complete_scan`) backed by `omega serve --run-store-url` PostgreSQL checkpoints (`omega_studio.*`) and `omega-client`.
  - `caretaker-remediation-workflow`: `plan_and_policy_gate` (with HITL approval interrupts) → `tirion_remediate` → `deterministic_verify` (bounded `<= 2` retries) → `sonarqube_gate` → `publish_pr`.
- **Supervised Tirion Worker:** Runs headless `tirion --in-process --ephemeral --shell-sandbox external --access-profile caretaker --prompt-permission-mode fail-on-ask --deny-tool shell --format result-json` inside `caretaker-sandbox-tirion` with telemetry disabled and Control-Plane LLM proxy (`ADR-011`, `ADR-015`).
- **AI Tools Used:** Built with **Tirion** (primary coding tool & runtime coding worker), **Omega** (`@future-agi/omega` + `omega-client`), **Gemini API** (`LLMGateway`), and **Antigravity**.

## Prerequisites & Local Development

- **Python `3.12+`**, **Node.js `>= 22.18.0`** (`.nvmrc` pinned to `22.22.3`), **PostgreSQL 16**, **Redis 7**, **Docker**.
- **License:** [Apache-2.0](LICENSE).

```bash
# 1. Start PostgreSQL 16, Redis 7, egress-proxy, and Omega runtime
docker compose up -d

# 2. Copy environment template and configure secrets locally (never commit .env)
cp .env.example .env

# 3. Install Python Control Plane & Worker
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head

# 4. Run Omega runtime (Node >= 22.18.0) & Web Dashboard
(cd apps/omega_runtime && npm install && npm test && npm run serve)
(cd apps/web && npm install && npm run build && npm run dev)

# 5. Start Control Plane API, ARQ Worker, and 6-Hour Night Shift Runner
uvicorn apps.api.main:app --reload
arq apps.worker.main.WorkerSettings
python -m apps.worker.night_shift_runner --duration-hours 6.0 --tick-seconds 60
```

## Core Workflow (Target Post-M5 Architecture)

```
Repository Understanding (Sandbox + SonarQube) → Issue Detection & Prioritization → Omega Planner & Policy Gate → Supervised Tirion Coding Worker → Deterministic Verification + SonarQube Quality Gate → GitHub Pull Request (No Auto-Merge) + Morning Report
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

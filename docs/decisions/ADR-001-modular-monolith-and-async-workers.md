# ADR-001: Modular Monolith API + Asynchronous Workers

- **Status:** Accepted (`Confirmed` architecture direction; queue implementation `Proposed Default`)
- **Date:** 2026-12-17
- **Related Open Decisions:** `OD-05`

## Context
Codebase Caretaker must serve interactive dashboard/API requests, verify GitHub webhooks quickly, and run multi-minute repository scans and sandboxed agent remediations. Early-stage/hackathon teams cannot afford premature distributed-systems overhead.

## Options Considered
1. **Microservices + Kafka + Kubernetes:** High deployment/operational complexity, slow local dev, unnecessary network boundaries for MVP.
2. **Synchronous Monolith:** Simple, but blocks HTTP requests during long sandbox/LLM runs and risks lost state on restarts.
3. **Modular Monolith API + Asynchronous Worker Deployment + Durable Queue:** Single domain codebase with enforced module boundaries (`identity`, `github`, `scan`, `findings`, `policy`, `agent`, `sandbox`, `verification`, `pull_request`, `audit`), separate HTTP API and background worker processes, backed by PostgreSQL state + Redis queue.

## Decision
Adopt **Option 3 (Modular Monolith + Async Workers)** (`Confirmed`). Use a **Redis-backed queue + PostgreSQL persisted state machine** as the `Proposed Default` (`OD-05`) rather than Temporal/Kafka unless measured workflow complexity demands it.

## Consequences
- **Positive:** Fast development, atomic DB transactions across state transitions, easy local testing, clean separation between API latency and long-running jobs.
- **Negative / Guardrails:** Developers must respect module interfaces (`HLD §4`) and never bypass service boundaries with cross-module SQL joins or synchronous sandbox calls inside API handlers.

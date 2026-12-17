# ADR-006: PostgreSQL Persistence & Single-Tenant MVP with Multi-Tenant Schema Readiness

- **Status:** Accepted (`Confirmed` direction)
- **Date:** 2026-12-17

## Context
The MVP deploys as a single-tenant environment (for a single startup or hackathon demo), while the future roadmap targets multi-tenant SaaS. Retrofitting tenant isolation into an un-scoped schema later causes major migrations and security bugs.

## Decision
1. Use **PostgreSQL** (`UUID` PKs, UTC `TIMESTAMPTZ`, `JSONB` for structured evidence/plans) as the primary store for state machines, findings, policies, PR records, and audit events.
2. Enforce `workspace_id` ownership and server-side workspace authorization across **all** customer-owned tables and API services from day 1 (`AT-01`).
3. Keep `workspaces` and `memberships` active even in single-tenant MVP deployments.
4. Defer PostgreSQL Row-Level Security (`RLS`) enforcement to Phase-2 (`OD-13`) once query patterns stabilize, while maintaining mandatory application-layer cross-workspace denial tests (`AT-01`).

## Consequences
- **Positive:** Clean path from single-tenant MVP to multi-tenant SaaS without schema rewrites; strong transactional state guarantees.
- **Negative:** Every new query/repository method must accept and filter by `workspace_id` explicitly.

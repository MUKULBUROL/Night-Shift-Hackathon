# ADR-003: Frontend Web Client Stack Evaluation

- **Status:** Accepted (`OD-02` Locked in Phase 0)
- **Date:** 2026-12-17

## Context
Codebase Caretaker needs an accessible, desktop-first engineering dashboard covering guided onboarding, repository health metrics, filterable findings tables, live agent run timelines, and verification evidence panels.

## Options Considered
1. **React + TypeScript (Vite SPA):** Fast local dev, clean client-side consumption of `/api/v1`, minimal hosting complexity (static bundle behind reverse proxy/CDN).
2. **Next.js + TypeScript:** Adds SSR/App Router capabilities useful for public marketing pages, but introduces Node server runtime and BFF auth complexity not required for an authenticated dashboard.

## Recommendation (`Proposed Default`)
Adopt **React + TypeScript (Vite SPA)** for the MVP authenticated dashboard, communicating strictly with `/api/v1` via typed OpenAPI/JSON contracts.

## Consequences
- **Positive:** Zero SSR hydration issues on live polling timelines, simple static deployment, decoupled from backend language choice (`OD-01`).
- **Negative:** Requires explicit client routing & loading skeletons (addressed in [UX_AND_FRONTEND_SPEC.md](../ux/UX_AND_FRONTEND_SPEC.md)).

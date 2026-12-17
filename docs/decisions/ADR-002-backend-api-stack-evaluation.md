# ADR-002: Caretaker Backend API Stack Evaluation vs. Target Demo Repository Stack

- **Status:** Accepted (`OD-01` Locked in Phase 0)
- **Date:** 2026-12-17

## Context
There is a critical distinction between:
1. **The Target Demonstration Repository being analyzed:** **Confirmed** as **Java + Spring Boot + PostgreSQL** (*SaaS Subscription Management Backend*).
2. **Codebase Caretaker's own Control Plane Backend API & Worker:** Currently an **Open Decision** between **FastAPI (Python)** and **Spring Boot (Java)**.

Conflating these two stacks caused ambiguity in baseline drafts. Regardless of which language runs Caretaker's control plane, customer repositories always execute inside isolated language-specific sandboxes (starting with a JDK/Maven/Gradle sandbox).

## Options Considered

| Criterion | Option A: Python + FastAPI | Option B: Java + Spring Boot |
| --- | --- | --- |
| **LLM & Schema Ecosystem** | First-class SDKs, Pydantic strict JSON schemas, rapid prompt/agent iteration. | Mature HTTP/DB tooling, but LLM/agent libraries and JSON-schema iteration are heavier. |
| **Target Repo Synergy** | Control plane doesn't compile customer Java code directly (sandbox does); clean decoupling. | Same language as initial Java AST/analyzer tools if team prefers uniform JVM hiring/skills. |
| **Hackathon / MVP Velocity** | Very fast boilerplate-free API + worker prototyping. | Stronger compile-time typing, slightly slower initial setup unless team is already fluent. |

## Decision (Phase 0 Lock)
Select **Python 3.12 + FastAPI** for the Control Plane API and **Redis-backed async worker** (ARQ / Redis Streams) for the Orchestrator Worker. Keep all `SandboxAdapter` and `AnalyzerAdapter` interfaces decoupled so the target Java + Spring Boot + PostgreSQL sample repository compiles and runs purely inside the Java sandbox.

## Consequences
- Keeping the Sandbox Execution Plane isolated means Caretaker's backend language never limits which target languages Caretaker can analyze in future releases.

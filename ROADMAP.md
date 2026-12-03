# Implementation Roadmap

## Project: Multi-tenant Quotes API with Plan Enforcement

## 1. Objective

Build a read-only quotes API whose access is controlled by organization-scoped API keys and subscription plans. The service must enforce short-window rate limits and monthly request allowances consistently across multiple FastAPI instances, protect stored credentials, provide auditable usage reporting, and remain operable through Docker Compose.

The roadmap is organized around reviewable milestones. **DESIGN.md is the week-one gate**: implementation beyond foundational scaffolding should not proceed until the assumptions, trade-offs, and open client questions have been reviewed.

## 2. Delivery principles

1. PostgreSQL is the durable source of truth for organizations, plans, keys, usage events, and administrative changes.
2. Redis is shared coordination infrastructure for low-latency rate limiting, not the only record of billable usage.
3. A request is counted exactly once when the service commits to serving it. Retries and failures before that point must not create usage.
4. Credentials are shown only at creation/rotation time. Only a one-way digest is persisted.
5. Every API instance uses the same Redis and PostgreSQL services; no correctness decision may depend on process-local memory.
6. Correctness tests precede performance tuning. Performance claims must include reproducible measurements.
7. Keep the initial API deliberately small; add operational endpoints only when they support a stated requirement.

## 3. Milestones

### Week 1 — Discover, decide, and approve the design

**Work**
- Convert the brief into explicit functional and non-functional requirements.
- Record assumptions and unresolved client questions in `DESIGN.md`.
- Define organization, plan, key, usage-event, and administrative-audit data models.
- Define key lifecycle semantics, including overlapping keys during rotation.
- Define the request accounting boundary and behavior for Redis/PostgreSQL failures.
- Specify rate-limit response headers and `Retry-After` behavior.
- Draw request, key-rotation, and usage-reporting flows.
- Draft the full HTTP contract in `API.md` and the measurement plan for `hack.md`.
- Agree on the load-test method and definition of p95 limiter overhead.

**Exit criteria**
- `DESIGN.md` reviewed and accepted before substantial feature implementation.
- API contract and error semantics documented.
- Critical failure policies and assumptions are explicit.

### Week 2 — Foundation and authentication

**Work**
- Create FastAPI application structure and configuration management.
- Add Docker Compose services for API, PostgreSQL 15, and Redis.
- Add SQLAlchemy 2 models and Alembic migrations.
- Implement organization and plan persistence.
- Implement API-key generation, digest storage, verification, and safe one-time display.
- Implement operator endpoint to create an organization and its initial key.
- Add key listing metadata, rotation, and revocation operations.
- Add authentication and authorization dependencies.
- Add structured logs with secrets and raw keys redacted.

**Exit criteria**
- Fresh `docker compose up` starts a working environment.
- Migrations apply cleanly.
- Valid keys authenticate; invalid, revoked, and expired keys are rejected.
- Database inspection confirms raw API keys are not stored.
- Unit and integration tests cover key lifecycle behavior.

### Week 3 — Distributed enforcement and usage accounting

**Work**
- Implement an atomic Redis rate-limit operation (prefer a Lua script or equivalent single atomic operation).
- Define the short-window algorithm and boundary semantics.
- Implement monthly allowance enforcement using a durable, concurrency-safe accounting design.
- Persist one usage event for each successfully served quote request.
- Ensure duplicate request/retry handling cannot double-count a request.
- Add `GET /v1/quote` and `GET /usage`.
- Return consistent `429` responses with `Retry-After` and machine-readable error details.
- Implement plan changes with clearly defined effective-time semantics.

**Exit criteria**
- Concurrent requests across multiple API instances cannot exceed configured limits beyond the documented algorithm semantics.
- Monthly allowance is enforced under concurrency.
- Usage events are durable and uniquely associated with served requests.
- Restarting API instances does not reset monthly usage.
- Tests cover retries, transaction failures, and month boundaries.

### Week 4 — Operator/customer visibility and hardening

**Work**
- Complete operator views for organizations, plans, keys, and usage.
- Complete customer usage response, including allowance, consumed amount, remaining amount, and period.
- Add usage aggregation by day and relevant time range.
- Add administrative audit records for key and plan changes.
- Validate pagination and bounded query ranges.
- Add authorization tests to prevent cross-organization data access.
- Add health/readiness checks and graceful shutdown behavior.
- Review error responses, input validation, and logging.

**Exit criteria**
- Operators can create organizations and keys, rotate/revoke keys, change plans, and inspect usage.
- Customers can inspect only their own usage.
- Remaining monthly allowance agrees with durable usage records.
- Administrative actions are attributable and auditable.

### Week 5 — Proof, performance, and delivery

**Work**
- Run correctness tests with at least two API instances behind a load balancer.
- Run restart/recovery and retry scenarios.
- Run a database-dump credential exposure test.
- Run load tests at 200 requests/second and measure limiter overhead separately from total endpoint latency.
- Record baseline p50/p95/p99, throughput, errors, and resource use.
- Identify and explain at least one real bottleneck.
- Make a targeted optimization, then repeat the same benchmark under comparable conditions.
- Run `ruff`, `mypy`, and the full pytest suite without inline suppressions.
- Write `hack.md` with the baseline, the one fixed bottleneck, and before/after measurements.
- Implement and test the mid-month requirement change within the reserved buffer.
- Finalize README, CI workflow, and `LIMITATIONS.md`.
- Rehearse the live walkthrough and an on-the-spot requirement change.

**Exit criteria**
- All guarantee tests pass and are repeatable.
- Limiter overhead p95 is below 10 ms at 200 rps, or the failure is clearly reported with evidence and remediation status.
- Before/after performance measurements identify the bottleneck and quantify the improvement.
- Docker Compose startup and test instructions work from a clean checkout.
- Live walkthrough demonstrates a working change, not just slides.

### Mid-month requirement change

The brief promises one requirement change mid-month. Week 5 is deliberately a confidence/hardening week rather than a new-feature week, so the change has a reserved slot instead of displacing the proof work. The design keeps the change cheap:

- Limits are plan data, not code; a new limit dimension is a service/policy change.
- The limiter is isolated behind one atomic Redis operation and a single service module.
- Usage is an append-only event ledger, so new rollups and reporting are additive.
- The API is route/version scoped, so additive changes do not break existing clients.

When the change arrives: write/adjust the failing test first, update `DESIGN.md` and `PRD.md`, implement, then re-run the guarantee suites and the benchmark. If the change is large, Week 5 absorbs it; the milestone order still holds.

## 4. Work breakdown by engineering area

| Area | Tasks | Proof |
|---|---|---|
| Data model | Organizations, plans, keys, usage events, audit events | Migration and relational integrity tests |
| Authentication | Generate key, digest, verify, revoke, rotate | Raw-key absence and lifecycle tests |
| Rate limiting | Shared Redis atomic operation | Multi-instance concurrency test |
| Monthly quota | Durable reservation/accounting | Concurrent quota and restart tests |
| Usage reporting | Aggregation and remaining allowance | Reconciliation against request ledger |
| Administration | Create org/key, change plan, rotate/revoke | Authorization and audit tests |
| Operations | Compose, health checks, logs, CI | Clean-environment startup and CI |
| Performance | 200-rps benchmark, profiling, optimization | Before/after benchmark report |

## 5. Risk-first test order

1. **Credential exposure:** verify a database dump contains no usable API key.
2. **Distributed race:** send concurrent requests through multiple instances and prove the configured limit is not exceeded.
3. **Accounting consistency:** compare successful quote responses with unique durable usage events.
4. **Restart safety:** restart API and Redis components according to the supported recovery model and verify monthly totals remain correct.
5. **Retry safety:** replay the same logical request and verify the documented idempotency behavior.
6. **Tenant isolation:** attempt to access another organization's usage and key metadata.
7. **Performance:** benchmark only after correctness is stable.

## 6. Definition of done

A feature is complete only when it has:
- An explicit contract and documented failure behavior.
- Type-checked implementation and validated inputs.
- Tests for success, failure, and relevant concurrency cases.
- No secrets in logs or persisted raw-key fields.
- Updated documentation when behavior or assumptions change.

## 7. Expected repository layout

```text
.
├── app/
│   ├── api/
│   ├── core/
│   ├── db/
│   ├── models/
│   ├── schemas/
│   ├── services/
│   └── main.py
├── alembic/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── concurrency/
│   └── performance/
├── scripts/
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
├── alembic.ini
├── README.md
├── API.md
├── DESIGN.md
├── PRD.md
├── USER_STORIES.md
├── LIMITATIONS.md
├── hack.md
└── .github/
    └── workflows/
        └── ci.yml
```

The exact module boundaries may change after the design review; the separation between API, domain services, persistence, and infrastructure should remain.

# User Stories and Acceptance Criteria

## 1. Roles

- **Operator:** manages organizations, plans, API keys, and cross-customer usage.
- **Customer developer:** integrates the quote API and monitors their organization's usage.
- **Platform operator/runtime:** maintains availability, correctness, and operational safety.

Priority meanings:
- **P0:** required for the core brief and acceptance.
- **P1:** important supporting capability.
- **P2:** useful follow-up or production hardening.

## 2. Operator stories

### US-01 — Create an organization (P0)
As an operator, I want to create an organization and assign a plan so that a customer can access the service under a defined quota.

**Acceptance criteria**
- Given valid organization details and an active plan, when I create the organization, then the service persists it and returns its identifier.
- An organization cannot be created without a valid plan.
- Organization names/identifiers follow documented uniqueness rules.
- The organization is active by default only if that is the documented policy.
- The action is recorded in the administrative audit log.

### US-02 — Create an API key (P0)
As an operator, I want to create an API key for an organization so that its developers can authenticate.

**Acceptance criteria**
- The key belongs to exactly one organization.
- The raw key is returned only in the creation response.
- The database stores only a digest and non-secret metadata.
- The key is accepted by `GET /v1/quote`.
- The raw key is absent from logs and audit records.
- Listing keys later returns metadata, never the raw key.

### US-03 — Rotate an API key without downtime (P0)
As an operator, I want to rotate a key while the old key remains valid temporarily so that a customer can deploy the new key without breaking running systems.

**Acceptance criteria**
- Rotation creates a distinct new key.
- The new key works immediately.
- The old key continues to work during the configured overlap.
- The old key is rejected after overlap expiry, even if a cleanup task has not run.
- The new raw key is displayed once.
- The rotation action and relationship to the old key are audited.

### US-04 — Revoke a compromised key (P0)
As an operator, I want to revoke a key immediately so that a leaked credential cannot continue to access the API.

**Acceptance criteria**
- A revoked key is rejected by every API instance on its next authentication attempt, subject to the documented propagation model.
- Other active keys for the same organization continue to work.
- The revocation timestamp and actor are audited.
- The raw key is not returned or logged.

### US-05 — Change an organization's plan (P0)
As an operator, I want to change an organization's plan so that its request limits and monthly allowance reflect the customer's subscription.

**Acceptance criteria**
- Only active plans can be assigned.
- The new plan takes effect according to the documented effective-time rule.
- Usage already consumed in the current month is not erased.
- If usage is above the new allowance, new quote requests are rejected until the policy permits them.
- The plan change is audited.
- Concurrent plan changes and quote requests follow a deterministic locking/effective-time policy.

### US-06 — Inspect any organization's usage (P1)
As an operator, I want to inspect usage for an organization so that I can support customers and investigate quota questions.

**Acceptance criteria**
- Operator authentication is required.
- The response includes month-to-date usage, allowance, remaining amount, and daily totals.
- The requested organization is explicit in the operator route.
- Unauthorized callers cannot inspect usage.
- Query ranges are bounded to avoid unbounded database scans.

## 3. Customer developer stories

### US-07 — Call the quote API with a key (P0)
As a customer developer, I want to call `GET /v1/quote` with my API key so that I can retrieve quote data.

**Acceptance criteria**
- A valid active key returns a documented dummy quote response.
- Missing or invalid credentials return `401`.
- Revoked or expired keys return `401`.
- Disabled organizations return `403`.
- The response includes a request ID.
- The service does not reveal another organization's data.

### US-08 — Understand a rate-limit rejection (P0)
As a customer developer, I want a clear response when I exceed my short-term limit so that I know when to retry.

**Acceptance criteria**
- The response status is `429`.
- The body contains a stable error code and readable message.
- `Retry-After` is present and expressed in seconds.
- The retry delay is calculated from the active limiter policy.
- Relevant limit/remaining/reset headers are documented.
- The same organization limit is enforced across multiple API instances.

### US-09 — Understand monthly quota exhaustion (P0)
As a customer developer, I want to know when my monthly allowance is exhausted and when it resets so that I can plan API usage.

**Acceptance criteria**
- The response status is `429`.
- The error code identifies monthly quota exhaustion.
- The response identifies the next UTC calendar-month boundary as the retry time.
- The request is not added to served-request usage.
- Concurrent requests cannot push monthly usage above the configured allowance.

### US-10 — View current usage (P0)
As a customer developer, I want to see how much of my monthly allowance I have used and what remains so that I can monitor consumption.

**Acceptance criteria**
- `GET /usage` requires a valid API key.
- The organization is derived from the authenticated key.
- The response includes period, allowance, used count, remaining count, and daily usage.
- Remaining usage is never negative.
- The customer cannot request another organization's usage by changing a query or path parameter.
- Totals reconcile with durable usage events.

### US-11 — Retry safely after a timeout (P1)
As a customer developer, I want to retry a request with the same idempotency key so that a network retry does not double-count usage.

**Acceptance criteria**
- The client can supply a documented idempotency key.
- Repeating the same key and same logical request returns the documented replay behavior.
- The same key with a different request payload returns a conflict.
- A replay creates no second usage event and does not consume a second monthly allowance unit.
- Idempotency records have a documented retention period.

## 4. Platform and reliability stories

### US-12 — Enforce limits across instances (P0)
As the platform owner, I want all API instances to share enforcement state so that adding instances does not multiply a customer's allowance.

**Acceptance criteria**
- At least two API instances run concurrently against shared Redis and PostgreSQL.
- Concurrent requests are issued through a load balancer or test dispatcher.
- The total accepted requests match the documented limiter algorithm.
- No instance uses a local in-memory counter as the source of truth.
- The test is repeatable in CI or a documented integration-test environment.

### US-13 — Protect credentials in a database dump (P0)
As the platform owner, I want database backups and dumps to contain no usable API keys so that database exposure alone does not compromise customer credentials.

**Acceptance criteria**
- Keys are generated with cryptographically secure randomness.
- Only a keyed digest and safe metadata are persisted.
- The pepper is not stored in PostgreSQL or source control.
- A test inspects persisted rows/dump output and confirms the raw secret is absent.
- A stored digest cannot be sent as a valid API credential.

### US-14 — Keep usage accurate across restarts (P0)
As the platform owner, I want durable and idempotent usage accounting so that restarts and retries do not corrupt customer totals.

**Acceptance criteria**
- Each served logical request has one durable usage event.
- A uniqueness constraint prevents duplicate event insertion.
- Usage event and monthly counter update are atomic.
- Restarting API instances does not reset monthly usage.
- A reconciliation test compares the counter projection to the event ledger.

### US-15 — Meet the limiter latency target (P0)
As the platform owner, I want limiter overhead below 10 ms p95 at 200 rps so that access control does not materially slow the quote API.

**Acceptance criteria**
- The benchmark defines limiter overhead separately from total endpoint latency.
- The test sustains 200 rps for a documented measurement interval.
- The report includes p50, p95, p99, throughput, and error rate.
- A baseline measurement is saved.
- At least one measured bottleneck is fixed.
- The same benchmark is rerun and before/after results are compared.
- If the target is not met, the failure and evidence are reported honestly.

### US-16 — Start the complete stack locally (P0)
As a developer, I want the application and dependencies to start with Docker Compose so that I can run and test the service consistently.

**Acceptance criteria**
- `docker compose up` starts the API, PostgreSQL 15, and Redis.
- Health checks wait for dependencies to become ready.
- Database migrations can be applied through documented commands or startup orchestration.
- A clean checkout can run the tests using the README instructions.

### US-17 — Keep code quality checks green (P0)
As a maintainer, I want linting and static type checking in CI so that quality regressions are caught before merge.

**Acceptance criteria**
- CI runs pytest, Ruff, and mypy.
- Python target is 3.11.
- No inline type-check suppressions are used.
- CI fails on test, lint, or type-check errors.

### US-18 — Demonstrate a live change (P1)
As a reviewer, I want to see the developer change a requirement or configuration during the final walkthrough so that I can assess whether the implementation is understood and maintainable.

**Acceptance criteria**
- The walkthrough includes a small live change, such as modifying a plan limit.
- The developer explains the affected code path and data model.
- Relevant tests are updated or run live.
- The changed behavior is demonstrated through the API.
- The developer can explain the trade-offs and failure behavior.

## 5. Cross-cutting acceptance rules

- Every endpoint has documented authentication and authorization requirements.
- Every error response has a stable machine-readable code.
- No raw API key, operator token, database password, or pepper is logged.
- Every tenant-scoped query is constrained by the authenticated organization or an authorized operator context.
- Time values are stored and returned in UTC.
- Every concurrency-sensitive invariant has an integration test.
- Any change to quota, rotation, accounting, or failure policy updates `DESIGN.md`, `PRD.md`, and relevant tests.

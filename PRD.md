# Product Requirements Document (PRD)

## 1. Product overview

Build a multi-tenant API access-control service for a small data company that sells read-only quote data to developers. Customers belong to organizations. Each organization is assigned a plan that defines a short-term request rate and a monthly request allowance. Developers authenticate using organization API keys. Operators manage organizations, plans, and keys. Both operators and customers can inspect usage.

The service runs as multiple stateless FastAPI instances behind a load balancer.

## 2. Goals

- Protect the quotes API with organization-scoped API keys.
- Enforce plan-specific short-window rate limits and monthly allowances.
- Enforce limits consistently across all running instances.
- Support safe key creation, rotation, and revocation.
- Provide accurate, durable usage reporting.
- Protect API credentials if the database is exposed.
- Meet a limiter-overhead target of less than 10 ms p95 at 200 requests/second.
- Provide reproducible local startup, tests, linting, type checking, and CI.

## 3. Non-goals

- Writing or modifying quote data.
- End-user accounts, OAuth, SSO, or a full customer billing portal.
- Payment collection, invoices, tax handling, or subscription checkout.
- A general-purpose API gateway for arbitrary upstream APIs.
- Per-user quotas within an organization.
- Guaranteed zero downtime during infrastructure failure.
- Distributed tracing, a full observability stack, or external metrics shipping beyond a local `/metrics` endpoint (which was added as a small, later improvement).

## 4. Users and roles

### Operator
A company employee who can create organizations, assign/change plans, create/rotate/revoke keys, and inspect usage across organizations.

### Customer developer
A developer integrating the API. They use an API key to call the quote endpoint and can inspect usage and remaining allowance for their organization.

### API runtime
The service itself, which authenticates requests, enforces limits, returns quote data, and records usage.

## 5. Functional requirements

### FR-01: Organization management
- Operators can create an organization with a unique identifier/name.
- Every organization must have one active plan assignment.
- Organizations can be enabled or disabled.
- Disabled organizations cannot access protected endpoints.
- Organization ownership must be derived from the authenticated key, not trusted from caller-supplied organization IDs.

### FR-02: Plan management
A plan defines at minimum:
- Plan name and stable identifier.
- Short-window request limit.
- Short-window duration in seconds.
- Monthly request allowance.
- Active/inactive status.

Operators can change an organization's plan. The chosen effective-time and quota-reset behavior must be documented and consistent. The initial product assumption is that a plan change takes effect immediately for subsequent requests, while already recorded usage in the current calendar month remains counted.

### FR-03: API-key creation
- Operators can create a key for an organization.
- The full key is displayed only in the successful creation response.
- The service stores only a cryptographic digest, never the raw key.
- Keys have a non-secret identifier/prefix for display and support.
- Keys can have status, creation time, optional expiry, and revocation time.
- The raw key must not appear in logs, traces, error messages, or database columns.

### FR-04: API-key rotation
- Operators can rotate an organization's key.
- Rotation creates a new key while the old key remains valid for a configurable overlap period.
- Both keys map to the same organization and inherit the organization's current plan.
- The old key is revoked automatically when the overlap expires, and operators may revoke it earlier.
- The rotation response displays the new raw key once.
- The overlap duration is an explicit configuration/policy decision; a default such as 24 hours is proposed pending client approval.

### FR-05: API-key revocation
- Operators can revoke a key immediately.
- A revoked key is rejected on its next authentication attempt.
- Revocation must be reflected across all API instances; no process-local cache may allow stale authorization indefinitely.
- Revocation and rotation actions are auditable.

### FR-06: Protected quote endpoint
- `GET /v1/quote` requires a valid API key.
- The endpoint returns dummy quote data with a stable documented response schema.
- The endpoint enforces both the short-window rate limit and monthly allowance.
- The endpoint returns `401` for missing/invalid/revoked credentials, `403` for a disabled organization, and `429` for exhausted limits.
- The endpoint must not expose another organization's data or internal implementation details.

### FR-07: Usage endpoint
- `GET /usage` requires a valid API key for customer access.
- It returns the caller's organization usage for the current calendar month, including:
  - Period start and end.
  - Monthly allowance.
  - Requests consumed.
  - Requests remaining.
  - Usage grouped by day.
- The endpoint must not accept an arbitrary organization ID as authorization.
- An operator-scoped usage view may query any organization through an authenticated operator route.

### FR-08: Operator administration
The brief fixes only the existence of an admin endpoint to create a key. The proposed operator API includes:
- Create organization.
- Create key for organization.
- List key metadata.
- Rotate key.
- Revoke key.
- Assign/change plan.
- View organization usage.

All operator routes require a separate administrative authentication mechanism. For the initial implementation, use a configured operator bearer token from environment/secret configuration, compare it safely, and never store it in source control. Replace this with an identity provider before production use.

### FR-09: Usage accounting
- Every successfully served quote request creates exactly one durable usage record.
- A request is "served" at the moment its durable usage record is committed, before the response is written. A client that disconnects after commit is still counted; this boundary is documented in `LIMITATIONS.md`.
- Requests rejected before the serving boundary (invalid key, disabled organization, rate/quota rejection) are not counted as served quote requests.
- The usage record includes organization, key identifier, request identifier, timestamp, and relevant plan snapshot/limit context.
- A uniqueness constraint prevents duplicate accounting for the same request identifier.
- Usage reporting is derived from durable records, not an in-memory counter.

### FR-10: Error and retry guidance
A rate/quota rejection returns:
- HTTP status `429`.
- A stable machine-readable error code.
- A human-readable explanation.
- `Retry-After` with a number of seconds when a retry can succeed.
- Relevant limit/reset metadata where meaningful.

For a monthly quota exhausted until the next period, `Retry-After` points to the next period boundary. If a request is blocked by both limits, return the most restrictive actionable retry time and identify the exhausted limit(s).

## 6. API contract (proposed)

The following routes are proposed. Only `GET /v1/quote`, `GET /usage`, and an admin key-creation endpoint are fixed by the brief; exact admin paths and schemas are design decisions.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/v1/quote` | Organization API key | Return dummy quote |
| GET | `/usage` | Organization API key | Current organization usage |
| POST | `/admin/organizations` | Operator auth | Create organization |
| POST | `/admin/organizations/{org_id}/keys` | Operator auth | Create key |
| GET | `/admin/organizations/{org_id}/keys` | Operator auth | List key metadata |
| POST | `/admin/keys/{key_id}/rotate` | Operator auth | Rotate key |
| DELETE | `/admin/keys/{key_id}` | Operator auth | Revoke key |
| PUT | `/admin/organizations/{org_id}/plan` | Operator auth | Change plan |
| GET | `/admin/organizations/{org_id}/usage` | Operator auth | Inspect usage |

### Example quote response

```json
{
  "data": {
    "symbol": "ACME",
    "price": 123.45,
    "currency": "USD",
    "as_of": "2026-01-01T12:00:00Z"
  },
  "request_id": "req_..."
}
```

### Example limit response

```json
{
  "error": {
    "code": "RATE_LIMIT_EXCEEDED",
    "message": "The organization's short-term request limit has been reached.",
    "retry_after_seconds": 12
  },
  "request_id": "req_..."
}
```

Headers:
- `Retry-After: 12`
- `X-RateLimit-Limit`
- `X-RateLimit-Remaining`
- `X-RateLimit-Reset` (Unix timestamp or documented relative convention)

The exact headers must be consistent for success and rejection responses.

## 7. Non-functional requirements

### NFR-01: Distributed correctness
All instances must coordinate through shared infrastructure. Concurrency tests must show that parallel requests cannot collectively exceed the configured limit under the chosen algorithm.

### NFR-02: Credential security
A database dump must not contain a usable API key. Use a cryptographic random key with sufficient entropy and a keyed HMAC-SHA-256 digest (server-side pepper stored outside the database), or an equivalent secure verifier. Compare digests in constant time where comparison occurs in application code. The pepper must be managed as a secret and backed up securely.

### NFR-03: Usage accuracy
Usage must match requests actually served, including across application restarts and client retries. Durable accounting must be idempotent and transactionally safe.

### NFR-04: Performance
At 200 rps, limiter overhead must remain below 10 ms p95. Define limiter overhead as the elapsed time attributable to authentication/limit coordination/accounting, excluding quote-data generation and external client/network latency. Report the benchmark method, environment, sample size, and before/after results.

### NFR-05: Availability and recovery
The API must tolerate individual application-instance restarts. Redis and PostgreSQL outages must have explicit fail-open/fail-closed behavior. Monthly usage must survive application restarts and be reconstructable from durable records.

### NFR-06: Maintainability
Python 3.11, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 15, Redis, pytest, Ruff, and mypy. No inline type-check suppressions. Modules should have clear responsibilities.

### NFR-07: Deployment
`docker compose up` must start the required local stack. A clean checkout must have documented migration, seed, test, and run commands.

### NFR-08: Tenant isolation
Customer credentials can access only their own organization's quote and usage context. Cross-tenant access attempts must be tested.

## 8. Acceptance criteria

1. A new organization can be created and assigned a plan.
2. An operator can create a key and retrieve the raw key once.
3. A valid key can call `GET /v1/quote`.
4. Missing, invalid, revoked, or expired keys cannot call the quote endpoint.
5. Two or more API instances enforce the same short-window limit.
6. Monthly quota is enforced under concurrent load and remains correct after restarts.
7. A rejected request returns a clear `429` response and retry guidance.
8. Rotation supports a documented overlap in which both keys work, followed by rejection of the old key.
9. A database dump does not reveal a usable raw API key.
10. Customer usage is isolated to the authenticated organization.
11. Usage totals reconcile with successfully served quote requests and do not double-count retries.
12. Operators can change a plan and see the resulting policy.
13. Limiter overhead p95 is measured below 10 ms at 200 rps, with a documented bottleneck fix and repeat measurement.
14. `pytest`, `ruff`, and `mypy` pass in CI.
15. `docker compose up` brings up the local service and dependencies.

## 9. Assumptions requiring confirmation

See `DESIGN.md`. Key assumptions include calendar-month quotas in UTC, immediate plan changes, a 24-hour rotation overlap default, and fail-closed behavior when enforcement infrastructure is unavailable.

# System Design

## 1. Status and review gate

**Status:** Proposed design for week-one client review.  
**Implementation gate:** Do not build beyond basic scaffolding until the client reviews the assumptions, open questions, and alternatives in this document.

This design turns an intentionally incomplete brief into a consistent first implementation. Where the brief is silent, the selected behavior is marked as an assumption rather than presented as a client-confirmed requirement.

## 2. Goals and constraints

- Protect `GET /v1/quote` with organization API keys.
- Enforce short-term rate limits and monthly request allowances across multiple API instances.
- Support key creation, overlapping rotation, and revocation.
- Provide accurate customer/operator usage reporting.
- Ensure a database dump does not expose usable API keys.
- Keep limiter overhead below 10 ms p95 at 200 rps.
- Use Python 3.11, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 15, Redis, pytest, Ruff, and mypy.
- Run locally with Docker Compose.

## 3. Assumptions and decisions

| Topic | Initial decision | Reason / impact |
|---|---|---|
| Monthly period | Calendar month in UTC | Deterministic across regions and instances |
| Monthly allowance | Counts successfully served quote requests | Matches “usage” as customer-visible service consumption |
| Short-term limiter | Redis-backed token bucket, keyed by organization, applied atomically in Lua | Shared coordination across instances; controlled burst; exact, testable semantics |
| Rate-limit key | Organization ID, not individual API key | Multiple keys for one organization share the same plan allowance |
| API-key format | Public prefix/key ID plus high-entropy secret | Supports lookup without storing the secret |
| Key storage | HMAC-SHA-256 digest using server-side pepper | A database-only dump cannot verify/use raw keys without the external pepper |
| Rotation | New key issued immediately; old key valid for 24 hours by default | Gives customers time to deploy without downtime |
| Revocation | Immediate; all instances reject after explicit cache invalidation, with a 30 second TTL backstop | Security takes precedence; bounded propagation is explicit and tested |
| Plan changes | Immediate for requests after the change | Simple and predictable; usage already consumed remains counted |
| Plan downgrade | If current-month usage exceeds new allowance, reject new quote calls until next period or plan increase | No retroactive deletion of usage |
| Operator auth | Configured bearer secret for this assignment | Minimal implementation; production should use SSO/OIDC and roles |
| Customer usage auth | API key; organization inferred from key | Prevents caller-selected tenant access |
| Quote data | Deterministic dummy quote payload | No upstream data dependency |
| Redis outage | Fail closed for protected quote requests | Avoids bypassing rate limits |
| PostgreSQL outage | Fail closed for protected quote requests | Cannot safely validate key or durably account usage |
| Request identity | Server-generated request ID; optional client idempotency key for retries | Allows traceability and explicit retry semantics |
| Usage storage | PostgreSQL append-only usage events | Durable, auditable source for monthly totals |
| Time source | Redis server time for limiter decisions; UTC for reporting and period boundaries | Single clock source for atomic limiter math; avoids instance clock skew |

## 4. Open questions for the client

These should be answered during design review. The implementation can proceed with the assumptions above if no answer is available.

1. Are monthly allowances calendar-month based or rolling 30-day windows?
2. Which short-term burst/refill parameters are required (for example, 10 requests/second sustained with a 20-request burst)? The proposed algorithm is a token bucket.
3. Confirm that limits are shared across all keys in an organization (the current design), rather than allocated per key.
4. What is the desired key-rotation overlap period? Should operators be able to configure it per organization?
5. Should plan changes take effect immediately, at the next billing period, or at a scheduled time?
6. On a plan downgrade, what should happen if the organization has already consumed more than the new allowance?
7. Are rejected rate-limit requests included in usage analytics or billing? This design excludes them from served-request usage but can separately count them as operational metrics.
8. What should happen if Redis is unavailable? Is a temporary fail-open mode acceptable, or must the service fail closed?
9. Is a configured operator token sufficient for the assignment, or is an identity provider required?
10. What usage granularity and retention period are required?
11. Does the customer usage endpoint need historical months, exports, or only the current month?
12. Should quote responses be cacheable, and does each successful cache hit count as a request?
13. Is there a required maximum API-key lifetime or mandatory expiry?
14. What is the intended definition of “request served” if the database commit succeeds but the client disconnects before receiving the response?
15. Is the 200-rps benchmark expected on one machine or a specified deployment topology?

## 5. High-level architecture

```text
                         ┌─────────────────────┐
Client ─────────────────▶│ Load balancer       │
                         └──────────┬──────────┘
                                    │
                   ┌────────────────┼────────────────┐
                   ▼                ▼                ▼
             ┌──────────┐     ┌──────────┐     ┌──────────┐
             │ FastAPI  │     │ FastAPI  │     │ FastAPI  │
             │ instance │     │ instance │     │ instance │
             └────┬─────┘     └────┬─────┘     └────┬─────┘
                  │                │                │
          ┌───────┴────────────────┴────────────────┴───────┐
          │                                                 │
          ▼                                                 ▼
   ┌──────────────┐                                  ┌──────────────┐
   │ Redis        │                                  │ PostgreSQL   │
   │ atomic short │                                  │ durable      │
   │ window state │                                  │ source of    │
   └──────────────┘                                  │ truth        │
                                                     └──────────────┘
```

All API instances are stateless. They share Redis for distributed short-term coordination and PostgreSQL for durable entities and usage records. No correctness-critical limiter state lives only in application memory.

## 6. Data model

### organizations
- `id` (UUID, primary key)
- `name`
- `status` (`active`, `disabled`)
- `plan_id` (foreign key)
- `created_at`, `updated_at`

### plans
- `id` (UUID, primary key)
- `name` (unique)
- `short_window_limit` (positive integer)
- `short_window_seconds` (positive integer)
- `monthly_allowance` (non-negative integer)
- `is_active`
- `created_at`, `updated_at`

Plan definitions should be versioned or snapshotted for auditability. Updating a shared plan should not silently rewrite the historical meaning of past usage.

### api_keys
- `id` (UUID, primary key; internal, not exposed)
- `public_key_id` (unique, non-secret lookup identifier embedded in the credential)
- `display_prefix` (non-secret human-readable prefix, for support/UI only)
- `organization_id` (foreign key)
- `secret_digest` (HMAC digest only)
- `status` (`active`, `revoked`, `expired`)
- `created_at`, `expires_at`, `revoked_at`
- `overlap_expires_at` (nullable)
- `rotated_from_key_id` (nullable self-reference)

The secret is generated from a cryptographically secure random source. The API key presented to the client contains a public identifier/prefix and a secret component. The database stores the digest of the secret, not the full credential.

### usage_events
- `id` (UUID, primary key)
- `request_id` (unique)
- `organization_id` (foreign key)
- `api_key_id` (foreign key)
- `endpoint`
- `served_at` (UTC timestamp)
- `period_month` (UTC month identifier)
- `plan_id` and/or plan-limit snapshot fields

Usage events are append-only for the assignment. A unique `request_id` prevents duplicate accounting. Index `(organization_id, period_month)` and `(organization_id, served_at)` for usage queries.

### admin_audit_events
- `id`
- `actor`
- `action`
- `organization_id`
- `target_id`
- `created_at`
- safe structured metadata (never raw key material)

## 7. Request processing

### `GET /v1/quote`

1. Load the credential from the Authorization header.
2. Parse its public key identifier and secret.
3. Fetch the key record and organization state.
4. Compute the candidate HMAC digest using the server-side pepper.
5. Compare the stored and computed digest safely.
6. Reject invalid, revoked, expired, or disabled-organization credentials.
7. Atomically evaluate and consume short-window capacity in Redis.
8. Check monthly allowance and reserve/account the request durably in PostgreSQL.
9. Construct the dummy quote response.
10. Return the quote with request ID and rate-limit metadata.

**Accounting boundary:** The durable usage event is committed only after all access checks pass and the service has committed to returning the quote. The response is then constructed from deterministic local data. A client disconnect after commit can mean the service counted a response the client did not receive; this unavoidable ambiguity is documented in `LIMITATIONS.md`. If exact client receipt is required, a client acknowledgement protocol is needed.

For a stricter implementation, monthly allowance check and event insert should occur in one PostgreSQL transaction using a concurrency-safe organization/month quota row (or an equivalent atomic conditional insert/update). A simple “SELECT count then INSERT” is not safe under concurrency.

### Atomic monthly allowance approach

Maintain a `monthly_usage` row keyed by `(organization_id, period_month)`:
- `used_count`
- optional plan/allowance snapshot
- `updated_at`

Within one database transaction:
1. Lock the relevant row with `SELECT ... FOR UPDATE` or use an atomic conditional update.
2. Verify `used_count < monthly_allowance`.
3. Insert the unique usage event.
4. Increment `used_count`.
5. Commit.

The usage event and counter update commit together. If a duplicate `request_id` is retried, return the prior accounting result without incrementing again. The event ledger is the reconciliation source; the counter is an efficient enforcement projection.

To avoid a race between plan change and request admission, plan assignment and quota reservation must lock/read the same organization/plan state in a defined order. Document and test the chosen lock order to prevent deadlocks.

### Redis short-window limiter

Use one atomic Redis operation per request. A Lua script can read/update the relevant key and return allowed/denied plus remaining capacity and retry delay as a single operation. Use a namespaced key based on organization ID and policy/window identifier. Redis server time is preferable to independent application clocks for limiter calculations.

This design uses a token bucket keyed by organization. It defines burst behavior (capacity) and refill rate explicitly. Fixed windows were rejected because they permit boundary bursts; a sliding-window log was rejected because per-key memory and cost grow with the limit. The implementation must add tokens on each atomic evaluation, not approximate the bucket with a fixed counter.

Redis state is ephemeral. If Redis restarts, short-window state may reset unless persistence is configured. For strict correctness through Redis data loss, use a durable coordination design or configure Redis persistence/HA and explicitly accept the remaining failure window. Monthly usage remains durable in PostgreSQL.

## 8. Key lifecycle

### Creation
- Generate a cryptographically random secret.
- Store only the HMAC digest, key identifier, prefix, and metadata.
- Return the full credential once.
- Do not include the raw key in audit events or logs.

### Rotation
- Create a new active key.
- Mark the previous key as valid until `overlap_expires_at`.
- Both keys map to the same organization during overlap.
- After expiry, reject the old key even if a cleanup job has not yet changed its status.
- Return the new credential once.
- Rotation is transactional so partial key states cannot be exposed.

### Revocation
- Set revoked status/time in PostgreSQL.
- Authentication checks current revocation state, or uses a cache with explicit invalidation and a very short bounded TTL.
- The safest initial implementation queries PostgreSQL on each request; benchmark it before introducing caching.
- Caching is implemented as a Redis-backed key-metadata cache with explicit invalidation and a 30 second TTL backstop; revocation and rotation propagation are covered by tests.

## 9. Usage reporting

Customer `GET /usage` resolves the organization from the API key and returns:
- UTC month start and next month start.
- Monthly allowance from the current plan.
- Used count.
- Remaining count, floored at zero.
- Daily counts for the current month.

Operator usage queries can select an organization explicitly after operator authentication. Customer usage must never accept an arbitrary organization ID as an authorization source.

The `monthly_usage` projection is used for fast quota checks. The append-only `usage_events` table supports audit and reconciliation. A reconciliation test/job compares projection totals with ledger totals.

## 10. API error contract

| Condition | HTTP | Error code |
|---|---:|---|
| Missing/invalid key | 401 | `INVALID_API_KEY` |
| Revoked/expired key | 401 | `INVALID_API_KEY` |
| Disabled organization | 403 | `ORGANIZATION_DISABLED` |
| Short-window limit exceeded | 429 | `RATE_LIMIT_EXCEEDED` |
| Monthly allowance exhausted | 429 | `MONTHLY_QUOTA_EXCEEDED` |
| Enforcement dependency unavailable | 503 | `LIMITER_UNAVAILABLE` |
| Unexpected server failure | 500 | `INTERNAL_ERROR` |

A `429` includes a stable error code, message, `Retry-After`, and request ID. Do not expose SQL, Redis keys, stack traces, secret digests, or other internal details.

## 11. Security design

- API keys use high-entropy cryptographically secure random secrets.
- Store HMAC-SHA-256 digest with a pepper supplied through environment/secret management.
- Keep the pepper out of the database, images, source control, and logs.
- Use constant-time digest comparison where applicable.
- Use TLS in any non-local deployment.
- Use a separate operator credential from customer API keys.
- Redact `Authorization` headers and key values from all logs.
- Apply strict request validation and bounded usage-query ranges.
- Use least-privilege database credentials.
- Audit administrative changes without recording secrets.
- Do not return key digests or full credentials from list endpoints.

## 12. Alternatives considered and rejected

| Alternative | Rejection reason |
|---|---|
| In-memory counters per API instance | Each instance would enforce a different limit; total allowance can multiply with instance count |
| PostgreSQL-only short-window counter | Correct but likely higher contention/latency; retain PostgreSQL for durable monthly accounting |
| Redis-only monthly usage | Redis loss/restart can erase allowance consumption; unsuitable as sole billing/usage record |
| Store raw API keys | A database dump would expose usable credentials |
| Unsalted SHA-256 only | Offline guessing is less relevant for high-entropy keys, but a server-side HMAC pepper provides defense against database-only compromise |
| Revoke old key immediately on rotation | Can break customer deployments during rollout |
| Long-lived local auth cache | Can allow revoked keys to continue working on other instances |
| Count before authorization | Invalid requests could consume customer quota |
| `SELECT COUNT(*)` then insert without locking | Concurrent requests can all observe remaining capacity and overshoot |
| Fixed-window limiter without documenting boundary bursts | Misleading rate-limit guarantee; algorithm semantics must be explicit |
| Separate queue for every usage event | Adds operational complexity and delayed reporting not needed for this assignment |

## 13. Performance plan

Measure limiter overhead independently from quote payload generation. Record:
- Hardware/CPU and memory.
- Docker/container topology and number of API instances.
- PostgreSQL and Redis configuration.
- Load generator and connection settings.
- Warm-up duration and measured duration.
- Request rate, concurrency, sample count, error rate.
- p50, p95, p99 for total endpoint latency and limiter path.
- CPU, database pool saturation, Redis latency, and SQL query count.

At 200 rps, target limiter-path p95 is below 10 ms. Capture a baseline, profile the actual bottleneck, change one major factor at a time, and rerun the same test. Possible bottlenecks include repeated database round trips, inefficient key lookup/indexing, synchronous Redis calls, lock contention on the monthly usage row, or connection-pool limits. Do not claim an optimization until measurements demonstrate it.

## 14. Guarantee test strategy

| Guarantee | Test |
|---|---|
| Correct limits across instances | Start two or more API processes sharing Redis/Postgres; issue concurrent requests and assert global accepted count matches configured policy |
| Database dump exposes no usable key | Create key, dump/read database rows, assert raw secret absent; verify stored digest cannot be used as a credential |
| Usage matches served requests | Compare successful quote request IDs with unique usage ledger entries |
| Retries do not double count | Replay same idempotency/request identity and assert one usage event |
| Restart correctness | Restart API instances and verify monthly usage and remaining allowance unchanged |
| Performance target | Benchmark 200 rps and assert/report limiter p95 below 10 ms |
| Bottleneck improvement | Preserve baseline and post-fix reports under comparable conditions |

## 15. Live walkthrough proposal

1. Start the stack and show health.
2. Create an organization with a restrictive plan.
3. Create a key and call `/v1/quote`.
4. Exceed the short-window limit and inspect `429` plus `Retry-After`.
5. Call `/usage` and reconcile consumed/remaining values.
6. Rotate the key; demonstrate both keys work during overlap.
7. Revoke the old key and demonstrate rejection.
8. Change the organization's plan and demonstrate the new policy.
9. Run requests through two API instances and show shared enforcement.
10. Make a small live change, such as reducing a seeded plan's monthly allowance, run the relevant test, and demonstrate the changed behavior.

## 16. Decisions to revisit after review

- Final limiter parameters (sustained rate and burst per plan).
- Exact request idempotency contract.
- Redis durability/HA expectations.
- Whether monthly usage is counted on response commit or requires client acknowledgement.
- Operator authentication strength.
- Historical usage retention and reporting requirements.

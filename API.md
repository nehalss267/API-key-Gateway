# API Contract

**Status:** Proposed with the week-one design review.
**Base URL (local):** `http://localhost:8080`
**Content type:** `application/json` unless noted.
**Timestamps:** RFC 3339 in UTC, e.g. `2026-12-03T10:15:30Z`.

This document defines the HTTP surface. Where the brief fixes a route, it is marked **fixed**. Everything else is a design decision documented in `DESIGN.md`.

| Fixed by the brief | Route |
|---|---|
| Protected quote endpoint | `GET /v1/quote` |
| Admin key-creation endpoint | `POST /admin/organizations/{org_id}/keys` |
| Usage endpoint | `GET /usage` |

---

## 1. Authentication

### 1.1 Customer API key
Send the key as a bearer token:

```http
Authorization: Bearer qk_9f3k2m1p8q7r4s6t_7Qx...
```

`X-API-Key: qk_...` is also accepted. Keys are opaque; do not parse or construct them.

**Key format:** `qk_{public_key_id}_{secret}`
- `public_key_id` — 16-character non-secret lookup identifier (safe to log).
- `secret` — high-entropy random secret, shown **only** in the creation/rotation response.

### 1.2 Operator
Admin routes require a separate operator credential:

```http
Authorization: Bearer <OPERATOR_TOKEN>
```

A customer API key can never call `/admin/*`. The operator token is configured outside source control; see `DESIGN.md` and `LIMITATIONS.md`.

### 1.3 Authorization scope
- The customer's organization is always derived from the authenticated key, never from a caller-supplied organization ID.
- Operators may act on any organization.

---

## 2. Common behavior

### 2.1 Rate limiting semantics
- The short-term limit is a **token bucket keyed by organization** (`DESIGN.md`). All keys in one organization share the same short-window bucket and the same monthly allowance.
- The monthly allowance is per organization, on a **UTC calendar month**.
- Only served requests count toward the monthly allowance. `401`, `403`, and `429` do not consume monthly allowance. A request admitted by the short-term limiter but rejected by the monthly quota may consume a short-term token (`LIMITATIONS.md`).

### 2.2 Response headers (quote and usage)
| Header | Meaning |
|---|---|
| `X-Request-Id` | Server request identifier (echoes a valid client `X-Request-Id`). |
| `X-RateLimit-Limit` | Short-window limit (`short_window_limit`). |
| `X-RateLimit-Remaining` | Tokens remaining in the organization's bucket. |
| `X-RateLimit-Reset` | Unix epoch seconds when the bucket will be full again. |
| `X-MonthlyQuota-Limit` | Monthly allowance. |
| `X-MonthlyQuota-Remaining` | Remaining requests this month (never negative). |
| `X-MonthlyQuota-Reset` | RFC 3339 time of the next UTC month boundary. |
| `Retry-After` | On `429` only: integer seconds to wait before retrying. |

Headers are present on both success and rejection responses where meaningful.

### 2.3 Error envelope
```json
{
  "error": {
    "code": "RATE_LIMIT_EXCEEDED",
    "message": "The organization's short-term request limit has been reached.",
    "retry_after_seconds": 12
  },
  "request_id": "req_01h..."
}
```

| `error.code` | HTTP | When |
|---|---:|---|
| `INVALID_API_KEY` | 401 | Missing, malformed, unknown, revoked, or expired key |
| `ORGANIZATION_DISABLED` | 403 | Authenticated key belongs to a disabled organization |
| `FORBIDDEN` | 403 | Wrong principal for the route (e.g. customer key on `/admin/*`) |
| `NOT_FOUND` | 404 | Unknown organization, plan, or key |
| `VALIDATION_ERROR` | 422 | Invalid payload or query parameters |
| `IDEMPOTENCY_CONFLICT` | 409 | Same idempotency key reused with a different request |
| `RATE_LIMIT_EXCEEDED` | 429 | Short-term limit exceeded |
| `MONTHLY_QUOTA_EXCEEDED` | 429 | Monthly allowance exhausted |
| `LIMITER_UNAVAILABLE` | 503 | Redis/PostgreSQL enforcement dependency unavailable (fail closed) |
| `INTERNAL_ERROR` | 500 | Unexpected server failure |

Never expose SQL, Redis keys, stack traces, digests, or raw credentials in errors.

### 2.4 Idempotency
- Optional header `Idempotency-Key` on `GET /v1/quote` (recommended for retrying clients).
- The key is scoped per organization and retained for a documented period (proposed: 24 hours).
- Same key + same logical request → the stored response is replayed; no second usage event and no second allowance unit.
- Same key + different request → `409 IDEMPOTENCY_CONFLICT`.
- Request while the original is still executing → `409 IDEMPOTENCY_CONFLICT` (retry shortly).
- Without an idempotency key, a retry is a new billable request.

### 2.5 Pagination (admin lists)
```
GET /admin/organizations?limit=50&cursor=eyJpZCI6...
```
```json
{ "items": [ ... ], "next_cursor": "eyJpZCI6..." }
```
`limit` default 50, max 200. `next_cursor` is `null` on the last page.

---

## 3. Quote API (customer)

### 3.1 `GET /v1/quote` — fixed
Returns dummy quote data. Requires a customer API key. Enforces the short-term token bucket and the monthly allowance.

**Headers:** `Authorization`, optional `Idempotency-Key`, optional `X-Request-Id`.

**Success — `200`**
```json
{
  "data": {
    "symbol": "ACME",
    "price": 123.45,
    "currency": "USD",
    "as_of": "2026-12-03T10:15:30Z"
  },
  "request_id": "req_01h..."
}
```
Plus the headers in §2.2.

**Short-term limit — `429`**
```http
Retry-After: 12
X-RateLimit-Limit: 10
X-RateLimit-Remaining: 0
X-RateLimit-Reset: 1764766542
```
```json
{
  "error": {
    "code": "RATE_LIMIT_EXCEEDED",
    "message": "The organization's short-term request limit has been reached.",
    "retry_after_seconds": 12,
    "limit": { "short_window_limit": 10, "short_window_seconds": 1 }
  },
  "request_id": "req_01h..."
}
```

**Monthly allowance — `429`**
```json
{
  "error": {
    "code": "MONTHLY_QUOTA_EXCEEDED",
    "message": "The organization's monthly request allowance is exhausted.",
    "retry_after_seconds": 2419200,
    "reset_at": "2027-01-01T00:00:00Z",
    "limit": { "monthly_allowance": 100000 }
  },
  "request_id": "req_01h..."
}
```

If both limits are blocking, return `429` with the most restrictive actionable `Retry-After` and identify the exhausted limit(s).

**Enforcement dependency down — `503`**
```json
{
  "error": {
    "code": "LIMITER_UNAVAILABLE",
    "message": "Access control is temporarily unavailable. Retry later.",
    "retry_after_seconds": 5
  },
  "request_id": "req_01h..."
}
```

---

## 4. Usage API (customer)

### 4.1 `GET /usage` — fixed
Returns the authenticated organization's current-month usage.

**Query params (bounded)**
| Param | Type | Default | Notes |
|---|---|---|---|
| `from` | RFC 3339 | start of current UTC month | Must be within the current month |
| `to` | RFC 3339 | now | Must be `> from`; range bounded |
| `bucket` | `day` | `day` | Daily totals |

**Success — `200`**
```json
{
  "organization_id": "0e6b...-uuid",
  "period": {
    "start": "2026-12-01T00:00:00Z",
    "end": "2027-01-01T00:00:00Z"
  },
  "plan": {
    "id": "3b2c...-uuid",
    "name": "pro",
    "short_window_limit": 10,
    "short_window_seconds": 1,
    "monthly_allowance": 100000
  },
  "used": 1769,
  "remaining": 98231,
  "daily": [
    { "date": "2026-12-01", "requests": 812 },
    { "date": "2026-12-02", "requests": 957 }
  ],
  "request_id": "req_01h..."
}
```
- `used` and `remaining` reconcile with durable usage records; `remaining = max(allowance - used, 0)`.
- Cross-organization access is not possible: the organization comes from the key.

---

## 5. Admin — organizations

All routes require operator authentication.

### 5.1 `POST /admin/organizations`
Create an organization on an existing active plan.
```json
{ "name": "Acme Corp", "plan_id": "3b2c...-uuid" }
```
**`201`**
```json
{
  "id": "0e6b...-uuid",
  "name": "Acme Corp",
  "status": "active",
  "plan_id": "3b2c...-uuid",
  "created_at": "2026-12-03T10:00:00Z"
}
```

### 5.2 `GET /admin/organizations`
Lists organizations. Filters: `status`, `plan_id`; pagination per §2.5.

### 5.3 `GET /admin/organizations/{org_id}`
Returns the organization and its plan.

### 5.4 `PATCH /admin/organizations/{org_id}`
Update `name` and/or `status` (`active`, `disabled`). Disabling an organization causes its keys to receive `403`.

---

## 6. Admin — plans

### 6.1 `POST /admin/plans`
```json
{
  "name": "pro",
  "short_window_limit": 10,
  "short_window_seconds": 1,
  "monthly_allowance": 100000,
  "is_active": true
}
```
**`201`** returns the plan with its `id`.
- `short_window_limit` and `short_window_seconds` must be positive; `monthly_allowance` must be non-negative.

### 6.2 `GET /admin/plans` · `GET /admin/plans/{plan_id}`
### 6.3 `PATCH /admin/plans/{plan_id}`
Update name/limits/active status. Affects organizations on the plan on their next request.

### 6.4 `PUT /admin/organizations/{org_id}/plan`
Change an organization's plan.
```json
{ "plan_id": "9f1a...-uuid" }
```
**`200`** returns the organization with the new plan.
- Takes effect for subsequent requests.
- Usage already consumed in the current month is preserved.
- If usage already exceeds the new allowance, new quote requests are rejected until the next period or a plan increase.

---

## 7. Admin — API keys

### 7.1 `POST /admin/organizations/{org_id}/keys` — fixed
Create a key for an organization. Optional body: `{ "expires_at": "2027-06-01T00:00:00Z" }`.

**`201`** — the raw key is shown **once**.
```json
{
  "key": "qk_9f3k2m1p8q7r4s6t_7Qx...",
  "key_id": "9f3k2m1p8q7r4s6t",
  "display_prefix": "qk_9f3k…",
  "organization_id": "0e6b...-uuid",
  "status": "active",
  "expires_at": null,
  "created_at": "2026-12-03T10:05:00Z"
}
```

### 7.2 `GET /admin/organizations/{org_id}/keys`
Lists key metadata: `key_id`, `display_prefix`, `status`, `created_at`, `expires_at`, `revoked_at`, `overlap_expires_at`, `rotated_from_key_id`, and `last_used_at` when available. Never returns the raw key or digest.

### 7.3 `POST /admin/keys/{key_id}/rotate`
Create a new key and keep the old key valid during an overlap period.
```json
{ "overlap_seconds": 86400 }
```
`overlap_seconds` is optional; the default is 24 hours (or the organization/plan policy). `0` revokes the old key immediately.

**`200`**
```json
{
  "new_key": "qk_ab12..._...",
  "new_key_id": "ab12...",
  "old_key_id": "9f3k2m1p8q7r4s6t",
  "old_key_overlap_expires_at": "2026-12-04T10:05:00Z"
}
```
- During the overlap, both keys authenticate to the same organization.
- After `old_key_overlap_expires_at`, the old key returns `401` even if a cleanup task has not run.

### 7.4 `DELETE /admin/keys/{key_id}`
Revoke a key immediately (idempotent).
```json
{ "reason": "leaked in public repository" }
```
**`200`**
```json
{
  "key_id": "9f3k2m1p8q7r4s6t",
  "status": "revoked",
  "revoked_at": "2026-12-03T10:06:00Z"
}
```
Propagation to all instances is bounded by cache invalidation plus a short TTL; see `LIMITATIONS.md`.

### 7.5 `GET /admin/keys/{key_id}`
Returns metadata and rotation lineage.

---

## 8. Admin — usage

### 8.1 `GET /admin/organizations/{org_id}/usage`
Same shape as `GET /usage` (§4), for the explicit organization, plus an optional per-key breakdown.

```json
{
  "organization_id": "0e6b...-uuid",
  "period": { "start": "2026-12-01T00:00:00Z", "end": "2027-01-01T00:00:00Z" },
  "used": 1769,
  "remaining": 98231,
  "monthly_allowance": 100000,
  "daily": [ { "date": "2026-12-01", "requests": 812 } ],
  "by_key": [
    { "key_id": "9f3k2m1p8q7r4s6t", "requests": 1701 },
    { "key_id": "ab12...", "requests": 68 }
  ]
}
```
Supports `from`, `to`, `bucket`.

---

## 9. Health and readiness

| Route | Auth | Notes |
|---|---|---|
| `GET /healthz` | none | `200 {"status":"ok"}` if the process is alive. |
| `GET /readyz` | none | `200` only when Redis and PostgreSQL are reachable; `503` otherwise. |
| `GET /metrics` | none | Prometheus text exposition (`text/plain; version=0.0.4`). |
| `GET /metrics` | none | Prometheus text exposition (`text/plain; version=0.0.4`). Exposes `gateway_http_requests_total`, `gateway_limiter_decisions_total`, and `gateway_limiter_duration_ms` (histogram buckets in milliseconds). Not included in the OpenAPI schema. |

These are operational endpoints; they do not consume quota.

---

## 10. Status codes

| Code | Meaning |
|---:|---|
| 200 | Success |
| 201 | Created (organization, plan, key) |
| 401 | Missing/invalid/revoked/expired key |
| 403 | Disabled organization or wrong principal |
| 404 | Unknown resource |
| 409 | Idempotency conflict / in-flight replay |
| 422 | Validation error |
| 429 | Rate limit or monthly allowance exceeded |
| 500 | Unexpected server error |
| 503 | Enforcement dependency unavailable (fail closed) |

---

## 11. Versioning

- Customer routes are namespaced under `/v1`.
- Admin routes are namespaced under `/admin`.
- Additive fields/endpoints ship within the current version; breaking changes require a new version prefix.
- Unknown request fields are ignored; invalid enum values are rejected.

# API Key Gateway

A multi-tenant access-control gateway in front of a read-only quotes API. Organizations
authenticate with API keys; each organization is on a plan that enforces a short-window
rate limit (Redis token bucket) and a monthly request allowance (durable PostgreSQL
accounting). Operators manage organizations, plans, and keys through an admin API.

The design rationale, assumptions, and trade-offs live in [`DESIGN.md`](DESIGN.md),
the HTTP contract in [`API.md`](API.md), requirements in [`PRD.md`](PRD.md), and failure
modes in [`LIMITATIONS.md`](LIMITATIONS.md).

## Stack

- Python 3.11, FastAPI, SQLAlchemy 2 (async) + Alembic, PostgreSQL 15, Redis 7
- pytest, Ruff, mypy (no inline type-check suppressions)
- Docker Compose for a reproducible local stack

## Architecture

```
client ──▶ :8080 / :8081 ──▶ FastAPI instance ──▶ Redis   (atomic token bucket)
                                     │
                                     └────────────▶ PostgreSQL (keys, plans, usage ledger,
                                                              monthly projection, audit)
```

All instances are stateless and share Redis + PostgreSQL, so adding instances does not
multiply a customer's allowance. Key secrets are stored only as an HMAC-SHA-256 digest
using a server-side pepper (`API_KEY_PEPPER`) that never lives in the database.

## Quick start

```bash
cp .env.example .env          # optional; sensible dev defaults are built in
docker compose up --build
```

This starts PostgreSQL, Redis, a one-shot Alembic migration job, and two API instances:

| Service | URL |
|---|---|
| API instance 1 | http://localhost:8080 |
| API instance 2 | http://localhost:8081 |
| Health | `GET /healthz` |
| Readiness | `GET /readyz` |

Operator routes use `Authorization: Bearer <OPERATOR_TOKEN>` (default `dev-operator-token`).

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://gateway:gateway@localhost:5432/gateway` | PostgreSQL DSN |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis DSN |
| `API_KEY_PEPPER` | dev placeholder | HMAC pepper for key digests |
| `OPERATOR_TOKEN` | dev placeholder | Admin bearer token |
| `KEY_ROTATION_OVERLAP_SECONDS` | `86400` | Default rotation overlap |
| `IDEMPOTENCY_TTL_SECONDS` | `86400` | Idempotency record retention |
| `ENVIRONMENT` | `local` | Runtime label |
| `LOG_LEVEL` | `INFO` | Log level |

Never deploy with the default pepper or operator token.

## Walkthrough

```bash
ADMIN="Authorization: Bearer dev-operator-token"

# 1. Create a plan
PLAN=$(curl -s -X POST localhost:8080/admin/plans -H "$ADMIN" -H 'Content-Type: application/json' \
  -d '{"name":"pro","short_window_limit":10,"short_window_seconds":1,"monthly_allowance":100000,"is_active":true}')

# 2. Create an organization on that plan
ORG=$(curl -s -X POST localhost:8080/admin/organizations -H "$ADMIN" -H 'Content-Type: application/json' \
  -d "{\"name\":\"Acme\",\"plan_id\":$(echo "$PLAN" | python -c 'import sys,json;print(json.dumps(json.load(sys.stdin)["id"]))')}")

# 3. Create a key (raw key is returned exactly once)
KEY=$(curl -s -X POST localhost:8080/admin/organizations/<ORG_ID>/keys -H "$ADMIN" -H 'Content-Type: application/json' -d '{}')

# 4. Call the protected endpoint
curl -s localhost:8080/v1/quote -H "Authorization: Bearer <RAW_KEY>"

# 5. Inspect usage
curl -s localhost:8080/usage -H "Authorization: Bearer <RAW_KEY>"
```

The full route list, headers, error codes, rotation, and idempotency semantics are in
[`API.md`](API.md).

## Local development (without the API container)

```bash
docker compose up -d db redis
python -m venv .venv && . .venv/Scripts/activate     # Windows; use source on Unix
pip install -e ".[dev]"
python -m alembic upgrade head
python -m uvicorn app.main:app --reload --port 8080
```

> On hosts that already run PostgreSQL on `127.0.0.1:5432`, point `DATABASE_URL` at a
> free port or change the `db` port mapping in `docker-compose.yml`.

## Seeding and load testing

```bash
# Run inside the API image so it reaches the `db`/`redis` service names:
docker compose run --rm --entrypoint python api -m scripts.seed

python -m scripts.loadgen --url http://localhost:8080,http://localhost:8081 --rps 200 --duration 60 --keys scripts/keys.json
```

`scripts/seed.py` creates `free`, `pro`, and `enterprise` plans, three organizations, and
writes usable credentials to `scripts/keys.json`. The load generator reports client-side
p50/p95/p99 latency, throughput, error rate, and status counts; the server emits a
`limiter_ms` metric per served request. The measurement method, measured before/after
results, and honest budget status are in [`hack.md`](hack.md). For a 200-rps benchmark,
provision a high-limit organization/keys first so the quota and short-window limits do not
intentionally reject the run.

## Tests and quality

The suite needs a reachable PostgreSQL and Redis (the tests apply migrations and truncate
tables between cases).

```bash
python -m alembic upgrade head
python -m pytest -q
python -m ruff check app scripts tests
python -m ruff format --check app scripts tests
python -m mypy
```

To run everything inside the Compose network:

```bash
docker compose run --rm --no-deps --entrypoint sh api \
  -c "alembic upgrade head && python -m pytest -q"
```

## How the guarantees are proven

| Guarantee | Where |
|---|---|
| Database never stores a usable raw key | `tests/integration/test_lifecycle.py::test_database_stores_no_usable_raw_key` |
| Short-window limit enforced atomically across shared state | `test_limits.py::test_concurrent_requests_cannot_exceed_short_window_limit` |
| Monthly quota enforced under concurrency | `test_limits.py::test_concurrent_requests_cannot_exceed_monthly_quota` |
| Usage reconciles with the durable ledger | `test_usage.py::test_usage_reconciles_with_durable_events` |
| Retries do not double-count | `test_idempotency.py::test_idempotent_replay_does_not_double_count` |
| Tenant isolation | `test_isolation.py::test_usage_is_scoped_to_authenticated_organization` |
| Rotation overlap then revocation | `test_lifecycle.py::test_rotation_overlap_then_revoke` |
| Cache hits still verify the secret; cached metadata is invalidated on revoke/rotate/org-disable/plan-change | `test_auth_cache.py` |
| CI runs pytest, Ruff, and mypy | `.github/workflows/ci.yml` |

## Key decisions (see `DESIGN.md`)

- Short-window limiting: Redis token bucket, keyed by organization, evaluated atomically in Lua using Redis server time.
- Monthly allowance: UTC calendar month, enforced with a conditional single-statement reservation on the `monthly_usage` row plus an append-only `usage_events` ledger in one transaction; the ledger is the reconciliation source.
- Key format `qk_{public_key_id}_{secret}`; only an HMAC-SHA-256 digest is stored, compared in constant time.
- Rotation keeps the old key valid for a configurable overlap; revocation invalidates shared cached key metadata immediately (30 s TTL backstop).
- Plan changes apply to subsequent requests; consumed usage is never erased.
- Redis or PostgreSQL unavailability fails closed for protected quote requests (`503 LIMITER_UNAVAILABLE`).
- Warm-key quote requests use a Redis key-metadata cache; monthly accounting remains durable in PostgreSQL. Measured performance evidence and the honest budget status are in `hack.md`.

## Project layout

```text
app/
  api/        # routes + dependencies (quote, usage, admin, health)
  core/       # config, security, errors, request ids, redis client
  db/         # async engine/session
  models/     # SQLAlchemy models
  schemas/    # Pydantic request/response models
  services/   # auth, rate limiting, quota, usage, idempotency, periods
alembic/      # migrations
scripts/      # seed + load generator
tests/        # unit + integration tests
```

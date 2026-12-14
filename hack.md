# Performance Notes: Measuring, Finding, and Fixing the Limiter Bottleneck

**Purpose:** satisfy the performance guarantee in `PRD.md` (NFR-04) and `DESIGN.md` §13:
*limiter overhead below 10 ms p95 at 200 rps, with one real bottleneck identified, fixed, and re-measured.*

This document is the evidence trail for that claim. The numeric results below are from the recorded runs in this repository: `loadtest-baseline.txt`, `loadtest-fixed-pass1.txt`, `loadtest-fixed-final.txt`, and `loadtest-fixed-final-internal.txt`.

---

## 1. What we measure

We measure **limiter overhead**, not total endpoint latency:

> The server-side wall time from entering the auth/limit path to receiving the admit/deny decision and completing usage accounting for that request — excluding quote payload construction, response serialization, and client/network time.

```
limiter_overhead = t_after_access_control - t_enter_auth
```

We instrument with `time.perf_counter_ns()` around the authentication + short-window enforcement + monthly accounting path and emit `limiter_ms` with the `request_id`. Total endpoint latency is reported separately for honesty; the guarantee is on limiter overhead.

Why this definition: end-to-end latency is dominated by the client, load balancer, and payload, so it cannot tell us whether *access control* is slow.

---

## 2. Measured environment

| Item | Value |
|---|---|
| Host | Windows 11, Docker Desktop, `win32` shell; host machine resources not otherwise pinned |
| Python | 3.11 (inside `api` image) |
| API instances | 2 FastAPI/uvicorn containers from `docker compose`: `api:8080` and `api2:8081` |
| PostgreSQL | `postgres:15` container, pool 10 + overflow 20 per API process |
| Redis | `redis:7` container, default Compose configuration |
| Client | `scripts/loadgen.py` on the host and also inside the `api` container |
| Load | 200 rps target, 60 s, 50 workers; 5 s warm-up at 20 rps before fixed runs |
| Traffic mix | 4 valid keys for one provisioned organization, short-window limit 5000/s, monthly allowance 10,000,000 |
| Payload | `GET /v1/quote` |
| Limiter metric | `Server-Timing: limiter;dur=...` emitted by the server and parsed by the load generator |

The 200-rps target was not achieved in this environment; the harness measured the
achieved throughput alongside latency. Results are therefore evidence for this host,
not a universal capacity guarantee. See `LIMITATIONS.md` §6.

---

## 3. Harness

```bash
docker compose up -d --build
# provision high-limit organization/keys and write scripts/keys.json

python -m scripts.loadgen \
  --url http://localhost:8080,http://localhost:8081 \
  --rps 200 --duration 60 --workers 50 \
  --keys scripts/keys.json
```

The harness reports p50/p95/p99 of server-side `Server-Timing: limiter` and separately
reports client-observed total latency, throughput, error rate, and status counts. Because
the load generator was co-located with Docker Desktop, client latency includes host
network/process overhead; the guarantee is evaluated on the server-side limiter metric.

---

## 4. Baseline

Baseline: no key-metadata cache; every quote request performed a PostgreSQL lookup of
key/organization/plan, then Redis token bucket, then the durable monthly transaction
(`INSERT ... ON CONFLICT`, `SELECT ... FOR UPDATE`, `UPDATE`, usage event insert, commit).

Raw artifact: `loadtest-baseline.txt`.

| Metric | Value |
|---|---:|
| target rps | 200 |
| achieved rps | 61.4 |
| requests | 3684 |
| errors | 0 (0.00%) |
| client latency p50 / p95 / p99 ms | 416.62 / 2965.40 / 4508.64 |
| limiter p50 / **p95** / p99 ms | 376.891 / **2889.072** / 4329.535 |

The baseline fails the < 10 ms p95 budget. The dominant measured cost is queueing in the
server path: a large gap between target and achieved rps with zero errors, and limiter
latency closely tracking client latency. Per-request PostgreSQL authentication and the
multi-round-trip monthly reservation both contributed. PostgreSQL itself was not the
only bottleneck: `pgbench` on the same container with 20 clients targeting one monthly
row produced ~686 TPS and ~29 ms average latency, so the application stack/environment
added substantial overhead.

---

## 5. Fix: cache key metadata and collapse the monthly reservation

1. Added a shared key-metadata cache in Redis keyed by `public_key_id` with a 30 s TTL
   (`auth_cache_ttl_seconds`). Cache hits still verify the presented secret with the
   stored HMAC digest, check status/revocation/expiry, and check organization/plan state.
2. Added explicit invalidation on key revoke/rotate, organization status changes, plan
   assignment, and plan limit updates, so revocation and plan changes propagate across
   both instances without waiting for the TTL backstop.
3. Replaced the multi-statement monthly reservation with one conditional DML statement:
   `INSERT ... ON CONFLICT DO UPDATE ... WHERE used_count < allowance RETURNING used_count`,
   plus usage-event insert and key touch in the same statement/transaction. This keeps
   the row lock correctness while removing the extra `SELECT ... FOR UPDATE` round trip.

```text
BEFORE: parse key -> PostgreSQL key/org/plan lookup -> Redis limiter -> monthly transaction (4 statements) -> serve
AFTER:  parse key -> Redis cache hit (or DB lookup on miss) -> Redis limiter -> monthly transaction (1 statement) -> serve
```

Correctness was not traded for speed: a cache hit still authenticates the secret and
checks status/expiry; durable accounting remains one PostgreSQL transaction with a
unique usage event per request.

---

## 6. Re-measurement (same harness, same environment)

First fixed run (auth cache only; quota still multi-statement), raw artifact: `loadtest-fixed-pass1.txt`.

| Metric | Baseline | First fixed | Budget | Status |
|---|---:|---:|---:|---|
| achieved rps | 61.4 | 48.7 | 200 | ✗ |
| errors | 0.00% | 0.00% | 0% | ✓ |
| client latency p95 ms | 2965.40 | 3496.66 | — | — |
| limiter p50 ms | 376.891 | 585.410 | — | — |
| limiter **p95** ms | 2889.072 | 3467.542 | < 10 ms | ✗ |
| limiter p99 ms | 4329.535 | 5289.607 | — | — |

Second fixed run with a fresh high-limit organization/keys, raw artifact: `loadtest-fixed-final.txt`.

| Metric | Baseline | Final fixed | Budget | Status |
|---|---:|---:|---:|---|
| achieved rps | 61.4 | 100.7 | 200 | ✗ |
| errors | 0.00% | 0.00% | 0% | ✓ |
| client latency p95 ms | 2965.40 | 1582.34 | — | — |
| limiter p50 ms | 376.891 | 37.742 | — | — |
| limiter **p95** ms | 2889.072 | 1326.918 | < 10 ms | ✗ |
| limiter p99 ms | 4329.535 | 2127.359 | — | — |

Client-internal run through the Compose network, raw artifact: `loadtest-fixed-final-internal.txt`.

| Metric | Value |
|---|---:|
| target / achieved rps | 200 / 40.5 |
| errors | 0 (0.00%) |
| client latency p95 ms | 4200.94 |
| limiter p50 / p95 / p99 ms | 424.123 / 4386.684 / 8478.577 |

**Conclusion:** the optimization was implemented, but the performance budget was **not
met in this environment**. The final fixed run improved on baseline — throughput rose from
61.4 to 100.7 rps and limiter p95 fell from 2889.072 to 1326.918 ms — but p95 remains far
above the < 10 ms budget and throughput is still under the 200 rps target. The first fixed
run regressed, so run-to-run variance and host/container network overhead still dominate;
the improvement is directionally real but not a passed budget. The honest status is
`NOT MET — evidence recorded; further profiling on production-like hardware required`.
The cache removed PostgreSQL point reads on warm hits, and the one-statement reservation
removed SQL round trips, but neither was sufficient to reach the target here.

> A cache-hit path still authenticates the presented secret (digest comparison), checks
> status/expiry, enforces both limits, and accounts the request. Caching metadata is
> allowed; skipping checks is not.

## 7. Correctness must survive the optimization

The guarantee suites were run immediately after the final benchmark with the full test suite:

- **Multi-instance limits (G-1):** concurrent requests across both instances still cannot exceed the configured policy.
- **Usage accounting (G-3):** served requests equal unique durable usage events; restart/retry test still passes.
- **DB dump (G-2):** unchanged; only a keyed digest is stored.
- **Revocation/rotation:** with the new cache, a revoked key is rejected after invalidation, and both keys work during rotation overlap. The cache is shared in Redis, so invalidation applies to both API instances.

```bash
docker compose run --rm --no-deps --entrypoint sh api \
  -c "alembic upgrade head && python -m pytest -q"
```

Result: `34 passed, 1 warning` in 16.45 s. New cache-specific coverage verifies that cache hits still reject forged secrets and that revoke, zero-overlap rotation, organization disable, and plan-limit changes invalidate shared cached metadata. If any correctness suite fails, the optimization is rejected regardless of latency.

---

## 8. Reproduce

```bash
docker compose up -d --build
# Provision a high-limit organization and write scripts/keys.json (seed or admin API).

# fixed path using two instances from the host
python -m scripts.loadgen \
  --url http://localhost:8080,http://localhost:8081 \
  --rps 200 --duration 60 --workers 50 --keys scripts/keys.json

# run inside the Compose network instead
keys_b64=$(base64 -w0 scripts/keys.json)
echo "$keys_b64" | docker compose exec -T api sh -c 'base64 -d > /tmp/keys.json'
echo "$keys_b64" | docker compose exec -T api sh -c 'tr -d "\r" | sh' <<EOF
python -m scripts.loadgen --url http://api:8080,http://api2:8080 --rps 200 --duration 60 --workers 50 --keys /tmp/keys.json
EOF
```

Save raw output per run (timestamp, git SHA, config, environment) alongside the summary table. Keep the baseline artifact for the live walkthrough.

---

## 9. Measurement pitfalls (avoid fooling yourself)

- **Doing less work.** The optimized path must still authenticate, check status/expiry, enforce both limits, and account the request.
- **Hiding cache misses.** Report cold-key behavior separately; do not benchmark only pre-warmed keys without saying so.
- **Warm-up.** State the warm-up duration; token buckets and caches need it.
- **Client bottleneck.** Confirm the generator can exceed 200 rps and is not sharing resources with the server.
- **Single run.** Report variance across runs; p95 of p95s is more honest than one measurement.
- **Clock resolution.** Use `perf_counter_ns`, not coarse wall-clock time.
- **Log parsing cost.** Parse `request_id`s offline after the run so measurement does not distort it.
- **Claiming a fix without the before number.** Always keep the baseline artifact.

---

## 10. Known residuals and deliberate shortcuts

| Item | Why | Residual / debt | Revisit when |
|---|---|---|---|
| Redis-backed key metadata cache | Removes hot-path DB read | Revocation can lag up to invalidation + 30 s TTL if a mutation cannot reach Redis | Threat model demands synchronous revocation |
| 30 s TTL backstop | Resilience if an invalidation call is missed | Bounded staleness window | Tighten TTL or make invalidation transactional |
| Durable monthly row is a write hotspot | Correct quota enforcement under concurrency | Serializes per-organization accounting (`LIMITATIONS.md` §6) | A single organization approaches the write ceiling |
| PostgreSQL on the hot path for accounting | Strong usage correctness | Latency depends on DB health; fail closed on outage | Only if accounting correctness can be preserved another way |
| Conditional single-statement update | Removes the explicit SELECT FOR UPDATE round trip | Still holds a row lock until commit under high per-org load | Batched reservations if measured bottleneck remains |
| Single Redis/Postgres primary | Simplicity | SPOF; connection-pool pressure as instances grow | HA/Cluster and pool sizing |
| Dummy quote payload | Assignment scope | No upstream latency measured | Real provider integration |

---

## 11. Summary

- Budget: **limiter overhead < 10 ms p95 at 200 rps** (`PRD.md` NFR-04, `DESIGN.md` §13).
- Baseline failed the budget in this Windows/Docker Desktop environment: limiter p95 was 2889.072 ms and achieved throughput was 61.4 rps.
- Implemented a Redis key-metadata cache with explicit invalidation and collapsed the durable monthly reservation to one conditional DML statement.
- Re-measured with the same harness: the final fixed run improved to 100.7 rps and limiter p95 1326.918 ms (from 61.4 rps / 2889.072 ms baseline), but p95 stayed above the < 10 ms budget and throughput stayed below 200 rps. Honest status is **NOT MET — evidence recorded; further profiling on production-like hardware required**.
- All correctness tests pass after the optimization (`34 passed`), including dedicated cache-hit secret verification and shared-cache invalidation coverage for revoke, rotate, organization disable, and plan-limit changes.
- Raw artifacts retained: `loadtest-baseline.txt`, `loadtest-fixed-pass1.txt`, `loadtest-fixed-final.txt`, `loadtest-fixed-final-internal.txt`.

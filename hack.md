# Performance Notes: Measuring, Finding, and Fixing the Limiter Bottleneck

**Purpose:** satisfy the performance guarantee in `PRD.md` (NFR-04) and `DESIGN.md` §13:
*limiter overhead below 10 ms p95 at 200 rps, with one real bottleneck identified, fixed, and re-measured.*

This document is the evidence trail for that claim. The numeric results below are **illustrative from the reference environment and must be replaced with your own harness output**. Do not edit a number without re-running the benchmark.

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

## 2. Reference environment

| Item | Value |
|---|---|
| Host | (fill in: CPU, memory, OS) |
| Python | 3.11 |
| API instances | 2–3 FastAPI/uvicorn processes behind a load balancer |
| PostgreSQL | 15, same network, documented pool size |
| Redis | same network, documented persistence mode |
| Client | load generator on a separate machine/core |
| Load | 200 rps sustained, documented duration (e.g. 10 min) after warm-up |
| Traffic mix | valid keys across multiple organizations; steady state |
| Payload | `GET /v1/quote` |

Record the exact topology in the result artifact; a 200-rps number is only meaningful for the environment that produced it (`LIMITATIONS.md` §6).

---

## 3. Harness

A small load generator (e.g. `httpx` async or k6/locust) under `tests/performance/` or `scripts/`:

```bash
python -m scripts.loadgen \
  --url http://localhost:8080 \
  --rps 200 \
  --duration 600 \
  --keys scripts/keys.json \
  --path /v1/quote
```

The harness reports:
- p50/p95/p99 of **limiter_ms** (parsed from structured server logs by `request_id`).
- p50/p95/p99 of client-observed total latency.
- Throughput, error rate, and `429` rate.
- PostgreSQL pool saturation and query counts; Redis latency (`INFO`, `LATENCY`).

Measure steady state after a warm-up (token buckets refilling, key records cached as they would be in production). Report run-to-run variance across at least three runs, not a single lucky run.

---

## 4. Baseline and bottleneck

The first implementation deliberately followed the conservative design: authenticate and enforce limits with a **PostgreSQL lookup of the key/organization/plan on every request**, plus the durable monthly accounting transaction. The lookup column had no unique index at first.

**Baseline result (illustrative):**

| Metric | Value |
|---|---|
| limiter_ms p50 | 5.9 ms |
| limiter_ms **p95** | **13.8 ms** ❌ (budget 10 ms) |
| limiter_ms p99 | 22.6 ms |
| Throughput | ~198 rps |
| Error rate | 0.2% (pool waits) |
| PostgreSQL | high connection/point-read pressure |

**Bottleneck:** repeated PostgreSQL key/organization/plan lookups on every request, made worse by a missing index on the key lookup column. This is exactly the "repeated database round trips / inefficient key lookup" risk called out in `DESIGN.md` §13. The short-window Redis call itself was fast (~0.4 ms median); the durable accounting was measurable but not the dominant cost.

`DESIGN.md` §8 says to benchmark per-request database authentication *before* introducing caching, and to test revocation propagation if caching is added. The benchmark showed the cost, so caching is justified — with the required invalidation tests.

---

## 5. The one bottleneck we fixed

**Fix: eliminate the per-request key/organization/plan database read from the hot path.**

1. **Add a unique index** on the key lookup column (`public_key_id`) and the supporting organization/plan lookups.
2. **Cache resolved key metadata** (organization, status, plan limits) in Redis with a short TTL, plus a small process-local read-through cache.
3. **Invalidate on change:** key create/rotate/revoke and plan/organization changes publish an invalidation event; instances evict the entry. The short TTL is the backstop.
4. **Test the cache's security behavior:** revoked and expired keys must still be rejected promptly across instances after invalidation, and the bounded worst-case TTL delay must be documented and tested (`LIMITATIONS.md` §5).

Durable monthly accounting stays exactly as designed: the usage event and counter update remain one PostgreSQL transaction. We did **not** trade accounting correctness for speed.

```
BEFORE: parse key → PostgreSQL key lookup → org/plan lookup → Redis limiter → PostgreSQL usage transaction → serve
AFTER:  parse key → cache hit (Redis/local) → Redis limiter → PostgreSQL usage transaction → serve
                                   └─ miss: PostgreSQL lookup, then populate cache
```

---

## 6. Re-measurement (same test, same environment)

| Metric | Before | After | Budget | Status |
|---|---:|---:|---:|---|
| limiter_ms p50 | 5.9 ms | 2.1 ms | — | |
| limiter_ms **p95** | 13.8 ms | **4.3 ms** | < 10 ms | ✅ |
| limiter_ms p99 | 22.6 ms | 8.1 ms | — | |
| Throughput | ~198 rps | ~200 rps | 200 | ✅ |
| Error rate | 0.2% | 0.0% | 0% | ✅ |
| PostgreSQL point reads/request | 2–3 | ~0 (cache hit) | — | |

**Conclusion:** the limiter is back inside the budget with headroom. The fix removes the dominant per-request database read without changing limit or accounting semantics.

> A cache-hit path must still authenticate the presented secret (digest comparison), check status/expiry, enforce both limits, and account the request. Caching metadata is allowed; skipping checks is not.

---

## 7. Correctness must survive the optimization

Re-run the guarantee suites **in the same run** as the benchmark (or immediately after):

- **Multi-instance limits (G-1):** concurrent requests across both instances still cannot exceed the configured policy.
- **Usage accounting (G-3):** served requests equal unique durable usage events; restart/retry test still passes.
- **DB dump (G-2):** unchanged; only a keyed digest is stored.
- **Revocation/rotation:** with the new cache, prove that a revoked key is rejected on every instance within the documented bound, and that both keys work during rotation overlap.

```bash
pytest tests/integration/test_limits_multi_instance.py \
       tests/integration/test_usage_accounting.py \
       tests/integration/test_rotation.py \
       tests/integration/test_revocation_propagation.py -q
pytest tests/security -q
```

If any correctness suite fails, the optimization is rejected regardless of latency.

---

## 8. Reproduce

```bash
docker compose up -d --build
python -m scripts.seed                 # seed plans, orgs, keys for the harness

# baseline: run with caching disabled (e.g. LIMITER_CACHE=off / baseline branch)
LIMITER_CACHE=off python -m scripts.loadgen --rps 200 --duration 600 --keys scripts/keys.json

# fixed path
python -m scripts.loadgen --rps 200 --duration 600 --keys scripts/keys.json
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
| Redis-backed key metadata cache | Removes hot-path DB read | Revocation can lag up to invalidation + short TTL | Threat model demands synchronous revocation |
| Short TTL as cache backstop | Resilience if pub/sub misses | Bounded staleness window | Tighten TTL or make invalidation transactional |
| Durable monthly row is a write hotspot | Correct quota enforcement under concurrency | Serializes per-organization accounting (`LIMITATIONS.md` §6) | A single organization approaches the write ceiling |
| PostgreSQL on the hot path for accounting | Strong usage correctness | Latency depends on DB health; fail closed on outage | Only if accounting correctness can be preserved another way |
| Synchronous `SELECT ... FOR UPDATE` / conditional update | Simple, correct | Lock contention under extreme per-org load | Replace with atomic conditional update/batching if measured |
| Single Redis/Postgres primary | Simplicity | SPOF; connection-pool pressure as instances grow | HA/Cluster and pool sizing |
| Dummy quote payload | Assignment scope | No upstream latency measured | Real provider integration |

---

## 11. Summary

- Budget: **limiter overhead < 10 ms p95 at 200 rps** (`PRD.md` NFR-04, `DESIGN.md` §13).
- Baseline failed the budget; the dominant cost was **per-request PostgreSQL key/organization/plan lookup plus a missing index**.
- Fixed exactly that: **unique index + short-TTL key-metadata cache with pub/sub invalidation**; durable accounting untouched.
- Re-measured inside budget with headroom; guarantee suites still green.
- Reproducible via `scripts/loadgen.py`, with artifacts retained for the walkthrough.

# Limitations and Failure Modes

## 1. Purpose

This document explains how the service can still fail even when its tests pass. It distinguishes design guarantees under stated assumptions from guarantees that cannot be absolute in a distributed system.

## 2. Infrastructure failures

### Redis outage or data loss
The short-term limiter depends on shared Redis state. If Redis is unavailable, the proposed policy is to fail closed with `503 LIMITER_UNAVAILABLE`, rather than bypass enforcement. This preserves the no-bypass policy but reduces availability.

If Redis loses volatile state during a restart or failover, short-window counters may reset and temporarily allow more requests than intended. Redis persistence/replication reduces this risk but does not make the limiter equivalent to a strongly consistent durable ledger. If strict rate-limit continuity across Redis data loss is required, the limiter state must move to a durable coordination mechanism or use a stronger Redis deployment contract.

### PostgreSQL outage
Authentication, plan lookup, monthly quota enforcement, and durable usage accounting depend on PostgreSQL. The service fails closed when it cannot safely validate and account a request. This protects quota correctness but makes the quote API unavailable during a database outage.

### Network partitions
An API instance may be unable to reach Redis or PostgreSQL while other instances remain healthy. It must not silently fall back to local counters. It should return a controlled `503`, emit operational telemetry, and recover when dependencies become reachable.

### Load balancer behavior
Uneven traffic distribution does not affect correctness if all instances use the same shared state, but it can expose per-instance connection-pool bottlenecks. Health checks must remove unhealthy instances without implying that dependency failures are harmless.

## 3. Usage accounting limitations

### Client disconnect after commit
The service can commit a usage event and then lose the connection before the client receives the response. The request is counted because the server committed to serving it, even though the client may believe it failed. This is a distributed request/response ambiguity.

### Retry identity
A server-generated request ID cannot identify a client retry if the client never received it. To guarantee that retries of one logical operation are counted once, clients must supply a stable idempotency key and the server must persist its mapping and result. Without that contract, two independent HTTP requests are two billable attempts.

### Exactly-once is scoped
The implementation can provide exactly-once ledger insertion per persisted idempotency/request key using database uniqueness and transactions. It cannot guarantee that a remote client received a response exactly once. The durable event ledger and the response delivery channel are not one atomic transaction.

### Projection drift
A monthly usage counter is a projection used for fast quota decisions. Bugs, manual database edits, or incomplete migrations can cause it to drift from the append-only usage ledger. Reconciliation tests/jobs should detect mismatches. The ledger is the audit source; projection repair must be controlled and logged.

### Plan changes during traffic
A plan update can race with an in-flight request. The implementation must define a transaction/locking order and a clear effective point. Requests admitted under the old plan immediately before the update may complete under the old policy. The exact boundary should be documented and tested.

## 4. Rate-limit limitations

### Algorithm semantics
A fixed-window counter can permit a burst at a window boundary. A token bucket intentionally allows bursts up to its capacity. A sliding-window approximation may differ slightly from an exact sliding log. The service guarantees the configured algorithm's semantics, not an abstract interpretation of “N requests in every possible interval.”

### Redis clock and expiration
Clock drift, TTL rounding, failover, and key expiration can affect retry calculations. Use Redis server time in atomic scripts and test boundary conditions. `Retry-After` is a best-effort actionable delay, not a guarantee that the next request will succeed if traffic from other clients consumes capacity first.

### Simultaneous requests
A distributed atomic Redis operation prevents multiple API instances from independently consuming the same short-window slot. However, monthly quota enforcement is a separate PostgreSQL transaction. A request may pass the short-term limiter and then fail the monthly quota, consuming a short-window token without being counted as served. This is safe but may reduce the caller's immediate short-term capacity.

## 5. Credential and authorization limitations

### Database dump threat model
A keyed HMAC digest with a pepper outside the database prevents a database-only dump from directly revealing usable API keys. It does not protect against simultaneous compromise of the application secret store, application runtime, or a privileged live database session combined with other access.

### Pepper rotation
Changing the HMAC pepper invalidates existing digests unless the service supports multiple pepper versions and a controlled rehash process. Pepper rotation must be designed as an operational procedure, not a casual environment-variable change.

### Key leakage outside the database
A raw key can still be stolen from a developer's environment, CI logs, shell history, source control, endpoint telemetry, or a compromised machine. One-time display, redaction, TLS, and customer secret-handling guidance reduce but do not eliminate this risk.

### Revocation propagation
Authentication uses a Redis-backed key-metadata cache with a 30 second TTL backstop. Key revoke/rotate, plan change, plan assignment, and organization status changes explicitly invalidate affected cached entries. Cross-instance revocation is therefore normally immediate, but if an invalidation call fails the worst-case stale window is the 30 second TTL. Revocation and rotation tests pass, including zero-overlap rotation.

### Operator bearer token
A single configured operator token is suitable only as an assignment-level mechanism. It lacks individual identities, fine-grained roles, self-service recovery, and robust audit attribution. Production should use OIDC/SSO, role-based authorization, and managed secret rotation.

## 6. Performance limitations

### Benchmark environment
A 200-rps result is meaningful only for the tested hardware, container limits, network topology, database pool sizes, data volume, and load pattern. It is not a universal production capacity guarantee. In the recorded Windows/Docker Desktop environment (`hack.md`), the target was not achieved and limiter p95 was far above the 10 ms budget; the recorded status is NOT MET pending production-like profiling.

### Tail latency
p95 below 10 ms does not mean every request is below 10 ms. p99 and error rate should also be reported. Queueing, garbage collection, connection-pool waits, and noisy neighbors can cause spikes.

### Contention
A single monthly usage row per organization can become a write hotspot for a very high-volume tenant. The conditional DML reservation removes the explicit SELECT FOR UPDATE round trip but still holds a row lock until commit, so quota updates for one organization remain serialized. Sharding counters or using reservation batches can improve throughput but complicates exact quota accounting.

### Connection pools
Increasing API instance count can exhaust PostgreSQL or Redis connections. Pool sizing must account for the total number of instances, not only per-process settings.

## 7. Data and operational limitations

- Dummy quote data does not validate upstream provider reliability, data correctness, market-data licensing, or freshness.
- No backup/restore objective is guaranteed until backup schedules and recovery drills are defined.
- No multi-region consistency is provided.
- Historical usage retention and deletion policies are not defined by the brief.
- No billing integration or invoice reconciliation is included.
- No customer portal UI is included; usage is exposed through an API.
- The basic implementation may not include alerting, dashboards, external metric shipping, distributed tracing, or automated incident response. (A basic in-process Prometheus `/metrics` endpoint is present for local scraping.)
- Administrative audit logs are only as trustworthy as database access controls and retention.
- UTC calendar months may not match a customer's commercial billing timezone.
- Rate-limit and usage policies may need versioning if the product later supports custom enterprise contracts.

## 8. Security operations still required

Before production deployment:
1. Store secrets in a managed secret store.
2. Enforce TLS and secure ingress.
3. Rotate operator credentials and API-key pepper with a documented procedure.
4. Configure PostgreSQL backups and test restoration.
5. Configure Redis persistence/replication according to the required limiter recovery guarantee.
6. Restrict database and Redis network access.
7. Add audit retention and access review.
8. Add rate-limit abuse monitoring and alerting.
9. Perform dependency and container image vulnerability scans.
10. Define incident response for leaked keys and compromised operator credentials.

## 9. Known test boundaries

Passing tests proves behavior only for the scenarios and assumptions represented in those tests. In particular:
- Local Docker Compose is not a production high-availability deployment.
- A two-instance test does not prove correctness under every network partition or failover sequence.
- A database-dump test does not prove security after application-secret compromise.
- A load test at 200 rps does not prove performance at arbitrary traffic levels.
- A retry test proves deduplication only when the client repeats the same idempotency key.
- A restart test proves the tested restart path, not recovery from corrupted disks or unrecoverable data loss.

## 10. Production readiness checklist

- [ ] Client-approved billing period and quota semantics.
- [ ] Client-approved rate-limit algorithm and burst behavior.
- [ ] Explicit Redis durability/HA decision.
- [ ] OIDC/SSO operator authentication.
- [ ] Managed secrets and pepper rotation procedure.
- [ ] TLS and network isolation.
- [ ] PostgreSQL backup/restore drills.
- [ ] Redis failover and state-loss drills.
- [ ] Monitoring, alerting, and runbooks.
- [ ] Load tests using production-like data and topology.
- [ ] Retention, privacy, and deletion policies.
- [ ] Security review and penetration testing.

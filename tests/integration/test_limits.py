from __future__ import annotations

import asyncio

from httpx import AsyncClient
from tests.helpers import auth, provision


async def test_short_window_limit_returns_429_with_retry_after(client: AsyncClient) -> None:
    _, _, key = await provision(
        client, name="window", short_window_limit=1, short_window_seconds=3600
    )

    first = await client.get("/v1/quote", headers=auth(key["key"]))
    assert first.status_code == 200, first.text

    second = await client.get("/v1/quote", headers=auth(key["key"]))
    assert second.status_code == 429
    body = second.json()
    assert body["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    assert body["error"]["retry_after_seconds"] >= 1
    assert int(second.headers["Retry-After"]) >= 1
    assert second.headers["X-RateLimit-Remaining"] == "0"


async def test_monthly_quota_limit_returns_429(client: AsyncClient) -> None:
    _, _, key = await provision(client, name="quota", short_window_limit=1000, monthly_allowance=2)

    for _ in range(2):
        response = await client.get("/v1/quote", headers=auth(key["key"]))
        assert response.status_code == 200, response.text

    blocked = await client.get("/v1/quote", headers=auth(key["key"]))
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["error"]["code"] == "MONTHLY_QUOTA_EXCEEDED"
    assert body["error"]["reset_at"].endswith("Z")
    assert int(blocked.headers["Retry-After"]) > 0


async def test_concurrent_requests_cannot_exceed_short_window_limit(
    client: AsyncClient,
) -> None:
    _, _, key = await provision(
        client, name="window-concurrency", short_window_limit=5, short_window_seconds=3600
    )

    responses = await asyncio.gather(
        *(client.get("/v1/quote", headers=auth(key["key"])) for _ in range(20))
    )
    statuses = [response.status_code for response in responses]
    assert statuses.count(200) == 5
    assert statuses.count(429) == 15


async def test_concurrent_requests_cannot_exceed_monthly_quota(client: AsyncClient) -> None:
    _, _, key = await provision(
        client,
        name="quota-concurrency",
        short_window_limit=1000,
        short_window_seconds=1,
        monthly_allowance=5,
    )

    responses = await asyncio.gather(
        *(client.get("/v1/quote", headers=auth(key["key"])) for _ in range(20))
    )
    statuses = [response.status_code for response in responses]
    assert statuses.count(200) == 5
    assert statuses.count(429) == 15

    usage = await client.get("/usage", headers=auth(key["key"]))
    assert usage.status_code == 200
    assert usage.json()["used"] == 5
    assert usage.json()["remaining"] == 0

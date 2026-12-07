from __future__ import annotations

from httpx import AsyncClient
from tests.helpers import auth, provision


async def test_idempotent_replay_does_not_double_count(client: AsyncClient) -> None:
    _, _, key = await provision(client, name="idem")
    headers = {**auth(key["key"]), "Idempotency-Key": "stable-key-1"}

    first = await client.get("/v1/quote", headers=headers)
    assert first.status_code == 200, first.text
    second = await client.get("/v1/quote", headers=headers)
    assert second.status_code == 200, second.text
    assert first.json()["request_id"] == second.json()["request_id"]

    usage = await client.get("/usage", headers=auth(key["key"]))
    assert usage.json()["used"] == 1


async def test_same_idempotency_key_different_request_conflicts(client: AsyncClient) -> None:
    _, _, key = await provision(client, name="idem-conflict")
    base = auth(key["key"])
    headers = {**base, "Idempotency-Key": "stable-key-2"}

    first = await client.get("/v1/quote?symbol=ACME", headers=headers)
    assert first.status_code == 200, first.text

    conflict = await client.get("/v1/quote?symbol=OTHER", headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


async def test_without_idempotency_key_each_request_counts(client: AsyncClient) -> None:
    _, _, key = await provision(client, name="no-idem")
    for _ in range(2):
        assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 200
    usage = await client.get("/usage", headers=auth(key["key"]))
    assert usage.json()["used"] == 2

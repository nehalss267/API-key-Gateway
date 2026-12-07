from __future__ import annotations

from httpx import AsyncClient
from tests.helpers import OPERATOR_HEADERS, auth, provision


async def test_cache_hit_still_verifies_secret(client: AsyncClient) -> None:
    _, _, key = await provision(client)
    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 200

    public_key_id = key["key_id"]
    forged = f"qk_{public_key_id}_not-the-real-secret"
    response = await client.get("/v1/quote", headers=auth(forged))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_API_KEY"


async def test_cached_key_is_invalidated_on_revoke(client: AsyncClient) -> None:
    _, _, key = await provision(client)
    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 200

    revoke = await client.delete(f"/admin/keys/{key['key_id']}", headers=OPERATOR_HEADERS)
    assert revoke.status_code == 200, revoke.text

    response = await client.get("/v1/quote", headers=auth(key["key"]))
    assert response.status_code == 401


async def test_cached_key_is_invalidated_on_rotation(client: AsyncClient) -> None:
    _, _, key = await provision(client)
    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 200

    rotate = await client.post(
        f"/admin/keys/{key['key_id']}/rotate",
        headers=OPERATOR_HEADERS,
        json={"overlap_seconds": 0},
    )
    assert rotate.status_code == 200, rotate.text

    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 401
    new_key = rotate.json()["new_key"]
    assert (await client.get("/v1/quote", headers=auth(new_key))).status_code == 200


async def test_cached_key_is_invalidated_on_organization_disable(client: AsyncClient) -> None:
    _, organization, key = await provision(client)
    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 200

    disable = await client.patch(
        f"/admin/organizations/{organization['id']}",
        headers=OPERATOR_HEADERS,
        json={"status": "disabled"},
    )
    assert disable.status_code == 200, disable.text

    response = await client.get("/v1/quote", headers=auth(key["key"]))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ORGANIZATION_DISABLED"


async def test_cached_plan_limits_are_invalidated_on_plan_update(client: AsyncClient) -> None:
    plan, _, key = await provision(client, monthly_allowance=100_000)
    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 200

    update = await client.patch(
        f"/admin/plans/{plan['id']}",
        headers=OPERATOR_HEADERS,
        json={"monthly_allowance": 0},
    )
    assert update.status_code == 200, update.text

    response = await client.get("/v1/quote", headers=auth(key["key"]))
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "MONTHLY_QUOTA_EXCEEDED"

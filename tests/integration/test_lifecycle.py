from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import select
from tests.helpers import OPERATOR_HEADERS, auth, provision

from app.db.session import SessionFactory
from app.models.models import ApiKey


async def test_create_org_key_and_call_quote(client: AsyncClient) -> None:
    plan, organization, key = await provision(client)

    response = await client.get("/v1/quote", headers=auth(key["key"]))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["symbol"] == "ACME"
    assert body["request_id"].startswith("req_")
    assert response.headers["X-RateLimit-Limit"] == str(plan["short_window_limit"])
    assert response.headers["X-MonthlyQuota-Limit"] == str(plan["monthly_allowance"])
    assert response.headers["X-Request-Id"] == body["request_id"]

    usage = await client.get("/usage", headers=auth(key["key"]))
    assert usage.status_code == 200, usage.text
    assert usage.json()["organization_id"] == organization["id"]


async def test_missing_and_invalid_keys_are_rejected(client: AsyncClient) -> None:
    _, _, _ = await provision(client)

    missing = await client.get("/v1/quote")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "INVALID_API_KEY"

    invalid = await client.get("/v1/quote", headers=auth("qk_0123456789abcdef_bogus"))
    assert invalid.status_code == 401


async def test_database_stores_no_usable_raw_key(client: AsyncClient) -> None:
    _, _, key = await provision(client)
    raw_credential = key["key"]
    raw_secret = raw_credential.split("_", 2)[2]

    async with SessionFactory() as session:
        stored = list((await session.execute(select(ApiKey))).scalars().all())

    assert stored
    for row in stored:
        assert raw_credential not in row.secret_digest
        assert raw_secret not in row.secret_digest
        assert raw_credential != row.secret_digest

    digest_as_credential = await client.get("/v1/quote", headers=auth(stored[0].secret_digest))
    assert digest_as_credential.status_code == 401


async def test_rotation_overlap_then_revoke(client: AsyncClient) -> None:
    _, organization, key = await provision(client)
    old_key = key["key"]
    old_key_id = key["key_id"]

    rotate = await client.post(
        f"/admin/keys/{old_key_id}/rotate",
        headers=OPERATOR_HEADERS,
        json={"overlap_seconds": 3600},
    )
    assert rotate.status_code == 200, rotate.text
    rotated = rotate.json()
    new_key = rotated["new_key"]

    assert (await client.get("/v1/quote", headers=auth(old_key))).status_code == 200
    assert (await client.get("/v1/quote", headers=auth(new_key))).status_code == 200

    revoke = await client.delete(f"/admin/keys/{old_key_id}", headers=OPERATOR_HEADERS)
    assert revoke.status_code == 200, revoke.text
    assert revoke.json()["status"] == "revoked"

    assert (await client.get("/v1/quote", headers=auth(old_key))).status_code == 401
    assert (await client.get("/v1/quote", headers=auth(new_key))).status_code == 200

    keys = await client.get(
        f"/admin/organizations/{organization['id']}/keys", headers=OPERATOR_HEADERS
    )
    assert keys.status_code == 200
    assert all("secret" not in item for item in keys.json()["items"])


async def test_zero_overlap_rotation_revokes_immediately(client: AsyncClient) -> None:
    _, _, key = await provision(client)
    rotate = await client.post(
        f"/admin/keys/{key['key_id']}/rotate",
        headers=OPERATOR_HEADERS,
        json={"overlap_seconds": 0},
    )
    assert rotate.status_code == 200, rotate.text
    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 401


async def test_disabled_organization_is_forbidden(client: AsyncClient) -> None:
    _, organization, key = await provision(client)
    disable = await client.patch(
        f"/admin/organizations/{organization['id']}",
        headers=OPERATOR_HEADERS,
        json={"status": "disabled"},
    )
    assert disable.status_code == 200, disable.text

    response = await client.get("/v1/quote", headers=auth(key["key"]))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ORGANIZATION_DISABLED"


async def test_expired_key_is_rejected(client: AsyncClient) -> None:
    _, organization, _ = await provision(client)
    expired = await client.post(
        f"/admin/organizations/{organization['id']}/keys",
        headers=OPERATOR_HEADERS,
        json={"expires_at": "2000-01-01T00:00:00Z"},
    )
    assert expired.status_code == 201, expired.text
    response = await client.get("/v1/quote", headers=auth(expired.json()["key"]))
    assert response.status_code == 401

from __future__ import annotations

from httpx import AsyncClient
from tests.helpers import OPERATOR_HEADERS, auth, create_key, create_organization, create_plan


async def test_customer_key_cannot_use_admin_routes(client: AsyncClient) -> None:
    plan = await create_plan(client, name="iso-plan")
    organization = await create_organization(client, plan_id=plan["id"], name="iso-org")
    key = await create_key(client, organization_id=organization["id"])

    response = await client.get("/admin/organizations", headers=auth(key["key"]))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_usage_is_scoped_to_authenticated_organization(client: AsyncClient) -> None:
    plan = await create_plan(client, name="shared-plan", short_window_limit=100)
    org_a = await create_organization(client, plan_id=plan["id"], name="tenant-a")
    org_b = await create_organization(client, plan_id=plan["id"], name="tenant-b")
    key_a = await create_key(client, organization_id=org_a["id"])
    key_b = await create_key(client, organization_id=org_b["id"])

    for _ in range(2):
        assert (await client.get("/v1/quote", headers=auth(key_a["key"]))).status_code == 200
    assert (await client.get("/v1/quote", headers=auth(key_b["key"]))).status_code == 200

    usage_a = (await client.get("/usage", headers=auth(key_a["key"]))).json()
    usage_b = (await client.get("/usage", headers=auth(key_b["key"]))).json()

    assert usage_a["organization_id"] == org_a["id"]
    assert usage_b["organization_id"] == org_b["id"]
    assert usage_a["used"] == 2
    assert usage_b["used"] == 1

    operator_view = await client.get(
        f"/admin/organizations/{org_b['id']}/usage", headers=OPERATOR_HEADERS
    )
    assert operator_view.status_code == 200
    assert operator_view.json()["used"] == 1
    assert operator_view.json()["by_key"][0]["key_id"] == key_b["key_id"]


async def test_operator_routes_require_operator_token(client: AsyncClient) -> None:
    no_auth = await client.get("/admin/organizations")
    assert no_auth.status_code == 403

    wrong = await client.get(
        "/admin/organizations", headers={"Authorization": "Bearer not-the-operator"}
    )
    assert wrong.status_code == 403

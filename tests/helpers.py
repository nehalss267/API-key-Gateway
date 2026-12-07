from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from app.config import get_settings

OPERATOR_HEADERS = {"Authorization": f"Bearer {get_settings().operator_token}"}


async def create_plan(
    client: AsyncClient,
    *,
    name: str = "test-plan",
    short_window_limit: int = 10,
    short_window_seconds: int = 1,
    monthly_allowance: int = 100_000,
) -> dict[str, Any]:
    response = await client.post(
        "/admin/plans",
        headers=OPERATOR_HEADERS,
        json={
            "name": name,
            "short_window_limit": short_window_limit,
            "short_window_seconds": short_window_seconds,
            "monthly_allowance": monthly_allowance,
            "is_active": True,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def create_organization(
    client: AsyncClient, *, plan_id: str, name: str = "test-org"
) -> dict[str, Any]:
    response = await client.post(
        "/admin/organizations",
        headers=OPERATOR_HEADERS,
        json={"name": name, "plan_id": plan_id},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def create_key(client: AsyncClient, *, organization_id: str) -> dict[str, Any]:
    response = await client.post(
        f"/admin/organizations/{organization_id}/keys",
        headers=OPERATOR_HEADERS,
        json={},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def provision(
    client: AsyncClient,
    *,
    name: str = "test",
    short_window_limit: int = 10,
    short_window_seconds: int = 1,
    monthly_allowance: int = 100_000,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    plan = await create_plan(
        client,
        name=f"{name}-plan",
        short_window_limit=short_window_limit,
        short_window_seconds=short_window_seconds,
        monthly_allowance=monthly_allowance,
    )
    organization = await create_organization(client, plan_id=plan["id"], name=f"{name}-org")
    key = await create_key(client, organization_id=organization["id"])
    return plan, organization, key


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}

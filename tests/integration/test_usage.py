from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import func, select
from tests.helpers import auth, provision

from app.db.session import SessionFactory
from app.models.models import UsageEvent


async def test_usage_reconciles_with_durable_events(client: AsyncClient) -> None:
    plan, organization, key = await provision(
        client, name="usage", short_window_limit=100, monthly_allowance=1000
    )

    for _ in range(3):
        response = await client.get("/v1/quote", headers=auth(key["key"]))
        assert response.status_code == 200, response.text

    usage_response = await client.get("/usage", headers=auth(key["key"]))
    assert usage_response.status_code == 200, usage_response.text
    usage = usage_response.json()
    assert usage["organization_id"] == organization["id"]
    assert usage["used"] == 3
    assert usage["remaining"] == plan["monthly_allowance"] - 3
    assert sum(day["requests"] for day in usage["daily"]) == 3
    assert usage["plan"]["monthly_allowance"] == plan["monthly_allowance"]

    async with SessionFactory() as session:
        count = (
            await session.execute(
                select(func.count())
                .select_from(UsageEvent)
                .where(UsageEvent.organization_id == organization["id"])
            )
        ).scalar_one()
    assert count == 3


async def test_usage_is_visible_after_new_session(client: AsyncClient) -> None:
    _, _, key = await provision(client, name="usage-restart")
    assert (await client.get("/v1/quote", headers=auth(key["key"]))).status_code == 200

    async with SessionFactory() as session:
        count = (await session.execute(select(func.count()).select_from(UsageEvent))).scalar_one()
    assert count == 1

    usage = await client.get("/usage", headers=auth(key["key"]))
    assert usage.status_code == 200
    assert usage.json()["used"] == 1

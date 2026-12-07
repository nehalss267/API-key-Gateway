from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import digest_secret, generate_key
from app.db.session import SessionFactory, engine
from app.models.models import ACTIVE, ApiKey, Organization, Plan

PLANS: list[tuple[str, int, int, int]] = [
    ("free", 5, 1, 1_000),
    ("pro", 10, 1, 100_000),
    ("enterprise", 50, 1, 1_000_000),
]

ORG_NAMES = ["seed-org-1", "seed-org-2", "seed-org-3"]


async def _get_or_create_plan(session: AsyncSession, spec: tuple[str, int, int, int]) -> Plan:
    name, limit, window, allowance = spec
    plan = (await session.execute(select(Plan).where(Plan.name == name))).scalar_one_or_none()
    if plan is None:
        plan = Plan(
            name=name,
            short_window_limit=limit,
            short_window_seconds=window,
            monthly_allowance=allowance,
            is_active=True,
        )
        session.add(plan)
        await session.flush()
    return plan


async def main() -> None:
    settings = get_settings()
    keys: list[dict[str, str]] = []
    async with SessionFactory() as session:
        plans = {spec[0]: await _get_or_create_plan(session, spec) for spec in PLANS}
        pro = plans["pro"]

        for name in ORG_NAMES:
            organization = (
                await session.execute(select(Organization).where(Organization.name == name))
            ).scalar_one_or_none()
            if organization is None:
                organization = Organization(name=name, status=ACTIVE, plan_id=pro.id)
                session.add(organization)
                await session.flush()

            existing_key = (
                await session.execute(
                    select(ApiKey).where(
                        ApiKey.organization_id == organization.id, ApiKey.status == ACTIVE
                    )
                )
            ).scalar_one_or_none()
            if existing_key is None:
                generated = generate_key()
                session.add(
                    ApiKey(
                        public_key_id=generated.public_key_id,
                        display_prefix=generated.display_prefix,
                        organization_id=organization.id,
                        secret_digest=digest_secret(generated.secret, settings.api_key_pepper),
                        status=ACTIVE,
                    )
                )
                keys.append({"organization": name, "key": generated.credential})
            else:
                keys.append(
                    {
                        "organization": name,
                        "key_id": existing_key.public_key_id,
                        "note": "existing key; raw value not recoverable",
                    }
                )
        await session.commit()

    output = Path("scripts/keys.json")
    output.write_text(json.dumps(keys, indent=2), encoding="utf-8")
    print(f"Seeded {len(ORG_NAMES)} organizations. Credentials saved to {output}.")
    for item in keys:
        if "key" in item:
            print(f"  {item['organization']}: {item['key']}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())

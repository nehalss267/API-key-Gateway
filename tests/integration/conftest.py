from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy import text

from app.core import metrics
from app.core.redis_client import get_redis
from app.db.session import SessionFactory, engine

TABLES = (
    "admin_audit_events",
    "idempotency_records",
    "usage_events",
    "monthly_usage",
    "api_keys",
    "organizations",
    "plans",
)


@pytest.fixture(scope="session")
def event_loop() -> Iterator[asyncio.AbstractEventLoop]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="session", autouse=True)
def apply_migrations() -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
    )


@pytest.fixture(autouse=True)
async def clean_state() -> AsyncIterator[None]:
    async with SessionFactory() as session:
        await session.execute(text(f"TRUNCATE TABLE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
        await session.commit()
    await get_redis().flushdb()
    metrics.reset()
    yield


@pytest.fixture(scope="session", autouse=True)
async def dispose_engine() -> AsyncIterator[None]:
    yield
    await engine.dispose()

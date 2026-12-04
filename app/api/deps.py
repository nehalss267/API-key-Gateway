from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, TypeAlias

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis_client import get_redis
from app.db.session import get_session
from app.services.auth import require_operator


async def db_session() -> AsyncIterator[AsyncSession]:
    async for session in get_session():
        yield session


def redis_client() -> Redis:
    return get_redis()


def operator_actor(request: Request) -> str:
    return require_operator(request)


SessionDep: TypeAlias = Annotated[AsyncSession, Depends(db_session)]
RedisDep: TypeAlias = Annotated[Redis, Depends(redis_client)]
OperatorDep: TypeAlias = Annotated[str, Depends(operator_actor)]

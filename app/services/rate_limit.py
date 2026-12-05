from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass
from typing import cast

from redis.asyncio import Redis

TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_second = tonumber(ARGV[2])
local ttl_ms = tonumber(ARGV[3])

local now_parts = redis.call('TIME')
local now_ms = tonumber(now_parts[1]) * 1000 + math.floor(tonumber(now_parts[2]) / 1000)

local bucket = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(bucket[1])
local last_ms = tonumber(bucket[2])

if tokens == nil or last_ms == nil then
  tokens = capacity
  last_ms = now_ms
end

local elapsed_seconds = math.max(0, now_ms - last_ms) / 1000.0
tokens = math.min(capacity, tokens + elapsed_seconds * refill_per_second)

local allowed = 0
local retry_after = 0
if tokens >= 1 then
  allowed = 1
  tokens = tokens - 1
else
  local deficit = 1 - tokens
  if refill_per_second > 0 then
    retry_after = math.ceil(deficit / refill_per_second)
  else
    retry_after = ttl_ms / 1000
  end
end

redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now_ms))
redis.call('PEXPIRE', key, ttl_ms)

local missing = capacity - tokens
local reset_at_seconds
if refill_per_second > 0 then
  reset_at_seconds = math.ceil((now_ms + (missing / refill_per_second) * 1000) / 1000)
else
  reset_at_seconds = math.ceil(now_ms / 1000)
end

return {allowed, math.floor(tokens), retry_after, reset_at_seconds}
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    window_seconds: int
    remaining: int
    retry_after_seconds: int
    reset_at_epoch: int


def bucket_key(organization_id: str, limit: int, window_seconds: int) -> str:
    return f"ratelimit:tb:{organization_id}:{limit}:{window_seconds}"


async def consume_token(
    redis: Redis, organization_id: str, limit: int, window_seconds: int
) -> RateLimitResult:
    capacity = float(limit)
    refill_per_second = limit / window_seconds
    ttl_ms = max(2 * window_seconds * 1000 + 1000, 1000)
    pending = cast(
        "Awaitable[list[int]]",
        redis.eval(
            TOKEN_BUCKET_LUA,
            1,
            bucket_key(organization_id, limit, window_seconds),
            str(capacity),
            str(refill_per_second),
            str(ttl_ms),
        ),
    )
    raw = await pending
    allowed, remaining, retry_after, reset_at = (int(value) for value in raw)
    return RateLimitResult(
        allowed=bool(allowed),
        limit=limit,
        window_seconds=window_seconds,
        remaining=max(remaining, 0),
        retry_after_seconds=max(retry_after, 0),
        reset_at_epoch=reset_at,
    )

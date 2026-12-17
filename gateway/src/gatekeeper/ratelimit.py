from __future__ import annotations

import logging
from dataclasses import dataclass

import redis.asyncio as aioredis

log = logging.getLogger("gatekeeper.ratelimit")

# Atomic token bucket in Redis: capacity = limit, refills limit/60 tokens per second.
# Uses Redis server time so multiple gateway replicas agree on the clock.
TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_ms = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts = tonumber(data[2])
if tokens == nil then
  tokens = capacity
  ts = now
end
local delta = math.max(0, now - ts)
tokens = math.min(capacity, tokens + delta * refill_per_ms)
local allowed = 0
local retry_ms = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry_ms = math.ceil((cost - tokens) / refill_per_ms)
end
redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', now)
redis.call('PEXPIRE', key, math.ceil(capacity / refill_per_ms) + 1000)
return {allowed, math.floor(tokens), retry_ms}
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_ms: int
    limit: int


class RateLimiter:
    def __init__(self, redis: aioredis.Redis, fail_open: bool = True):
        self.redis = redis
        self.fail_open = fail_open
        self._script = redis.register_script(TOKEN_BUCKET_LUA)

    async def check(self, tenant_id: str, rpm: int) -> RateLimitResult:
        try:
            allowed, remaining, retry_ms = await self._script(
                keys=[f"rl:{tenant_id}"], args=[rpm, rpm / 60_000.0, 1]
            )
        except Exception as exc:  # Redis down or timing out
            log.warning("rate limiter unavailable: %r", exc)
            if self.fail_open:
                return RateLimitResult(True, rpm, 0, rpm)
            return RateLimitResult(False, 0, 1000, rpm)
        return RateLimitResult(bool(allowed), int(remaining), int(retry_ms), rpm)

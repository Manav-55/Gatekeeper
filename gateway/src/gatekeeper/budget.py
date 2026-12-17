from __future__ import annotations

import logging
from datetime import UTC, datetime

import redis.asyncio as aioredis

from .db import Database

log = logging.getLogger("gatekeeper.budget")


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class BudgetTracker:
    """Month-to-date spend per tenant, kept in Redis (INCRBYFLOAT) and seeded from request_logs.

    Enforcement is check-before / add-after, so requests already in flight when a tenant crosses
    its budget can overshoot it slightly. That is the usual trade-off for not serialising requests.
    """

    def __init__(self, redis: aioredis.Redis, db: Database, fail_open: bool = True):
        self.redis = redis
        self.db = db
        self.fail_open = fail_open

    @staticmethod
    def _key(tenant_id: str) -> str:
        return f"budget:{tenant_id}:{datetime.now(UTC):%Y%m}"

    async def spent(self, tenant_id: str) -> float:
        key = self._key(tenant_id)
        try:
            value = await self.redis.get(key)
            if value is not None:
                return float(value)
            async with self.db.tenant(tenant_id) as conn:
                total = await conn.fetchval(
                    "SELECT COALESCE(SUM(cost_usd), 0) FROM request_logs WHERE tenant_id = $1 AND created_at >= $2",
                    tenant_id, month_start(),
                )
            await self.redis.set(key, float(total), nx=True, ex=35 * 86400)
            return float(total)
        except Exception as exc:
            log.warning("budget lookup failed: %r", exc)
            if self.fail_open:
                return 0.0
            raise

    async def add(self, tenant_id: str, usd: float) -> None:
        if usd <= 0:
            return
        try:
            await self.spent(tenant_id)   # make sure the counter is seeded before incrementing
            await self.redis.incrbyfloat(self._key(tenant_id), usd)
        except Exception as exc:
            log.warning("budget update failed: %r", exc)

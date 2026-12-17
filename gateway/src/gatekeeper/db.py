from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg


async def _init_connection(conn: asyncpg.Connection) -> None:
    for typ in ("json", "jsonb"):
        await conn.set_type_codec(typ, encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


class Database:
    """asyncpg pool with helpers that scope every transaction to a tenant.

    Row-level security policies read two transaction-local settings:
      app.tenant_id  - the tenant whose rows are visible
      app.is_admin   - 'true' lifts the tenant filter (admin API and background jobs only)
    `set_config(..., true)` makes them transaction-local, so they can never leak to the
    next request that reuses the pooled connection.
    """

    def __init__(self, dsn: str, min_size: int = 2, max_size: int = 20):
        self.dsn = dsn
        self.min_size = min_size
        self.max_size = max_size
        self.pool: asyncpg.Pool | None = None

    async def start(self) -> None:
        self.pool = await asyncpg.create_pool(
            self.dsn, min_size=self.min_size, max_size=self.max_size, init=_init_connection
        )

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()

    @asynccontextmanager
    async def tenant(self, tenant_id: str) -> AsyncIterator[asyncpg.Connection]:
        assert self.pool is not None, "Database.start() was not called"
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "SELECT set_config('app.tenant_id', $1, true), set_config('app.is_admin', 'false', true)",
                str(tenant_id),
            )
            yield conn

    @asynccontextmanager
    async def admin(self) -> AsyncIterator[asyncpg.Connection]:
        assert self.pool is not None, "Database.start() was not called"
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "SELECT set_config('app.tenant_id', '', true), set_config('app.is_admin', 'true', true)"
            )
            yield conn

    async def ping(self) -> bool:
        assert self.pool is not None
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT 1") == 1

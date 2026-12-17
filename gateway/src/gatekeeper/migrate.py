"""Apply SQL migrations as the database owner, then set the app role's password.

    python -m gatekeeper.migrate

Runs as a one-shot container (`migrate` in docker-compose) before the gateway starts.
"""
from __future__ import annotations

import asyncio
from importlib import resources

import asyncpg

from .config import get_settings

LOCK_KEY = 727274


async def run() -> None:
    settings = get_settings()
    conn = await asyncpg.connect(settings.database_admin_url)
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", LOCK_KEY)
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        applied = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}

        folder = resources.files("gatekeeper") / "migrations"
        files = sorted((f for f in folder.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
        for f in files:
            if f.name in applied:
                continue
            sql = f.read_text(encoding="utf-8").replace("__EMBED_DIM__", str(settings.embed_dim))
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute("INSERT INTO schema_migrations (version) VALUES ($1)", f.name)
            print(f"applied {f.name}")

        if settings.database_app_password:
            stmt = await conn.fetchval(
                "SELECT format('ALTER ROLE gatekeeper_app PASSWORD %L', $1::text)",
                settings.database_app_password,
            )
            await conn.execute(stmt)
            print("set password for role gatekeeper_app")
        print("migrations up to date")
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", LOCK_KEY)
        await conn.close()


if __name__ == "__main__":
    asyncio.run(run())

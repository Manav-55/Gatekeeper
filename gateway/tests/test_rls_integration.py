"""Row-level-security check against a real, migrated Postgres.

Skipped unless both DSNs are set. With the docker compose stack running:

    export GK_TEST_ADMIN_DSN=postgresql://postgres:<POSTGRES_PASSWORD>@localhost:5432/gatekeeper
    export GK_TEST_APP_DSN=postgresql://gatekeeper_app:<GK_DATABASE_APP_PASSWORD>@localhost:5432/gatekeeper
    pytest tests/test_rls_integration.py -v
"""
import os

import asyncpg
import pytest

ADMIN_DSN = os.getenv("GK_TEST_ADMIN_DSN")
APP_DSN = os.getenv("GK_TEST_APP_DSN")

pytestmark = pytest.mark.skipif(not (ADMIN_DSN and APP_DSN), reason="needs GK_TEST_ADMIN_DSN and GK_TEST_APP_DSN")


async def test_tenants_cannot_see_or_write_each_others_rows():
    admin = await asyncpg.connect(ADMIN_DSN)
    app = await asyncpg.connect(APP_DSN)
    a = b = None
    try:
        a = await admin.fetchval("INSERT INTO tenants (slug, name) VALUES ('rls-a-' || substr(gen_random_uuid()::text, 1, 6), 'A') RETURNING id")
        b = await admin.fetchval("INSERT INTO tenants (slug, name) VALUES ('rls-b-' || substr(gen_random_uuid()::text, 1, 6), 'B') RETURNING id")
        for tenant in (a, b):
            await admin.execute("INSERT INTO request_logs (id, tenant_id, status) VALUES (gen_random_uuid(), $1, 'ok')", tenant)

        async with app.transaction():
            await app.execute("SELECT set_config('app.tenant_id', $1, true), set_config('app.is_admin', 'false', true)", str(a))
            rows = await app.fetch("SELECT tenant_id FROM request_logs")          # deliberately no WHERE clause
            assert {r["tenant_id"] for r in rows} == {a}

        # no tenant context at all -> nothing is visible
        assert await app.fetch("SELECT 1 FROM request_logs") == []

        # writing a row for a different tenant is rejected by the policy's WITH CHECK
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            async with app.transaction():
                await app.execute("SELECT set_config('app.tenant_id', $1, true), set_config('app.is_admin', 'false', true)", str(a))
                await app.execute("INSERT INTO request_logs (id, tenant_id, status) VALUES (gen_random_uuid(), $1, 'ok')", b)

        # the admin context sees both
        async with app.transaction():
            await app.execute("SELECT set_config('app.tenant_id', '', true), set_config('app.is_admin', 'true', true)")
            visible = {r["tenant_id"] for r in await app.fetch("SELECT tenant_id FROM request_logs WHERE tenant_id = ANY($1)", [a, b])}
            assert visible == {a, b}
    finally:
        for tenant in (a, b):
            if tenant is not None:
                await admin.execute("DELETE FROM tenants WHERE id = $1", tenant)
        await admin.close()
        await app.close()

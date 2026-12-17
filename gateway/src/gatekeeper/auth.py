from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass

from .db import Database


@dataclass(frozen=True)
class Tenant:
    id: str
    slug: str
    name: str
    rpm_limit: int
    monthly_budget_usd: float | None
    routing_policy: str
    allowed_models: tuple[str, ...] | None
    cache_enabled: bool
    pii_mode: str
    injection_mode: str
    key_id: str


def hash_key(token: str) -> str:
    # API keys are 256-bit random values, so a plain SHA-256 is enough (no salt / slow hash needed).
    return hashlib.sha256(token.encode()).hexdigest()


def generate_key() -> tuple[str, str, str]:
    """Returns (plaintext key, display prefix, sha256 hash). The plaintext is shown once."""
    token = "gk_" + secrets.token_urlsafe(32)
    return token, token[:10], hash_key(token)


LOOKUP_SQL = """
SELECT t.id, t.slug, t.name, t.rpm_limit, t.monthly_budget_usd, t.routing_policy, t.allowed_models,
       t.cache_enabled, t.pii_mode, t.injection_mode, k.id AS key_id
FROM api_keys k JOIN tenants t ON t.id = k.tenant_id
WHERE k.key_hash = $1 AND k.revoked_at IS NULL AND t.status = 'active'
"""


class AuthService:
    """API key -> tenant, with a small per-process TTL cache.

    A revoked key or suspended tenant keeps working for up to `ttl` seconds (per gateway
    process) - the price of not hitting Postgres on every request.
    """

    def __init__(self, db: Database, ttl: float = 60.0, negative_ttl: float = 10.0, max_entries: int = 10000):
        self.db = db
        self.ttl = ttl
        self.negative_ttl = negative_ttl
        self.max_entries = max_entries
        self._cache: dict[str, tuple[float, Tenant | None]] = {}

    async def authenticate(self, token: str) -> Tenant | None:
        h = hash_key(token)
        now = time.monotonic()
        hit = self._cache.get(h)
        if hit and hit[0] > now:
            return hit[1]
        assert self.db.pool is not None
        async with self.db.pool.acquire() as conn:
            row = await conn.fetchrow(LOOKUP_SQL, h)
        tenant = None
        if row:
            tenant = Tenant(
                id=str(row["id"]), slug=row["slug"], name=row["name"], rpm_limit=row["rpm_limit"],
                monthly_budget_usd=row["monthly_budget_usd"], routing_policy=row["routing_policy"],
                allowed_models=tuple(row["allowed_models"]) if row["allowed_models"] is not None else None,
                cache_enabled=row["cache_enabled"], pii_mode=row["pii_mode"],
                injection_mode=row["injection_mode"], key_id=str(row["key_id"]),
            )
        if len(self._cache) >= self.max_entries:
            self._cache.clear()
        self._cache[h] = (now + (self.ttl if tenant else self.negative_ttl), tenant)
        return tenant

    def invalidate(self) -> None:
        self._cache.clear()

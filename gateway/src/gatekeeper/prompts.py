"""Versioned, per-tenant prompt templates.

Prompts are published by the eval-gated CI pipeline after a merge (POST /admin/.../prompts),
so a version only reaches production once it has passed its golden-set evaluation.
Templates use `{{name}}` placeholders, substituted in a single pass with no expression
language - there is nothing to inject into.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from .db import Database
from .errors import GatewayError

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def render(template: str, variables: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name not in variables:
            raise GatewayError(400, "missing_variable", f"prompt variable '{name}' was not provided")
        return str(variables[name])

    return PLACEHOLDER.sub(repl, template)


def content_hash(system: str, user: str, params: dict, model_hint: str | None) -> str:
    blob = json.dumps({"s": system, "u": user, "p": params, "m": model_hint}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


@dataclass
class RenderedPrompt:
    name: str
    version: int
    messages: list[dict]
    params: dict
    model_hint: str | None


class PromptService:
    def __init__(self, db: Database):
        self.db = db

    async def resolve(self, tenant_id: str, name: str, version: int | None, variables: dict[str, str]) -> RenderedPrompt:
        async with self.db.tenant(tenant_id) as conn:
            if version is not None:
                row = await conn.fetchrow(
                    "SELECT * FROM prompts WHERE tenant_id = $1 AND name = $2 AND version = $3", tenant_id, name, version
                )
            else:
                row = await conn.fetchrow(
                    "SELECT * FROM prompts WHERE tenant_id = $1 AND name = $2 "
                    "ORDER BY is_active DESC, version DESC LIMIT 1", tenant_id, name,
                )
        if row is None:
            raise GatewayError(404, "prompt_not_found", f"prompt '{name}'" + (f" v{version}" if version else "") + " not found")
        messages = []
        if row["system_template"]:
            messages.append({"role": "system", "content": render(row["system_template"], variables)})
        messages.append({"role": "user", "content": render(row["user_template"], variables)})
        return RenderedPrompt(name, row["version"], messages, dict(row["params"] or {}), row["model_hint"])

    async def publish(
        self, tenant_id: str, name: str, system: str, user: str, params: dict,
        model_hint: str | None, note: str | None, activate: bool,
    ) -> tuple[int, bool]:
        """Returns (version, created). Publishing identical content again is a no-op."""
        digest = content_hash(system, user, params, model_hint)
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"{tenant_id}:{name}")
            latest = await conn.fetchrow(
                "SELECT version, content_hash FROM prompts WHERE tenant_id = $1 AND name = $2 "
                "ORDER BY version DESC LIMIT 1", tenant_id, name,
            )
            if latest and latest["content_hash"] == digest:
                version, created = latest["version"], False
            else:
                version, created = (latest["version"] + 1 if latest else 1), True
                await conn.execute(
                    "INSERT INTO prompts (tenant_id, name, version, system_template, user_template, params, "
                    "model_hint, content_hash, note) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
                    tenant_id, name, version, system, user, params, model_hint, digest, note,
                )
            if activate:
                await _set_active(conn, tenant_id, name, version)
        return version, created

    async def activate(self, tenant_id: str, name: str, version: int) -> bool:
        async with self.db.tenant(tenant_id) as conn:
            exists = await conn.fetchval(
                "SELECT 1 FROM prompts WHERE tenant_id = $1 AND name = $2 AND version = $3", tenant_id, name, version
            )
            if not exists:
                return False
            await _set_active(conn, tenant_id, name, version)
        return True


async def _set_active(conn, tenant_id: str, name: str, version: int) -> None:
    """Make exactly one version active.

    Two ordered statements on purpose: the partial unique index (one active row per prompt) is checked
    row by row, so flipping several rows in a single UPDATE could briefly have two active rows.
    """
    await conn.execute(
        "UPDATE prompts SET is_active = false WHERE tenant_id = $1 AND name = $2 AND is_active AND version <> $3",
        tenant_id, name, version,
    )
    await conn.execute(
        "UPDATE prompts SET is_active = true WHERE tenant_id = $1 AND name = $2 AND version = $3", tenant_id, name, version
    )

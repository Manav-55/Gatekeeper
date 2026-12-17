"""Admin API (Bearer GK_ADMIN_TOKEN). Used by the dashboard, the eval-gate publish step, and scripts."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import asyncpg
from fastapi import APIRouter, Depends, Query

from .auth import generate_key
from .budget import month_start
from .context import AppContext
from .deps import get_ctx, require_admin
from .errors import GatewayError
from .schemas import KeyCreate, PromptPublish, TenantCreate, TenantPatch

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


async def _tenant_row(conn: asyncpg.Connection, ref: str) -> asyncpg.Record:
    """Look a tenant up by uuid or slug."""
    try:
        row = await conn.fetchrow("SELECT * FROM tenants WHERE id = $1", uuid.UUID(ref))
    except ValueError:
        row = await conn.fetchrow("SELECT * FROM tenants WHERE slug = $1", ref)
    if row is None:
        raise GatewayError(404, "tenant_not_found", f"tenant '{ref}' not found")
    return row


def _check_models(ctx: AppContext, models: list[str] | None) -> None:
    for m in models or []:
        if m not in ctx.catalog:
            raise GatewayError(400, "unknown_model", f"'{m}' is not in the model catalog ({', '.join(ctx.catalog)})")


# ------------------------------------------------------------------------------ tenants


@router.get("/tenants")
async def list_tenants(ctx: AppContext = Depends(get_ctx)):
    async with ctx.db.admin() as conn:
        rows = await conn.fetch(
            """
            SELECT t.*, coalesce(u.requests, 0) AS requests_month, coalesce(u.cost_usd, 0) AS cost_month_usd,
                   coalesce(u.cache_hits, 0) AS cache_hits_month, coalesce(u.saved_usd, 0) AS saved_month_usd
            FROM tenants t
            LEFT JOIN (
              SELECT tenant_id, count(*) AS requests, sum(cost_usd) AS cost_usd,
                     count(*) FILTER (WHERE cache_hit) AS cache_hits, sum(cost_saved_usd) AS saved_usd
              FROM request_logs WHERE created_at >= $1 AND status = 'ok' GROUP BY tenant_id
            ) u ON u.tenant_id = t.id
            ORDER BY t.created_at
            """,
            month_start(),
        )
    return [dict(r) for r in rows]


@router.post("/tenants", status_code=201)
async def create_tenant(body: TenantCreate, ctx: AppContext = Depends(get_ctx)):
    _check_models(ctx, body.allowed_models)
    async with ctx.db.admin() as conn:
        try:
            row = await conn.fetchrow(
                """
                INSERT INTO tenants (slug, name, rpm_limit, monthly_budget_usd, routing_policy, allowed_models,
                                     cache_enabled, pii_mode, injection_mode)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING *
                """,
                body.slug, body.name, body.rpm_limit, body.monthly_budget_usd, body.routing_policy,
                body.allowed_models, body.cache_enabled, body.pii_mode, body.injection_mode,
            )
        except asyncpg.UniqueViolationError as exc:
            raise GatewayError(409, "tenant_exists", f"slug '{body.slug}' is already taken") from exc
    return dict(row)


@router.get("/tenants/{ref}")
async def get_tenant(ref: str, ctx: AppContext = Depends(get_ctx)):
    async with ctx.db.admin() as conn:
        tenant = await _tenant_row(conn, ref)
        keys = await conn.fetch(
            "SELECT id, key_prefix, label, created_at, revoked_at FROM api_keys WHERE tenant_id = $1 ORDER BY created_at",
            tenant["id"],
        )
        daily = await conn.fetch(
            """
            SELECT date_trunc('day', created_at) AS day, count(*) AS requests, count(*) FILTER (WHERE cache_hit) AS cache_hits,
                   coalesce(sum(cost_usd), 0) AS cost_usd, coalesce(sum(cost_saved_usd), 0) AS saved_usd
            FROM request_logs WHERE tenant_id = $1 AND status = 'ok' AND created_at >= now() - interval '14 days'
            GROUP BY 1 ORDER BY 1
            """,
            tenant["id"],
        )
        spent = await conn.fetchval(
            "SELECT coalesce(sum(cost_usd), 0) FROM request_logs WHERE tenant_id = $1 AND created_at >= $2",
            tenant["id"], month_start(),
        )
    return {"tenant": dict(tenant), "keys": [dict(k) for k in keys], "daily": [dict(d) for d in daily], "spent_month_usd": spent}


@router.patch("/tenants/{ref}")
async def patch_tenant(ref: str, body: TenantPatch, ctx: AppContext = Depends(get_ctx)):
    changes = body.model_dump(exclude_unset=True)
    _check_models(ctx, changes.get("allowed_models"))
    async with ctx.db.admin() as conn:
        tenant = await _tenant_row(conn, ref)
        if changes:
            sets = ", ".join(f"{col} = ${i + 2}" for i, col in enumerate(changes))   # column names come from the model, not the client
            tenant = await conn.fetchrow(f"UPDATE tenants SET {sets} WHERE id = $1 RETURNING *", tenant["id"], *changes.values())
    ctx.auth.invalidate()
    return dict(tenant)


@router.post("/tenants/{ref}/keys", status_code=201)
async def create_key(ref: str, body: KeyCreate | None = None, ctx: AppContext = Depends(get_ctx)):
    token, prefix, digest = generate_key()
    async with ctx.db.admin() as conn:
        tenant = await _tenant_row(conn, ref)
        row = await conn.fetchrow(
            "INSERT INTO api_keys (tenant_id, key_prefix, key_hash, label) VALUES ($1, $2, $3, $4) RETURNING id, created_at",
            tenant["id"], prefix, digest, body.label if body else None,
        )
    return {"id": row["id"], "tenant": tenant["slug"], "key": token, "prefix": prefix, "note": "store this key now; it is never shown again"}


@router.delete("/tenants/{ref}/keys/{key_id}")
async def revoke_key(ref: str, key_id: uuid.UUID, ctx: AppContext = Depends(get_ctx)):
    async with ctx.db.admin() as conn:
        tenant = await _tenant_row(conn, ref)
        result = await conn.execute(
            "UPDATE api_keys SET revoked_at = now() WHERE id = $1 AND tenant_id = $2 AND revoked_at IS NULL", key_id, tenant["id"]
        )
    if result.endswith(" 0"):
        raise GatewayError(404, "key_not_found", "no active key with that id for this tenant")
    ctx.auth.invalidate()
    return {"revoked": str(key_id)}


# ------------------------------------------------------------------------------ prompts


@router.get("/prompts")
async def list_prompts(tenant: str | None = None, ctx: AppContext = Depends(get_ctx)):
    async with ctx.db.admin() as conn:
        tid = (await _tenant_row(conn, tenant))["id"] if tenant else None
        rows = await conn.fetch(
            """
            SELECT t.slug AS tenant, p.name, p.version, p.is_active, p.note, p.created_at, p.model_hint, p.params,
                   left(p.system_template, 2000) AS system_template, left(p.user_template, 2000) AS user_template,
                   left(p.content_hash, 12) AS content_hash
            FROM prompts p JOIN tenants t ON t.id = p.tenant_id
            WHERE ($1::uuid IS NULL OR p.tenant_id = $1)
            ORDER BY t.slug, p.name, p.version DESC
            """,
            tid,
        )
    return [dict(r) for r in rows]


@router.post("/tenants/{ref}/prompts", status_code=201)
async def publish_prompt(ref: str, body: PromptPublish, ctx: AppContext = Depends(get_ctx)):
    async with ctx.db.admin() as conn:
        tenant = await _tenant_row(conn, ref)
    version, created = await ctx.prompts.publish(
        str(tenant["id"]), body.name, body.system, body.user, body.params, body.model_hint, body.note, body.activate
    )
    return {"tenant": tenant["slug"], "name": body.name, "version": version, "created": created, "active": body.activate}


@router.post("/tenants/{ref}/prompts/{name}/activate")
async def activate_prompt(ref: str, name: str, version: int = Query(ge=1), ctx: AppContext = Depends(get_ctx)):
    async with ctx.db.admin() as conn:
        tenant = await _tenant_row(conn, ref)
    if not await ctx.prompts.activate(str(tenant["id"]), name, version):
        raise GatewayError(404, "prompt_not_found", f"{name} v{version} does not exist")
    return {"tenant": tenant["slug"], "name": name, "active_version": version}


# ------------------------------------------------------------------------------ observability

REQUEST_LIST_COLUMNS = (
    "r.id, t.slug AS tenant, r.created_at, r.status, r.http_status, r.model_requested, r.model_used, r.provider, "
    "r.task_type, r.stream, r.cache_hit, r.cache_similarity, r.prompt_tokens, r.completion_tokens, r.cost_usd, "
    "r.cost_saved_usd, r.latency_ms, r.gateway_overhead_ms, r.fallback_from, r.prompt_name, r.prompt_version, "
    "r.guardrail_flags, r.error, r.trace_id"
)


@router.get("/overview")
async def overview(
    hours: int = Query(24, ge=1, le=24 * 30), tenant: str | None = None, ctx: AppContext = Depends(get_ctx)
):
    bucket_secs = float(max(60, int(hours * 3600 / 48)))
    where = "created_at >= now() - make_interval(hours => $1) AND ($2::uuid IS NULL OR tenant_id = $2)"
    async with ctx.db.admin() as conn:
        tid = (await _tenant_row(conn, tenant))["id"] if tenant else None
        t = await conn.fetchrow(
            f"""
            SELECT count(*) AS requests,
                   count(*) FILTER (WHERE status = 'ok') AS ok,
                   count(*) FILTER (WHERE status = 'error') AS errors,
                   count(*) FILTER (WHERE status IN ('rate_limited', 'budget_exceeded')) AS throttled,
                   count(*) FILTER (WHERE status = 'blocked') AS blocked,
                   count(*) FILTER (WHERE cache_hit) AS cache_hits,
                   count(*) FILTER (WHERE fallback_from IS NOT NULL) AS failovers,
                   coalesce(sum(prompt_tokens), 0) AS prompt_tokens, coalesce(sum(completion_tokens), 0) AS completion_tokens,
                   coalesce(sum(cost_usd), 0) AS cost_usd, coalesce(sum(cost_saved_usd), 0) AS saved_usd,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY gateway_overhead_ms) FILTER (WHERE status = 'ok' AND NOT cache_hit) AS overhead_p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY gateway_overhead_ms) FILTER (WHERE status = 'ok' AND NOT cache_hit) AS overhead_p95_ms,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok' AND cache_hit) AS hit_latency_p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok' AND cache_hit) AS hit_latency_p95_ms,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS latency_p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS latency_p95_ms
            FROM request_logs WHERE {where}
            """,
            hours, tid,
        )
        series = await conn.fetch(
            f"""
            SELECT date_bin(make_interval(secs => $3), created_at, TIMESTAMPTZ '2000-01-01') AS bucket,
                   count(*) AS requests, count(*) FILTER (WHERE cache_hit) AS cache_hits,
                   count(*) FILTER (WHERE status = 'error') AS errors,
                   coalesce(sum(cost_usd), 0) AS cost_usd, coalesce(sum(cost_saved_usd), 0) AS saved_usd
            FROM request_logs WHERE {where} GROUP BY 1 ORDER BY 1
            """,
            hours, tid, bucket_secs,
        )
        by_model = await conn.fetch(
            f"""
            SELECT coalesce(model_used, '-') AS model, count(*) AS requests, coalesce(sum(cost_usd), 0) AS cost_usd,
                   coalesce(avg(latency_ms), 0) AS avg_latency_ms
            FROM request_logs WHERE {where} AND status = 'ok' GROUP BY 1 ORDER BY 2 DESC
            """,
            hours, tid,
        )
        by_tenant = await conn.fetch(
            """
            SELECT t.slug AS tenant, count(*) AS requests, count(*) FILTER (WHERE r.cache_hit) AS cache_hits,
                   coalesce(sum(r.cost_usd), 0) AS cost_usd, coalesce(sum(r.cost_saved_usd), 0) AS saved_usd,
                   coalesce(sum(r.prompt_tokens + r.completion_tokens), 0) AS tokens
            FROM request_logs r JOIN tenants t ON t.id = r.tenant_id
            WHERE r.created_at >= now() - make_interval(hours => $1) AND ($2::uuid IS NULL OR r.tenant_id = $2)
              AND r.status = 'ok'
            GROUP BY 1 ORDER BY 2 DESC
            """,
            hours, tid,
        )
    totals = dict(t)
    ok = totals["ok"] or 0
    spend_without_cache = totals["cost_usd"] + totals["saved_usd"]
    totals["cache_hit_rate"] = (totals["cache_hits"] / ok) if ok else 0.0
    totals["cost_reduction_pct"] = (totals["saved_usd"] / spend_without_cache * 100) if spend_without_cache else 0.0
    totals["error_rate"] = (totals["errors"] / totals["requests"]) if totals["requests"] else 0.0
    return {
        "hours": hours, "totals": totals, "series": [dict(r) for r in series],
        "by_model": [dict(r) for r in by_model], "by_tenant": [dict(r) for r in by_tenant],
        "bucket_seconds": bucket_secs,
    }


@router.get("/requests")
async def list_requests(
    limit: int = Query(50, ge=1, le=200),
    tenant: str | None = None,
    status: str | None = None,
    cache_hit: bool | None = None,
    model: str | None = None,
    before: datetime | None = None,
    ctx: AppContext = Depends(get_ctx),
):
    conds: list[str] = []
    params: list[Any] = []

    def add(cond: str, value: Any) -> None:
        params.append(value)
        conds.append(cond.replace("?", f"${len(params)}"))

    async with ctx.db.admin() as conn:
        if tenant:
            add("r.tenant_id = ?", (await _tenant_row(conn, tenant))["id"])
        if status:
            add("r.status = ?", status)
        if cache_hit is not None:
            add("r.cache_hit = ?", cache_hit)
        if model:
            add("r.model_used = ?", model)
        if before:
            add("r.created_at < ?", before)
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        params.append(limit)
        rows = await conn.fetch(
            f"SELECT {REQUEST_LIST_COLUMNS} FROM request_logs r JOIN tenants t ON t.id = r.tenant_id "
            f"{where} ORDER BY r.created_at DESC LIMIT ${len(params)}",
            *params,
        )
    return [dict(r) for r in rows]


@router.get("/requests/{request_id}")
async def get_request(request_id: uuid.UUID, ctx: AppContext = Depends(get_ctx)):
    async with ctx.db.admin() as conn:
        row = await conn.fetchrow(
            "SELECT r.*, t.slug AS tenant FROM request_logs r JOIN tenants t ON t.id = r.tenant_id WHERE r.id = $1", request_id
        )
        if row is None:
            raise GatewayError(404, "request_not_found", "request not found (it may not have been flushed yet)")
        events = await conn.fetch(
            "SELECT kind, action, detail, created_at FROM guardrail_events WHERE request_id = $1 ORDER BY created_at", request_id
        )
    return {"request": dict(row), "guardrail_events": [dict(e) for e in events]}


@router.get("/guardrail-events")
async def guardrail_events(
    limit: int = Query(100, ge=1, le=500), tenant: str | None = None, kind: str | None = None,
    ctx: AppContext = Depends(get_ctx),
):
    async with ctx.db.admin() as conn:
        tid = (await _tenant_row(conn, tenant))["id"] if tenant else None
        rows = await conn.fetch(
            """
            SELECT e.id, t.slug AS tenant, e.request_id, e.kind, e.action, e.detail, e.created_at
            FROM guardrail_events e JOIN tenants t ON t.id = e.tenant_id
            WHERE ($1::uuid IS NULL OR e.tenant_id = $1) AND ($2::text IS NULL OR e.kind = $2)
            ORDER BY e.created_at DESC LIMIT $3
            """,
            tid, kind, limit,
        )
    return [dict(r) for r in rows]


@router.get("/models")
async def models(ctx: AppContext = Depends(get_ctx)):
    return ctx.router.snapshot()

"""POST /v1/chat/completions - the request pipeline.

    auth -> rate limit -> budget -> prompt render -> guardrails -> cache lookup
         -> route -> upstream call with failover -> meter + cache store + log

Everything after the upstream call that touches Postgres/Redis (metering, cache writes, logging)
is queued or spawned so it never adds latency to the response.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .auth import Tenant
from .cache import CacheHit, CacheKey, make_key
from .context import AppContext
from .deps import authenticate, get_ctx
from .errors import GatewayError
from .failover import OpenedStream, complete_with_failover, open_stream_with_failover
from .guardrails import apply_guardrails
from .models_catalog import ModelSpec
from .providers import ProviderError, StreamChunk, UpstreamRequest
from .router import Candidate, TaskProfile, classify_task
from .schemas import ChatRequest
from .tracing import RequestTrace

log = logging.getLogger("gatekeeper.chat")
router = APIRouter()


def sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, separators=(',', ':'))}\n\n"


async def _chain(first: StreamChunk, rest: AsyncIterator[StreamChunk]) -> AsyncIterator[StreamChunk]:
    yield first
    async for chunk in rest:
        yield chunk


class ChatRun:
    """State for one chat-completion request."""

    def __init__(self, ctx: AppContext, tenant: Tenant, body: ChatRequest, request: Request, trace: RequestTrace):
        self.ctx, self.tenant, self.body, self.request, self.trace = ctx, tenant, body, request, trace
        self.rec: dict = {
            "id": trace.request_id, "tenant_id": tenant.id, "key_id": tenant.key_id, "trace_id": trace.trace_id,
            "model_requested": body.model, "stream": body.stream, "status": "error",
        }
        self.cache_key: CacheKey | None = None
        self.cache_state = "off"          # off | miss | hit | bypass
        self.rl = None
        self.pre_upstream_ms = 0.0
        self._logged = False

    # ------------------------------------------------------------------ logging

    def log(self, **updates) -> None:
        if self._logged:
            return
        self._logged = True
        self.rec.update(updates)
        latency = round(self.trace.now_ms(), 2)
        self.rec["latency_ms"] = latency
        if self.rec.get("gateway_overhead_ms") is None and self.rec.get("upstream_ms") is None:
            self.rec["gateway_overhead_ms"] = latency      # nothing went upstream: it was all gateway time
        self.rec["timeline"] = self.trace.spans
        self.ctx.logwriter.submit_request(self.rec)

    async def execute(self):
        try:
            return await self._execute()
        except GatewayError as exc:
            self.log(
                http_status=exc.status, error=f"{exc.code}: {exc.message}"[:500],
                attempts=exc.attempts or self.rec.get("attempts"),
            )
            raise
        except Exception as exc:
            log.exception("unhandled error in chat pipeline")
            self.log(status="error", http_status=500, error=f"{type(exc).__name__}: {exc}"[:500])
            raise GatewayError(500, "internal_error", "Internal gateway error", "server_error") from exc

    # ------------------------------------------------------------------ pipeline

    async def _execute(self):
        ctx, tenant, body, tr = self.ctx, self.tenant, self.body, self.trace

        unsupported = body.unsupported_fields()
        if unsupported:
            raise GatewayError(400, "unsupported_parameter", f"{', '.join(unsupported)} is not supported by this gateway yet")
        if body.n != 1:
            raise GatewayError(400, "unsupported_parameter", "n must be 1")

        # 1. rate limit
        with tr.span("ratelimit") as sp:
            rl = await ctx.limiter.check(tenant.id, tenant.rpm_limit)
            sp.set(**{"gatekeeper.allowed": rl.allowed, "gatekeeper.remaining": rl.remaining})
        self.rl = rl
        if not rl.allowed:
            self.rec["status"] = "rate_limited"
            raise GatewayError(
                429, "rate_limit_exceeded", f"Rate limit of {tenant.rpm_limit} requests/minute exceeded", "rate_limit_error",
                headers={
                    "Retry-After": str(max(1, math.ceil(rl.retry_after_ms / 1000))),
                    "x-ratelimit-limit-requests": str(rl.limit), "x-ratelimit-remaining-requests": "0",
                },
            )

        # 2. monthly budget
        if tenant.monthly_budget_usd is not None:
            with tr.span("budget") as sp:
                spent = await ctx.budget.spent(tenant.id)
                sp.set(**{"gatekeeper.spent_usd": round(spent, 6), "gatekeeper.budget_usd": tenant.monthly_budget_usd})
            if spent >= tenant.monthly_budget_usd:
                self.rec["status"] = "budget_exceeded"
                raise GatewayError(
                    429, "insufficient_quota",
                    f"Monthly budget of ${tenant.monthly_budget_usd:.2f} is used up (${spent:.4f} spent)", "insufficient_quota",
                )

        # 3. prompt template + sampling parameters
        messages, defaults, hint = await self._build_messages()
        temperature = body.temperature if body.temperature is not None else defaults.get("temperature")
        max_tokens = body.effective_max_tokens() or defaults.get("max_tokens")
        top_p = body.top_p if body.top_p is not None else defaults.get("top_p")
        requested = hint if (body.model == "auto" and hint) else body.model

        # 4. guardrails
        with tr.span("guardrails") as sp:
            result = apply_guardrails(messages, tenant.pii_mode, tenant.injection_mode)
            sp.set(**{"gatekeeper.guardrail_flags": ",".join(result.flags) or None, "gatekeeper.blocked": result.blocked})
        for event in result.events:
            ctx.logwriter.submit_guardrail({"tenant_id": tenant.id, "request_id": tr.request_id, **event})
        self.rec["guardrail_flags"] = result.flags or None
        if result.blocked:
            self.rec["status"] = "blocked"
            raise GatewayError(400, "guardrail_blocked", f"Request blocked by the {result.blocked} guardrail")
        messages = result.messages

        # 5. semantic cache
        task_hint = self.request.headers.get("x-gatekeeper-task") or (body.gatekeeper.task if body.gatekeeper else None)
        task = classify_task(messages, max_tokens, task_hint)
        self.rec["task_type"] = task.kind

        bypass = (body.gatekeeper is not None and body.gatekeeper.cache == "bypass") or \
            self.request.headers.get("x-gatekeeper-cache", "").lower() == "bypass"
        eligible = (
            ctx.settings.cache_enabled and tenant.cache_enabled
            and temperature is not None and temperature <= ctx.settings.cache_max_temperature
        )
        if eligible and bypass:
            self.cache_state = "bypass"
        elif eligible:
            self.cache_state = "miss"
            self.cache_key = make_key(messages, requested, temperature, max_tokens)
            hit = None
            try:
                with tr.span("cache.lookup") as sp:
                    hit, similarity = await ctx.cache.lookup(tenant.id, self.cache_key)
                    sp.set(**{"gatekeeper.cache_hit": hit is not None, "gatekeeper.cache_similarity": similarity})
            except Exception as exc:  # a broken cache must never fail the request
                log.warning("cache lookup failed: %r", exc)
            if hit is not None:
                return self._serve_cache_hit(hit)

        # 6. route + call upstream
        no_fallback = (body.gatekeeper is not None and not body.gatekeeper.fallback) or \
            "x-gatekeeper-no-fallback" in self.request.headers
        with tr.span("route") as sp:
            candidates = ctx.router.plan(requested, tenant.routing_policy, task, tenant.allowed_models, not no_fallback)
            sp.set(**{"gatekeeper.candidates": ",".join(c.spec.id for c in candidates), "gatekeeper.task": task.kind})
        self.rec["route_reason"] = candidates[0].reason

        upstream_req = UpstreamRequest(messages, temperature, max_tokens, top_p, body.stop_list())
        self.pre_upstream_ms = tr.now_ms()
        if body.stream:
            return await self._stream(candidates, upstream_req, task)
        return await self._complete(candidates, upstream_req, task)

    async def _build_messages(self) -> tuple[list[dict], dict, str | None]:
        body, tr = self.body, self.trace
        messages = [{"role": m.role, "content": m.content} for m in body.messages]
        defaults: dict = {}
        hint: str | None = None
        ref = body.gatekeeper.prompt if body.gatekeeper else None
        if ref is not None:
            with tr.span("prompt.render", **{"gatekeeper.prompt": ref.name}) as sp:
                rendered = await self.ctx.prompts.resolve(self.tenant.id, ref.name, ref.version, ref.variables)
                sp.set(**{"gatekeeper.prompt_version": rendered.version})
            messages = rendered.messages + messages
            defaults, hint = rendered.params, rendered.model_hint
            self.rec["prompt_name"], self.rec["prompt_version"] = rendered.name, rendered.version
        if not messages:
            raise GatewayError(400, "empty_messages", "messages must not be empty (or provide gatekeeper.prompt)")
        return messages, defaults, hint

    # ------------------------------------------------------------------ non-streaming

    async def _complete(self, candidates: list[Candidate], req: UpstreamRequest, task: TaskProfile):
        ctx, tr = self.ctx, self.trace
        try:
            out = await complete_with_failover(
                ctx.router, ctx.providers, candidates, req, tr, ctx.settings.max_attempts, ctx.settings.request_deadline_s
            )
        except GatewayError as exc:
            self.rec["attempts"] = exc.attempts
            raise
        res, spec = out.result, out.spec
        prompt_tokens = res.prompt_tokens or task.est_prompt_tokens
        completion_tokens = res.completion_tokens or max(1, len(res.content) // 4)
        cost = spec.cost(prompt_tokens, completion_tokens)
        self._settle(spec, res.content, res.finish_reason, prompt_tokens, completion_tokens, cost, cacheable=True)

        overhead = max(0.0, tr.now_ms() - out.upstream_ms)
        self.log(
            status="ok", http_status=200, model_used=spec.id, provider=spec.provider, prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens, cost_usd=cost, upstream_ms=round(out.upstream_ms, 2),
            gateway_overhead_ms=round(overhead, 2), fallback_from=out.fallback_from,
            attempts=[a.as_dict() for a in out.attempts],
        )
        body = self._completion_body(spec.id, res.content, res.finish_reason, prompt_tokens, completion_tokens, cost)
        return JSONResponse(body, headers=self._headers(spec.id, spec.provider, overhead, cost, out.fallback_from))

    # ------------------------------------------------------------------ streaming

    async def _stream(self, candidates: list[Candidate], req: UpstreamRequest, task: TaskProfile):
        ctx, tr = self.ctx, self.trace
        try:
            opened = await open_stream_with_failover(
                ctx.router, ctx.providers, candidates, req, tr, ctx.settings.max_attempts,
                ctx.settings.request_deadline_s, ctx.settings.first_token_timeout_s,
            )
        except GatewayError as exc:
            self.rec["attempts"] = exc.attempts
            raise
        headers = self._headers(opened.spec.id, opened.spec.provider, self.pre_upstream_ms, None, opened.fallback_from)
        headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        return StreamingResponse(self._stream_body(opened, task), media_type="text/event-stream", headers=headers)

    async def _stream_body(self, opened: OpenedStream, task: TaskProfile) -> AsyncIterator[str]:
        ctx, tr, spec = self.ctx, self.trace, opened.spec
        cid, created = f"chatcmpl-{tr.request_id}", int(time.time())
        parts: list[str] = []
        finish: str | None = None
        usage: tuple[int, int] | None = None
        error: str | None = None
        completed = False

        def chunk(delta: dict, finish_reason: str | None = None) -> str:
            return sse({"id": cid, "object": "chat.completion.chunk", "created": created, "model": spec.id,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]})

        try:
            yield chunk({"role": "assistant", "content": ""})
            with tr.span("upstream.stream", **{"gen_ai.request.model": spec.id}) as sp:
                async for c in _chain(opened.first, opened.rest):
                    if c.usage:
                        usage = c.usage
                    if c.finish_reason:
                        finish = c.finish_reason
                    if c.delta:
                        parts.append(c.delta)
                        yield chunk({"content": c.delta})
                sp.set(**{"gatekeeper.chunks": len(parts)})
            completed = True
            yield chunk({}, finish or "stop")
            content = "".join(parts)
            pt, ct = self._usage_or_estimate(usage, task, content)
            if self.body.include_usage():
                yield sse({"id": cid, "object": "chat.completion.chunk", "created": created, "model": spec.id, "choices": [],
                           "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
                           "gatekeeper": {"cost_usd": spec.cost(pt, ct), "cache": self.cache_state}})
            yield "data: [DONE]\n\n"
        except ProviderError as exc:
            error = f"stream_interrupted: {exc}"
            ctx.router.record_failure(spec.id, str(exc))
            yield sse({"error": {"message": f"upstream failed mid-stream: {exc}", "type": "upstream_error", "code": "stream_interrupted"}})
            yield "data: [DONE]\n\n"
        finally:
            content = "".join(parts)
            pt, ct = self._usage_or_estimate(usage, task, content)
            cost = spec.cost(pt, ct)
            self._settle(spec, content, finish or "stop", pt, ct, cost, cacheable=completed and (finish or "stop") == "stop")
            upstream_ms = max(0.0, tr.now_ms() - self.pre_upstream_ms)
            self.log(
                status="error" if error else "ok", http_status=200, error=error or (None if completed else "client_disconnected"),
                model_used=spec.id, provider=spec.provider, prompt_tokens=pt, completion_tokens=ct, cost_usd=cost,
                upstream_ms=round(upstream_ms, 2), gateway_overhead_ms=round(self.pre_upstream_ms, 2),
                fallback_from=opened.fallback_from, attempts=[a.as_dict() for a in opened.attempts],
            )

    @staticmethod
    def _usage_or_estimate(usage: tuple[int, int] | None, task: TaskProfile, content: str) -> tuple[int, int]:
        pt = usage[0] if usage and usage[0] else task.est_prompt_tokens
        ct = usage[1] if usage and usage[1] else max(1, len(content) // 4)
        return pt, ct

    # ------------------------------------------------------------------ cache hit

    def _serve_cache_hit(self, hit: CacheHit):
        ctx, tr = self.ctx, self.trace
        self.cache_state = "hit"
        ctx.spawn(ctx.cache.touch(self.tenant.id, hit.id), "cache.touch")
        overhead = tr.now_ms()
        self.log(
            status="ok", http_status=200, cache_hit=True, cache_similarity=round(hit.similarity, 4),
            model_used=hit.model_used, provider="cache", prompt_tokens=hit.prompt_tokens,
            completion_tokens=hit.completion_tokens, cost_usd=0.0, cost_saved_usd=hit.cost_usd,
            upstream_ms=0.0, gateway_overhead_ms=round(overhead, 2),
        )
        headers = self._headers(hit.model_used, "cache", overhead, 0.0, None)
        headers["x-gatekeeper-saved-usd"] = f"{hit.cost_usd:.8f}"
        if self.body.stream:
            headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
            return StreamingResponse(self._replay(hit), media_type="text/event-stream", headers=headers)
        body = self._completion_body(hit.model_used, hit.content, hit.finish_reason, hit.prompt_tokens, hit.completion_tokens, 0.0)
        body["gatekeeper"]["saved_usd"] = hit.cost_usd
        body["gatekeeper"]["cache_similarity"] = round(hit.similarity, 4)
        return JSONResponse(body, headers=headers)

    async def _replay(self, hit: CacheHit) -> AsyncIterator[str]:
        cid, created, model = f"chatcmpl-{self.trace.request_id}", int(time.time()), hit.model_used

        def chunk(delta: dict, finish: str | None = None) -> str:
            return sse({"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

        yield chunk({"role": "assistant", "content": ""})
        words = re.findall(r"\S+\s*", hit.content)
        for i in range(0, len(words), 4):
            yield chunk({"content": "".join(words[i:i + 4])})
        yield chunk({}, hit.finish_reason)
        if self.body.include_usage():
            yield sse({"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [],
                       "usage": {"prompt_tokens": hit.prompt_tokens, "completion_tokens": hit.completion_tokens,
                                 "total_tokens": hit.prompt_tokens + hit.completion_tokens},
                       "gatekeeper": {"cost_usd": 0.0, "saved_usd": hit.cost_usd, "cache": "hit"}})
        yield "data: [DONE]\n\n"

    # ------------------------------------------------------------------ helpers

    def _settle(self, spec: ModelSpec, content: str, finish: str, pt: int, ct: int, cost: float, cacheable: bool) -> None:
        """Meter spend and store in the cache without delaying the response."""
        ctx = self.ctx
        ctx.spawn(ctx.budget.add(self.tenant.id, cost), "budget.add")
        if cacheable and self.cache_key is not None and finish == "stop" and content.strip():
            ctx.spawn(ctx.cache.store(self.tenant.id, self.cache_key, content, finish, pt, ct, cost, spec.id), "cache.store")

    def _completion_body(self, model: str, content: str, finish: str, pt: int, ct: int, cost: float) -> dict:
        return {
            "id": f"chatcmpl-{self.trace.request_id}", "object": "chat.completion", "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
            "gatekeeper": {"request_id": self.trace.request_id, "trace_id": self.trace.trace_id,
                           "cache": self.cache_state, "cost_usd": cost},
        }

    def _headers(self, model: str, provider: str, overhead: float | None, cost: float | None, fallback_from: str | None) -> dict[str, str]:
        h = {
            "x-gatekeeper-request-id": self.trace.request_id, "x-gatekeeper-trace-id": self.trace.trace_id,
            "x-gatekeeper-model": model, "x-gatekeeper-provider": provider, "x-gatekeeper-cache": self.cache_state,
        }
        if self.rl is not None:
            h["x-ratelimit-limit-requests"] = str(self.rl.limit)
            h["x-ratelimit-remaining-requests"] = str(self.rl.remaining)
        if overhead is not None:
            h["x-gatekeeper-overhead-ms"] = f"{overhead:.2f}"
            h["Server-Timing"] = f"gateway;dur={overhead:.1f}"
        if cost is not None:
            h["x-gatekeeper-cost-usd"] = f"{cost:.8f}"
        if fallback_from:
            h["x-gatekeeper-fallback-from"] = fallback_from
        return h


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatRequest, request: Request, tenant: Tenant = Depends(authenticate), ctx: AppContext = Depends(get_ctx),
):
    return await ChatRun(ctx, tenant, body, request, request.state.trace).execute()


@router.get("/v1/models")
async def list_models(tenant: Tenant = Depends(authenticate), ctx: AppContext = Depends(get_ctx)):
    ids = ["auto"] + [m for m in ctx.catalog if tenant.allowed_models is None or m in tenant.allowed_models]
    return {"object": "list", "data": [{"id": i, "object": "model", "owned_by": "gatekeeper"} for i in ids]}


@router.get("/v1/usage")
async def tenant_usage(
    days: int = Query(7, ge=1, le=90), tenant: Tenant = Depends(authenticate), ctx: AppContext = Depends(get_ctx),
):
    """The calling tenant's own usage (RLS guarantees nobody else's rows can appear here)."""
    async with ctx.db.tenant(tenant.id) as conn:
        totals = await conn.fetchrow(
            """
            SELECT count(*) AS requests, count(*) FILTER (WHERE cache_hit) AS cache_hits,
                   coalesce(sum(prompt_tokens), 0) AS prompt_tokens, coalesce(sum(completion_tokens), 0) AS completion_tokens,
                   coalesce(sum(cost_usd), 0) AS cost_usd, coalesce(sum(cost_saved_usd), 0) AS saved_usd
            FROM request_logs
            WHERE tenant_id = $1 AND status = 'ok' AND created_at >= now() - make_interval(days => $2)
            """,
            tenant.id, days,
        )
        by_day = await conn.fetch(
            """
            SELECT date_trunc('day', created_at) AS day, count(*) AS requests,
                   coalesce(sum(prompt_tokens + completion_tokens), 0) AS tokens, coalesce(sum(cost_usd), 0) AS cost_usd
            FROM request_logs
            WHERE tenant_id = $1 AND status = 'ok' AND created_at >= now() - make_interval(days => $2)
            GROUP BY 1 ORDER BY 1
            """,
            tenant.id, days,
        )
    spent = await ctx.budget.spent(tenant.id)
    return {
        "tenant": tenant.slug, "days": days, "totals": dict(totals),
        "by_day": [{**dict(r), "day": r["day"].isoformat()} for r in by_day],
        "budget": {"monthly_budget_usd": tenant.monthly_budget_usd, "spent_this_month_usd": spent},
        "rate_limit_rpm": tenant.rpm_limit,
    }

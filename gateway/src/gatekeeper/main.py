from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import __version__, admin, chat
from .auth import AuthService
from .budget import BudgetTracker
from .cache import SemanticCache, build_embedder
from .config import get_settings
from .context import AppContext
from .db import Database
from .errors import GatewayError
from .logwriter import LogWriter
from .models_catalog import load_catalog
from .prompts import PromptService
from .providers import build_registry
from .ratelimit import RateLimiter
from .router import Router
from .tracing import setup_otel

log = logging.getLogger("gatekeeper")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def _janitor(ctx: AppContext) -> None:
    """Hourly housekeeping: drop expired cache entries and request logs past retention."""
    while True:
        await asyncio.sleep(3600)
        try:
            async with ctx.db.admin() as conn:
                expired = await conn.execute("DELETE FROM semantic_cache WHERE expires_at < now()")
                old = await conn.execute(
                    "DELETE FROM request_logs WHERE created_at < now() - make_interval(days => $1)",
                    ctx.settings.log_retention_days,
                )
            log.info("janitor: %s, %s", expired, old)
        except Exception:
            log.exception("janitor failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.admin_token in ("", "change-me"):
        raise RuntimeError("Set GK_ADMIN_TOKEN to a long random value (it must not be empty or 'change-me').")

    db = Database(settings.database_url, settings.db_pool_min, settings.db_pool_max)
    await db.start()
    redis = aioredis.from_url(settings.redis_url, decode_responses=True, socket_timeout=0.5, socket_connect_timeout=0.5)
    catalog = load_catalog(settings.models_config)
    embedder = build_embedder(settings)
    logwriter = LogWriter(db, settings.log_queue_size)

    ctx = AppContext(
        settings=settings, db=db, redis=redis, catalog=catalog,
        router=Router(catalog, settings.breaker_failure_threshold, settings.breaker_cooldown_s, settings.prior_latency_ms),
        providers=build_registry(settings.aws_region),
        auth=AuthService(db, settings.api_key_cache_ttl_s),
        limiter=RateLimiter(redis, settings.fail_open_on_redis_error),
        budget=BudgetTracker(redis, db, settings.fail_open_on_redis_error),
        cache=SemanticCache(db, embedder, settings.cache_similarity_threshold, settings.cache_ttl_s),
        embedder=embedder, prompts=PromptService(db), logwriter=logwriter,
    )
    app.state.ctx = ctx
    logwriter.start()
    janitor = asyncio.create_task(_janitor(ctx), name="janitor")
    log.info("gatekeeper %s up: %d models (%s), embedder=%s", __version__, len(catalog), ", ".join(catalog), settings.embedder)

    yield

    janitor.cancel()
    await ctx.drain()
    await logwriter.stop()
    await ctx.providers.aclose()
    await embedder.aclose()
    await redis.aclose()
    await db.close()


def create_app() -> FastAPI:
    app = FastAPI(title="Gatekeeper", version=__version__, lifespan=lifespan)

    @app.exception_handler(GatewayError)
    async def gateway_error_handler(request: Request, exc: GatewayError):
        headers = dict(exc.headers)
        trace = getattr(request.state, "trace", None)
        if trace is not None:
            headers["x-gatekeeper-request-id"] = trace.request_id
        return JSONResponse(exc.body(), status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        message = f"{where}: {first.get('msg', 'invalid request')}" if where else first.get("msg", "invalid request")
        return JSONResponse(
            {"error": {"message": message, "type": "invalid_request_error", "code": "invalid_request"}}, status_code=400
        )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "version": __version__}

    @app.get("/readyz")
    async def readyz(request: Request):
        ctx: AppContext = request.app.state.ctx
        checks = {"postgres": False, "redis": False}
        try:
            checks["postgres"] = await ctx.db.ping()
            checks["redis"] = bool(await ctx.redis.ping())
        except Exception as exc:
            log.warning("readiness check failed: %r", exc)
        # Postgres is required. Redis is required only when fail-open is off: with fail-open (the default) a Redis outage
        # degrades rate limiting/budgets but must not make Kubernetes pull every gateway pod out of the Service.
        ready = checks["postgres"] and (checks["redis"] or ctx.settings.fail_open_on_redis_error)
        status = 200 if ready else 503
        state = "ready" if all(checks.values()) else ("degraded" if ready else "not_ready")
        return JSONResponse({"status": state, **checks, "log_queue": ctx.logwriter.queue.qsize(),
                             "log_dropped": ctx.logwriter.dropped}, status_code=status)

    app.include_router(chat.router)
    app.include_router(admin.router)
    setup_otel(get_settings(), app)
    return app

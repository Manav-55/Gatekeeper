import asyncio

import pytest

from gatekeeper.errors import GatewayError
from gatekeeper.failover import complete_with_failover, open_stream_with_failover
from gatekeeper.providers import ProviderError, ProviderRegistry, StreamChunk, UpstreamRequest, UpstreamResult
from gatekeeper.router import Router, classify_task
from gatekeeper.tracing import RequestTrace

from .conftest import spec


class FakeProvider:
    """behaviours: model id -> 'ok' | 'hang' | an Exception to raise."""

    def __init__(self, behaviours):
        self.behaviours = behaviours
        self.calls: list[str] = []

    async def complete(self, model_spec, req):
        self.calls.append(model_spec.id)
        behaviour = self.behaviours[model_spec.id]
        if isinstance(behaviour, Exception):
            raise behaviour
        if behaviour == "hang":
            await asyncio.sleep(10)
        return UpstreamResult(content=f"from {model_spec.id}", prompt_tokens=3, completion_tokens=2)

    async def stream(self, model_spec, req):
        self.calls.append(model_spec.id)
        behaviour = self.behaviours[model_spec.id]
        if isinstance(behaviour, Exception):
            raise behaviour
        yield StreamChunk(delta="hi ")
        yield StreamChunk(delta="there")
        yield StreamChunk(finish_reason="stop", usage=(3, 2))

    async def aclose(self):
        return None


def setup(behaviours, timeout_s=5.0):
    catalog = {
        "cheap": spec("cheap", 2, 32_000, 0.05, 0.10, timeout_s),
        "mid": spec("mid", 3, 128_000, 0.06, 0.24, timeout_s),
        "pro": spec("pro", 5, 300_000, 0.80, 3.20, timeout_s),
    }
    router = Router(catalog, breaker_threshold=3, breaker_cooldown_s=15.0)
    fake = FakeProvider(behaviours)
    registry = ProviderRegistry(providers={"openai_compat": fake})
    task = classify_task([{"role": "user", "content": "hello"}], None)
    req = UpstreamRequest(messages=[{"role": "user", "content": "hello"}])
    return router, registry, fake, task, req


def plan(router, task, requested="cheap"):
    return router.plan(requested, "balanced", task)


async def test_primary_ok_no_fallback():
    router, registry, fake, task, req = setup({"cheap": "ok", "mid": "ok", "pro": "ok"})
    out = await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert out.spec.id == "cheap" and out.fallback_from is None
    assert fake.calls == ["cheap"]


async def test_failover_on_upstream_error():
    err = ProviderError("upstream returned 503", retryable=True, status=503)
    router, registry, fake, task, req = setup({"cheap": err, "mid": "ok", "pro": "ok"})
    out = await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert out.spec.id == "mid"
    assert out.fallback_from == "cheap"
    assert [a.outcome for a in out.attempts] == ["error", "ok"]
    assert router.stats["cheap"].errors == 1


async def test_failover_on_timeout():
    router, registry, fake, task, req = setup({"cheap": "hang", "mid": "ok", "pro": "ok"}, timeout_s=0.05)
    out = await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert out.spec.id == "mid"
    assert out.attempts[0].outcome == "timeout"


async def test_client_error_is_not_retried_and_does_not_trip_breaker():
    bad = ProviderError("upstream returned 400", retryable=False, status=400)
    router, registry, fake, task, req = setup({"cheap": bad, "mid": "ok", "pro": "ok"})
    with pytest.raises(GatewayError) as exc:
        await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert exc.value.status == 400 and exc.value.code == "upstream_rejected"
    assert fake.calls == ["cheap"]
    assert router.breakers["cheap"].failures == 0


async def test_all_models_fail():
    err = ProviderError("down", retryable=True, status=503)
    router, registry, fake, task, req = setup({"cheap": err, "mid": err, "pro": err})
    with pytest.raises(GatewayError) as exc:
        await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert exc.value.status == 502 and exc.value.code == "all_upstreams_failed"
    assert [a["outcome"] for a in exc.value.attempts] == ["error", "error", "error"]


async def test_max_attempts_limits_tries():
    err = ProviderError("down", retryable=True, status=503)
    router, registry, fake, task, req = setup({"cheap": err, "mid": err, "pro": "ok"})
    with pytest.raises(GatewayError):
        await complete_with_failover(router, registry, plan(router, task), req, RequestTrace(), max_attempts=2)
    assert len(fake.calls) == 2


async def test_breaker_opens_and_later_requests_skip_dead_primary():
    err = ProviderError("down", retryable=True, status=503)
    router, registry, fake, task, req = setup({"cheap": err, "mid": "ok", "pro": "ok"})
    for _ in range(3):
        await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert router.breakers["cheap"].state == "open"
    fake.calls.clear()
    out = await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert fake.calls == ["mid"]                       # dead primary was not even attempted
    assert out.fallback_from == "cheap"


async def test_forced_probe_when_every_breaker_is_open():
    ok_after = {"cheap": "ok", "mid": "ok", "pro": "ok"}
    router, registry, fake, task, req = setup(ok_after)
    for model_id in ("cheap", "mid", "pro"):
        for _ in range(3):
            router.record_failure(model_id, "x")
    out = await complete_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert out.result.content.startswith("from ")      # tried anyway instead of failing without an attempt


async def test_stream_fails_over_before_first_chunk():
    err = ProviderError("down", retryable=True, status=503)
    router, registry, fake, task, req = setup({"cheap": err, "mid": "ok", "pro": "ok"})
    opened = await open_stream_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert opened.spec.id == "mid" and opened.fallback_from == "cheap"
    assert opened.first.delta == "hi "
    rest = [c async for c in opened.rest]
    assert "".join(c.delta or "" for c in rest) == "there"
    assert rest[-1].usage == (3, 2)


async def test_stream_all_fail():
    err = ProviderError("down", retryable=True, status=503)
    router, registry, fake, task, req = setup({"cheap": err, "mid": err, "pro": err})
    with pytest.raises(GatewayError) as exc:
        await open_stream_with_failover(router, registry, plan(router, task), req, RequestTrace())
    assert exc.value.code == "all_upstreams_failed"

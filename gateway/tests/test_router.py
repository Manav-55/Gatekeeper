import pytest

from gatekeeper.errors import GatewayError
from gatekeeper.router import CircuitBreaker, classify_task


def ids(cands):
    return [c.spec.id for c in cands]


def simple_task(max_tokens=None):
    return classify_task([{"role": "user", "content": "What is the capital of France?"}], max_tokens)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


# ----------------------------------------------------------------------------- task classification

def test_classify_kinds():
    assert classify_task([{"role": "user", "content": "def foo(x): return x"}], None).kind == "code"
    assert classify_task([{"role": "user", "content": "Explain step by step why the sky is blue"}], None).kind == "reasoning"
    assert simple_task().kind == "simple"
    assert classify_task([{"role": "user", "content": "a" * 100_000}], None).kind == "long_context"


def test_hint_overrides_heuristic():
    assert classify_task([{"role": "user", "content": "hi"}], None, hint="reasoning").kind == "reasoning"
    assert classify_task([{"role": "user", "content": "hi"}], None, hint="nonsense").kind == "simple"


# ----------------------------------------------------------------------------- ranking

def test_simple_balanced_prefers_cheapest(router):
    assert ids(router.plan("auto", "balanced", simple_task()))[0] == "cheap"


def test_reasoning_needs_a_strong_model(router):
    task = classify_task([{"role": "user", "content": "Analyze the trade-offs of these two designs"}], None)
    assert task.kind == "reasoning"
    assert ids(router.plan("auto", "balanced", task)) == ["pro", "mid", "cheap"]


def test_quality_policy_prefers_best(router):
    assert ids(router.plan("auto", "quality", simple_task()))[0] == "pro"


def test_latency_policy_uses_measured_latency(router):
    router.record_success("cheap", 900.0)
    router.record_success("mid", 50.0)
    assert ids(router.plan("auto", "latency", simple_task()))[0] == "mid"


def test_explicit_model_goes_first_with_fallbacks(router):
    cands = router.plan("pro", "balanced", simple_task())
    assert ids(cands) == ["pro", "cheap", "mid"]
    assert [c.reason for c in cands][:2] == ["explicit", "fallback"]


def test_no_fallback_returns_single_candidate(router):
    assert ids(router.plan("mid", "balanced", simple_task(), allow_fallback=False)) == ["mid"]


def test_open_breaker_moves_model_last(router):
    for _ in range(3):
        router.record_failure("cheap", "boom")
    assert router.breakers["cheap"].state == "open"
    assert ids(router.plan("auto", "balanced", simple_task()))[-1] == "cheap"


def test_context_window_filters_models(router):
    task = classify_task([{"role": "user", "content": "a" * 200_000}], None)   # ~50k tokens
    assert "cheap" not in ids(router.plan("auto", "balanced", task))


def test_explicit_model_too_small_is_rejected(router):
    task = classify_task([{"role": "user", "content": "a" * 200_000}], None)
    with pytest.raises(GatewayError) as exc:
        router.plan("cheap", "balanced", task)
    assert exc.value.code == "context_length_exceeded"


def test_unknown_and_disallowed_models(router):
    with pytest.raises(GatewayError) as exc:
        router.plan("nope", "balanced", simple_task())
    assert exc.value.status == 404
    with pytest.raises(GatewayError) as exc:
        router.plan("pro", "balanced", simple_task(), allowed=("cheap", "mid"))
    assert exc.value.status == 403


def test_allowed_models_restrict_auto_routing(router):
    assert set(ids(router.plan("auto", "balanced", simple_task(), allowed=("mid", "pro")))) == {"mid", "pro"}


# ----------------------------------------------------------------------------- circuit breaker

def test_breaker_lifecycle():
    clock = Clock()
    b = CircuitBreaker(threshold=2, cooldown_s=10, clock=clock)
    b.failure()
    assert b.allow() and b.state == "closed"
    b.failure()
    assert b.state == "open" and not b.allow()

    clock.t = 11
    assert b.is_available()
    assert b.allow() and b.state == "half_open"
    assert not b.allow()                      # only one probe at a time

    b.failure()                               # probe failed -> open again
    assert b.state == "open"
    clock.t = 22
    assert b.allow()
    b.success()
    assert b.state == "closed" and b.failures == 0


def test_breaker_success_resets_failure_count():
    b = CircuitBreaker(threshold=3, cooldown_s=10)
    b.failure()
    b.failure()
    b.success()
    b.failure()
    assert b.state == "closed"

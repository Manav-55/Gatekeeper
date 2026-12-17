"""Call the ranked candidates in order until one answers.

Failure handling:
  * timeouts, connection errors, 5xx, 429 and malformed replies count against the model's
    circuit breaker and move on to the next candidate;
  * a 4xx the caller caused (bad request) is returned to the client and does NOT trip the breaker;
  * streaming can only fail over *before* the first chunk is delivered - after that the
    error is surfaced in the stream.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from .errors import GatewayError
from .models_catalog import ModelSpec
from .providers import ProviderError, ProviderRegistry, StreamChunk, UpstreamRequest, UpstreamResult
from .router import Candidate, Router, intended_primary
from .tracing import RequestTrace


@dataclass
class Attempt:
    model: str
    outcome: str            # ok | timeout | error | rejected | skipped_breaker
    ms: float = 0.0
    error: str | None = None

    def as_dict(self) -> dict:
        return {"model": self.model, "outcome": self.outcome, "ms": round(self.ms, 1), "error": self.error}


@dataclass
class CompleteOutcome:
    result: UpstreamResult
    spec: ModelSpec
    attempts: list[Attempt]
    upstream_ms: float
    fallback_from: str | None


@dataclass
class OpenedStream:
    spec: ModelSpec
    first: StreamChunk
    rest: AsyncIterator[StreamChunk]
    attempts: list[Attempt]
    fallback_from: str | None
    started_at: float = field(default_factory=time.perf_counter)


def _all_failed(attempts: list[Attempt], candidates: list[Candidate]) -> GatewayError:
    summary = "; ".join(f"{a.model}={a.outcome}" for a in attempts) or "no model could be tried"
    err = GatewayError(502, "all_upstreams_failed", f"All upstream models failed ({summary})", "upstream_error")
    err.attempts = [a.as_dict() for a in attempts]
    return err


def _rejected(exc: ProviderError, attempts: list[Attempt]) -> GatewayError:
    status = exc.status if exc.status and 400 <= exc.status < 500 else 400
    err = GatewayError(status, "upstream_rejected", str(exc), "invalid_request_error")
    err.attempts = [a.as_dict() for a in attempts]
    return err


async def complete_with_failover(
    router: Router,
    providers: ProviderRegistry,
    candidates: list[Candidate],
    req: UpstreamRequest,
    trace: RequestTrace,
    max_attempts: int = 3,
    deadline_s: float = 60.0,
) -> CompleteOutcome:
    attempts: list[Attempt] = []
    started = time.monotonic()
    upstream_ms = 0.0

    async def run(force: bool) -> CompleteOutcome | None:
        nonlocal upstream_ms
        tried = 0
        for cand in candidates:
            spec = cand.spec
            if tried >= max_attempts or time.monotonic() - started >= deadline_s:
                break
            if not force and not router.breakers[spec.id].allow():
                attempts.append(Attempt(spec.id, "skipped_breaker"))
                continue
            tried += 1
            budget = min(spec.timeout_s, max(0.1, deadline_s - (time.monotonic() - started)))
            t = time.perf_counter()
            try:
                with trace.span(
                    "upstream.call", **{"gen_ai.system": spec.provider, "gen_ai.request.model": spec.id,
                                        "gatekeeper.route_reason": cand.reason}
                ) as sp:
                    result = await asyncio.wait_for(providers.get(spec.provider).complete(spec, req), budget)
                    sp.set(**{"gen_ai.usage.input_tokens": result.prompt_tokens,
                              "gen_ai.usage.output_tokens": result.completion_tokens})
            except TimeoutError:
                ms = (time.perf_counter() - t) * 1000
                upstream_ms += ms
                router.record_failure(spec.id, "timeout")
                attempts.append(Attempt(spec.id, "timeout", ms, f"no answer within {budget:.1f}s"))
                continue
            except ProviderError as exc:
                ms = (time.perf_counter() - t) * 1000
                upstream_ms += ms
                if not exc.retryable:
                    attempts.append(Attempt(spec.id, "rejected", ms, str(exc)))
                    raise _rejected(exc, attempts) from exc
                router.record_failure(spec.id, str(exc))
                attempts.append(Attempt(spec.id, "error", ms, str(exc)[:200]))
                continue
            ms = (time.perf_counter() - t) * 1000
            upstream_ms += ms
            router.record_success(spec.id, ms)
            attempts.append(Attempt(spec.id, "ok", ms))
            primary = intended_primary(candidates)
            return CompleteOutcome(result, spec, attempts, upstream_ms, primary if spec.id != primary else None)
        return None

    outcome = await run(force=False)
    # Every breaker was open: better to probe the best candidate than to fail without trying.
    if outcome is None and not any(a.outcome != "skipped_breaker" for a in attempts) and candidates:
        outcome = await run(force=True)
    if outcome is None:
        raise _all_failed(attempts, candidates)
    return outcome


async def open_stream_with_failover(
    router: Router,
    providers: ProviderRegistry,
    candidates: list[Candidate],
    req: UpstreamRequest,
    trace: RequestTrace,
    max_attempts: int = 3,
    deadline_s: float = 60.0,
    first_token_timeout_s: float = 15.0,
) -> OpenedStream:
    """Connect and wait for the first chunk, failing over until one candidate delivers it."""
    attempts: list[Attempt] = []
    started = time.monotonic()

    async def run(force: bool) -> OpenedStream | None:
        tried = 0
        for cand in candidates:
            spec = cand.spec
            if tried >= max_attempts or time.monotonic() - started >= deadline_s:
                break
            if not force and not router.breakers[spec.id].allow():
                attempts.append(Attempt(spec.id, "skipped_breaker"))
                continue
            tried += 1
            budget = min(spec.timeout_s, first_token_timeout_s, max(0.1, deadline_s - (time.monotonic() - started)))
            t = time.perf_counter()
            agen = providers.get(spec.provider).stream(spec, req)
            try:
                with trace.span(
                    "upstream.connect", **{"gen_ai.system": spec.provider, "gen_ai.request.model": spec.id,
                                           "gatekeeper.route_reason": cand.reason}
                ):
                    try:
                        first = await asyncio.wait_for(agen.__anext__(), budget)
                    except StopAsyncIteration:
                        first = StreamChunk(finish_reason="stop")
            except TimeoutError:
                await _close(agen)
                ms = (time.perf_counter() - t) * 1000
                router.record_failure(spec.id, "timeout waiting for first token")
                attempts.append(Attempt(spec.id, "timeout", ms, f"no first token within {budget:.1f}s"))
                continue
            except ProviderError as exc:
                await _close(agen)
                ms = (time.perf_counter() - t) * 1000
                if not exc.retryable:
                    attempts.append(Attempt(spec.id, "rejected", ms, str(exc)))
                    raise _rejected(exc, attempts) from exc
                router.record_failure(spec.id, str(exc))
                attempts.append(Attempt(spec.id, "error", ms, str(exc)[:200]))
                continue
            ms = (time.perf_counter() - t) * 1000
            router.record_success(spec.id, ms)       # first-token latency feeds the EWMA
            attempts.append(Attempt(spec.id, "ok", ms))
            primary = intended_primary(candidates)
            return OpenedStream(spec, first, agen, attempts, primary if spec.id != primary else None)
        return None

    opened = await run(force=False)
    if opened is None and not any(a.outcome != "skipped_breaker" for a in attempts) and candidates:
        opened = await run(force=True)
    if opened is None:
        raise _all_failed(attempts, candidates)
    return opened


async def _close(agen: AsyncIterator[StreamChunk]) -> None:
    aclose = getattr(agen, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:  # best-effort cleanup of a failed stream
            pass

"""Per-request tracing.

Every request records a lightweight timeline of named spans (stored in request_logs.timeline,
rendered as a waterfall by the dashboard) AND emits the same spans to OpenTelemetry (Jaeger).
Spans are deliberately flat children of the HTTP server span and are not made "current":
that keeps them safe to open and close inside async generators (streaming responses).
"""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

tracer = trace.get_tracer("gatekeeper")


def _otel_value(v: Any):
    return v if isinstance(v, str | bool | int | float) else str(v)


class SpanHandle:
    def __init__(self, entry: dict, otel_span: trace.Span):
        self._entry = entry
        self._otel = otel_span

    def set(self, **attrs: Any) -> None:
        for k, v in attrs.items():
            if v is None:
                continue
            self._entry["attrs"][k] = v
            self._otel.set_attribute(k, _otel_value(v))

    def error(self, message: str) -> None:
        self._entry["attrs"]["error"] = message[:300]
        self._otel.set_status(Status(StatusCode.ERROR, message[:300]))


class RequestTrace:
    def __init__(self) -> None:
        self.request_id = str(uuid.uuid4())
        self.t0 = time.perf_counter()
        self.spans: list[dict] = []
        ctx = trace.get_current_span().get_span_context()
        self.trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else uuid.uuid4().hex

    def now_ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    @contextmanager
    def span(self, name: str, **attrs: Any):
        start = self.now_ms()
        entry: dict = {"name": name, "start_ms": round(start, 2), "dur_ms": None, "attrs": {}}
        self.spans.append(entry)
        otel_span = tracer.start_span(name)
        handle = SpanHandle(entry, otel_span)
        handle.set(**attrs)
        try:
            yield handle
        except Exception as exc:
            handle.error(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            entry["dur_ms"] = round(self.now_ms() - start, 2)
            otel_span.end()


def setup_otel(settings, app) -> None:
    """Configure the OTLP exporter and auto-instrument FastAPI. No-op when disabled."""
    if not settings.otel_enabled:
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": "gatekeeper-gateway"}))
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{settings.otlp_endpoint.rstrip('/')}/v1/traces"))
    )
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz")

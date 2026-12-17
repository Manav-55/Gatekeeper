"""Failover drill: kill the primary model under load and measure what clients experience.

    python scripts/failover_drill.py                       # backend answers 503 (fast failure)
    python scripts/failover_drill.py --mode hang           # backend accepts but never answers (timeouts)

Timeline: steady load -> primary goes bad at --kill-at -> primary restored at --restore-at.
The mock backend (mock-llm-a, port 9001) plays the primary; requests name `qwen-local` explicitly, so
every request wants the primary and has to fail over to the next-best model when it is down.

Reported numbers:
  * client-visible errors            requests that did not end in HTTP 200
  * requests that needed failover    answered by a fallback model
  * latency penalty                  p50/p95/max latency of failover requests vs normal requests
  * breaker open after               seconds from kill until the circuit breaker stopped sending traffic to the primary
  * back on primary after            seconds from restore until a request was served by the primary again
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from dataclasses import dataclass

import httpx
from _common import (
    GATEWAY,
    MOCK_A,
    OUT_DIR,
    admin_headers,
    bearer,
    load_keys,
    percentile,
)


@dataclass
class Sample:
    sent_at: float          # seconds since test start
    latency_ms: float
    status: int
    model: str
    fallback_from: str


async def one_request(http: httpx.AsyncClient, key: str, model: str, t0: float, samples: list[Sample]) -> None:
    body = {"model": model, "temperature": 1.0, "messages": [{"role": "user", "content": f"drill {uuid.uuid4().hex}"}]}
    sent = time.perf_counter()
    try:
        r = await http.post("/v1/chat/completions", json=body, headers=bearer(key))
        samples.append(Sample(sent - t0, (time.perf_counter() - sent) * 1000, r.status_code,
                              r.headers.get("x-gatekeeper-model", ""), r.headers.get("x-gatekeeper-fallback-from", "")))
    except httpx.HTTPError:
        samples.append(Sample(sent - t0, (time.perf_counter() - sent) * 1000, 0, "", ""))


async def poll_breaker(http: httpx.AsyncClient, model: str, t0: float, timeline: list[tuple[float, str]], stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            r = await http.get("/admin/models", headers=admin_headers())
            state = next(m["breaker"] for m in r.json() if m["id"] == model)
            timeline.append((time.perf_counter() - t0, state))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, StopIteration):
            timeline.append((time.perf_counter() - t0, "unavailable"))
        await asyncio.sleep(0.25)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rps", type=float, default=10)
    ap.add_argument("--duration", type=float, default=45)
    ap.add_argument("--kill-at", type=float, default=10)
    ap.add_argument("--restore-at", type=float, default=30)
    ap.add_argument("--model", default="qwen-local")
    ap.add_argument("--mode", choices=["down", "error", "hang"], default="down")
    ap.add_argument("--tenant", default="bench")
    ap.add_argument("--manual", action="store_true",
                    help="real backends: don't toggle the mock, just print when YOU should stop/start the primary")
    args = ap.parse_args()

    key = load_keys()[args.tenant]
    samples: list[Sample] = []
    timeline: list[tuple[float, str]] = []
    stop = asyncio.Event()
    tasks: list[asyncio.Task] = []

    async def set_mode(mock: httpx.AsyncClient, mode: str) -> None:
        if args.manual:
            print(f"  >>> NOW: {'stop/break the primary backend' if mode != 'ok' else 'start the primary backend again'} <<<")
        else:
            await mock.post(f"{MOCK_A}/admin/mode", json={"mode": mode})

    async with httpx.AsyncClient(base_url=GATEWAY, timeout=90) as http, httpx.AsyncClient(timeout=10) as mock:
        if not args.manual:
            await mock.post(f"{MOCK_A}/admin/mode", json={"mode": "ok"})
        t0 = time.perf_counter()
        poller = asyncio.create_task(poll_breaker(http, args.model, t0, timeline, stop))
        killed = restored = False
        t_kill = t_restore = 0.0
        interval = 1.0 / args.rps
        next_send = t0
        print(f"load {args.rps:g} rps for {args.duration:g}s; primary '{args.model}' goes '{args.mode}' at t={args.kill_at:g}s, restored at t={args.restore_at:g}s")
        while (now := time.perf_counter()) - t0 < args.duration:
            elapsed = now - t0
            if not killed and elapsed >= args.kill_at:
                await set_mode(mock, args.mode)
                killed, t_kill = True, time.perf_counter() - t0
                print(f"  t={t_kill:5.1f}s  primary -> {args.mode}")
            if killed and not restored and elapsed >= args.restore_at:
                await set_mode(mock, "ok")
                restored, t_restore = True, time.perf_counter() - t0
                print(f"  t={t_restore:5.1f}s  primary restored")
            if now >= next_send:
                tasks.append(asyncio.create_task(one_request(http, key, args.model, t0, samples)))
                next_send += interval
            await asyncio.sleep(0.002)
        await asyncio.gather(*tasks)
        stop.set()
        await poller
        if not args.manual:
            await mock.post(f"{MOCK_A}/admin/mode", json={"mode": "ok"})

    samples.sort(key=lambda s: s.sent_at)
    during = [s for s in samples if t_kill <= s.sent_at < t_restore]
    errors = [s for s in samples if s.status != 200]
    failed_over = [s for s in samples if s.fallback_from]
    normal = [s.latency_ms for s in samples if s.status == 200 and not s.fallback_from]
    fo_lat = [s.latency_ms for s in failed_over if s.status == 200]

    opened = next((t for t, st in timeline if t >= t_kill and st == "open"), None)
    resumed = next((s.sent_at + s.latency_ms / 1000 - t_restore for s in samples
                    if s.sent_at >= t_restore and s.status == 200 and s.model == args.model), None)

    summary = {
        "mode": args.mode, "requests": len(samples), "during_outage": len(during),
        "client_visible_errors": len(errors),
        "success_rate_during_outage": (sum(1 for s in during if s.status == 200) / len(during)) if during else None,
        "requests_needing_failover": len(failed_over),
        "normal_latency_ms": {"p50": percentile(normal, 50), "p95": percentile(normal, 95)},
        "failover_latency_ms": {"p50": percentile(fo_lat, 50), "p95": percentile(fo_lat, 95), "max": max(fo_lat) if fo_lat else None},
        "breaker_open_after_s": None if opened is None else round(opened - t_kill, 2),
        "back_on_primary_after_s": None if resumed is None else round(resumed, 2),
    }
    print("\n" + json.dumps(summary, indent=2))
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / f"failover-{args.mode}.json").write_text(json.dumps({"summary": summary, "samples": [s.__dict__ for s in samples]}, indent=1))
    print(f"\nraw samples -> scripts/out/failover-{args.mode}.json")
    if during:
        print(f"Request success during the primary outage: {summary['success_rate_during_outage']:.0%}")


if __name__ == "__main__":
    asyncio.run(main())

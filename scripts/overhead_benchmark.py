"""Gateway latency overhead: the same request sent straight to the backend vs through Gatekeeper.

    python scripts/overhead_benchmark.py --requests 500 --concurrency 8

Uses the mock backend with a fixed delay so that the difference is the gateway itself
(auth, rate limit, guardrails, routing, metering, logging), with the cache bypassed.
Reports both the client-measured difference and the gateway's own x-gatekeeper-overhead-ms.

Caveat for honesty: against a real model the backend latency dominates and varies; the overhead
figure to quote is the gateway-reported one (or this client-side delta measured on the same host/network).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time

import httpx
from _common import GATEWAY, MOCK_A, OUT_DIR, bearer, load_keys, percentile


async def run(label: str, url: str, headers: dict, body_fn, n: int, conc: int, collect_overhead: bool = False):
    lat: list[float] = []
    overhead: list[float] = []
    errors = 0
    sem = asyncio.Semaphore(conc)
    async with httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=conc * 2)) as http:
        async def one(i: int):
            nonlocal errors
            async with sem:
                t = time.perf_counter()
                try:
                    r = await http.post(url, json=body_fn(i), headers=headers)
                except httpx.HTTPError:
                    errors += 1
                    return
                ms = (time.perf_counter() - t) * 1000
                if r.status_code != 200:
                    errors += 1
                    return
                lat.append(ms)
                if collect_overhead and "x-gatekeeper-overhead-ms" in r.headers:
                    overhead.append(float(r.headers["x-gatekeeper-overhead-ms"]))

        start = time.perf_counter()
        await asyncio.gather(*[one(i) for i in range(n)])
        wall = time.perf_counter() - start
    print(f"{label:<10} p50 {percentile(lat, 50):7.1f} ms   p95 {percentile(lat, 95):7.1f} ms   p99 {percentile(lat, 99):7.1f} ms"
          f"   {len(lat) / wall:7.1f} req/s   errors {errors}")
    return lat, overhead, len(lat) / wall, errors


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", type=int, default=500)
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--warmup", type=int, default=50)
    ap.add_argument("--tenant", default="bench")
    ap.add_argument("--model", default="qwen-local")
    args = ap.parse_args()
    key = load_keys()[args.tenant]

    direct_body = lambda i: {"model": "Qwen/Qwen2.5-7B-Instruct", "temperature": 0, "messages": [{"role": "user", "content": f"overhead probe {i}"}]}
    gw_body = lambda i: {"model": args.model, "temperature": 0, "messages": [{"role": "user", "content": f"overhead probe {i}"}]}
    gw_headers = {**bearer(key), "x-gatekeeper-cache": "bypass"}

    print(f"{args.requests} requests, concurrency {args.concurrency}, cache bypassed\n")
    await run("warmup", f"{GATEWAY}/v1/chat/completions", gw_headers, gw_body, args.warmup, args.concurrency)
    d_lat, _, _, _ = await run("direct", f"{MOCK_A}/v1/chat/completions", {}, direct_body, args.requests, args.concurrency)
    g_lat, g_over, g_rps, g_err = await run("gateway", f"{GATEWAY}/v1/chat/completions", gw_headers, gw_body, args.requests, args.concurrency, True)

    delta = {p: percentile(g_lat, p) - percentile(d_lat, p) for p in (50, 95, 99)}
    print(f"\nclient-measured overhead  p50 +{delta[50]:.1f} ms   p95 +{delta[95]:.1f} ms   p99 +{delta[99]:.1f} ms")
    if g_over:
        print(f"gateway-reported overhead p50  {percentile(g_over, 50):.2f} ms   p95  {percentile(g_over, 95):.2f} ms   p99  {percentile(g_over, 99):.2f} ms")
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "overhead-benchmark.json").write_text(json.dumps({
        "requests": args.requests, "concurrency": args.concurrency,
        "direct": {p: percentile(d_lat, p) for p in (50, 95, 99)}, "gateway": {p: percentile(g_lat, p) for p in (50, 95, 99)},
        "client_overhead_ms": delta,
        "gateway_reported_overhead_ms": {p: percentile(g_over, p) for p in (50, 95, 99)} if g_over else None,
        "gateway_rps": g_rps, "errors": g_err,
    }, indent=2))
    print("\nsaved -> scripts/out/overhead-benchmark.json")


if __name__ == "__main__":
    asyncio.run(main())

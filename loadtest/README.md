# Load tests (k6)

`gateway.js` ramps a **constant arrival rate** (requests per second, independent of how slowly the server answers) up to `PEAK_RPS`,
holds it, and ramps down. A share of the traffic (`HIT_RATIO`) repeats a small pool of prompts that should be served from the semantic
cache; the rest are unique, uncached prompts that go to the model backend.

It reports: achieved requests per second, p50/p95/p99 latency, failures and 429s, the gateway-reported overhead on cache misses,
and the cache hit rate of the repeat traffic. Thresholds fail the run if p95 latency, failure rate or gateway overhead exceed their
budgets, or if k6 could not generate the requested rate (`dropped_iterations`).

## What the number means (read before quoting it)

The test targets a catalog backed by the **mock model with a fixed 40 ms latency**, so the result measures the *gateway*:
auth, rate limiting, guardrails, routing, cache lookup, metering and logging, on whatever compute you gave it. It is not LLM
throughput, which is bounded by Bedrock quotas or your GPU. Say so when you quote it:
"sustained N req/s at p95 M ms through the gateway on K pods, against a 40 ms mock backend".

## Local (docker compose)

```powershell
# stack running, demo data bootstrapped (python scripts\bootstrap_demo.py), key for the `bench` tenant:
$key = (Get-Content .demo-keys.json | ConvertFrom-Json).bench
docker run --rm -i -v "${PWD}/loadtest:/work" -w /work `
  -e BASE_URL=http://host.docker.internal:8080 -e API_KEY=$key -e MODEL=qwen-local -e PEAK_RPS=100 -e HOLD=1m `
  grafana/k6 run gateway.js
```

A laptop running Docker Desktop will saturate before an EKS deployment does; use a low `PEAK_RPS` first, and keep the load generator off the
machine that runs the gateway if you want a clean figure.

## EKS

In an isolated test environment, switch the gateway to `models.loadtest.yaml`, run k6 from a machine that is not
the bottleneck (a small EC2 instance in the same region is ideal), then switch the catalog back. Results (`summary.json`) are written to the
directory you mount.

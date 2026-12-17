// k6 load test for the Gatekeeper gateway: a ramping arrival rate (requests per second, independent of response time),
// with a configurable share of cache-hit traffic. Run it against a catalog that uses the mock model (local compose, or
// config/models.loadtest.yaml on EKS) so it measures the gateway, not an LLM provider's latency and quotas.
//
//   k6 run -e BASE_URL=http://localhost:8080 -e API_KEY=gk_... -e MODEL=qwen-local gateway.js
//
// Options (-e NAME=value):  BASE_URL, API_KEY (required), MODEL (default "auto"), PEAK_RPS (200), HOLD (2m),
//                           HIT_RATIO (0.3 = 30% of requests are repeats that should be cache hits), P95_MS (1500)
import http from "k6/http";
import { check, sleep } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";

const BASE_URL = (__ENV.BASE_URL || "http://localhost:8080").replace(/\/$/, "");
const API_KEY = __ENV.API_KEY;
const MODEL = __ENV.MODEL || "auto";
const PEAK_RPS = parseInt(__ENV.PEAK_RPS || "200", 10);
const HOLD = __ENV.HOLD || "2m";
const HIT_RATIO = parseFloat(__ENV.HIT_RATIO || "0.3");
const P95_MS = parseInt(__ENV.P95_MS || "1500", 10);

if (!API_KEY) {
  throw new Error("pass the tenant API key: -e API_KEY=gk_...");
}

const gatewayOverhead = new Trend("gateway_overhead_ms", true);   // x-gatekeeper-overhead-ms, cache misses only
const cacheHitRate = new Rate("cache_hit_rate");
const throttled = new Counter("throttled_429");

const POPULAR = Array.from({ length: 20 }, (_, i) => `What is the policy for popular question number ${i}?`);
const HEADERS = { "Content-Type": "application/json", Authorization: `Bearer ${API_KEY}` };

export const options = {
  scenarios: {
    ramp: {
      executor: "ramping-arrival-rate",
      startRate: 5,
      timeUnit: "1s",
      preAllocatedVUs: Math.max(20, Math.ceil(PEAK_RPS / 2)),
      maxVUs: Math.max(100, PEAK_RPS * 5),
      stages: [
        { target: Math.max(5, Math.floor(PEAK_RPS / 4)), duration: "30s" },
        { target: PEAK_RPS, duration: "1m" },
        { target: PEAK_RPS, duration: HOLD },
        { target: 0, duration: "15s" },
      ],
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    http_req_duration: [`p(95)<${P95_MS}`],
    gateway_overhead_ms: ["p(95)<100"],
    checks: ["rate>0.99"],
    dropped_iterations: ["count<1"],   // fails if k6 could not keep the target arrival rate
  },
  summaryTrendStats: ["avg", "med", "p(90)", "p(95)", "p(99)", "max"],
};

// Warm the cache with the popular prompts once, then give the gateway's background cache writes time to land.
export function setup() {
  for (const content of POPULAR) {
    http.post(`${BASE_URL}/v1/chat/completions`, JSON.stringify({
      model: MODEL, temperature: 0, messages: [{ role: "user", content }],
    }), { headers: HEADERS });
  }
  sleep(2);
}

export default function () {
  const wantHit = Math.random() < HIT_RATIO;
  const body = wantHit
    ? { model: MODEL, temperature: 0, messages: [{ role: "user", content: POPULAR[Math.floor(Math.random() * POPULAR.length)] }] }
    // temperature 1.0 is never cached: a guaranteed upstream call with a unique prompt
    : { model: MODEL, temperature: 1.0, messages: [{ role: "user", content: `unique ${__VU}-${__ITER}-${Date.now()} ${Math.random()}` }] };

  const res = http.post(`${BASE_URL}/v1/chat/completions`, JSON.stringify(body), { headers: HEADERS, tags: { kind: wantHit ? "hit" : "miss" } });

  if (res.status === 429) throttled.add(1);
  const ok = check(res, {
    "status is 200": (r) => r.status === 200,
    "has a completion": (r) => r.status === 200 && r.json("choices.0.message.content") !== "",
  });
  if (ok) {
    const cached = res.headers["X-Gatekeeper-Cache"] === "hit";
    if (wantHit) cacheHitRate.add(cached);
    const overhead = parseFloat(res.headers["X-Gatekeeper-Overhead-Ms"]);
    if (!cached && !Number.isNaN(overhead)) gatewayOverhead.add(overhead);
  }
}

export function handleSummary(data) {
  const m = data.metrics;
  const v = (name, key) => (m[name] && m[name].values && m[name].values[key] !== undefined ? m[name].values[key] : NaN);
  const f = (x, d = 1) => (Number.isNaN(x) ? "n/a" : x.toFixed(d));
  const text = [
    "",
    "Gatekeeper load test summary",
    `  requests            ${v("http_reqs", "count")}   achieved rate ${f(v("http_reqs", "rate"))} req/s (target peak ${PEAK_RPS})`,
    `  failed              ${f(v("http_req_failed", "rate") * 100, 2)}%   throttled (429) ${v("throttled_429", "count") || 0}`,
    `  latency             p50 ${f(v("http_req_duration", "med"))} ms   p95 ${f(v("http_req_duration", "p(95)"))} ms   p99 ${f(v("http_req_duration", "p(99)"))} ms`,
    `  gateway overhead    p50 ${f(v("gateway_overhead_ms", "med"), 2)} ms   p95 ${f(v("gateway_overhead_ms", "p(95)"), 2)} ms   (cache misses, gateway-reported)`,
    `  cache hit rate      ${f(v("cache_hit_rate", "rate") * 100)}% of the ${(HIT_RATIO * 100).toFixed(0)}% repeat traffic`,
    `  dropped iterations  ${v("dropped_iterations", "count") || 0}  (non-zero means k6 could not generate the target rate: raise VUs or use a bigger load generator)`,
    "",
  ].join("\n");
  return { stdout: text, "summary.json": JSON.stringify(data, null, 2) };
}

# Architecture notes

## Request sequence (non-streaming, cache miss, primary down)

```mermaid
sequenceDiagram
  autonumber
  participant C as Client
  participant G as Gateway
  participant R as Redis
  participant P as Postgres
  participant Q as Qwen (primary)
  participant N as Nova (fallback)

  C->>G: POST /v1/chat/completions (Bearer gk_...)
  G->>G: auth (in-process TTL cache; Postgres on miss)
  G->>R: token bucket (Lua, atomic)
  G->>R: month-to-date spend
  G->>G: render prompt template, guardrails (redact PII)
  G->>P: cache lookup (tenant-scoped, exact cosine)
  P-->>G: no match
  G->>G: rank candidates (policy, task, breakers)
  G->>Q: chat completion
  Q--xG: 503 / timeout
  Note over G: failure counted by Q's circuit breaker
  G->>N: chat completion (failover)
  N-->>G: answer + usage
  G-->>C: 200 + x-gatekeeper-* headers
  par background, off the request path
    G->>R: INCRBYFLOAT spend
    G->>P: cache store
    G->>P: batched request log + span timeline
  end
```

## Circuit breaker

```mermaid
stateDiagram-v2
  [*] --> closed
  closed --> open: N consecutive failures
  open --> half_open: cooldown elapsed (one probe let through)
  half_open --> closed: probe succeeds
  half_open --> open: probe fails
```

## Design decisions

| Decision | Why | Trade-off |
|---|---|---|
| Normalised upstream result instead of proxying raw bodies | One response shape across vLLM and Bedrock; failover and metering need parsed usage anyway | Tool calling is not passed through yet |
| Cost, token and log writes are asynchronous | Keeps database latency off the request path | A crash can lose the last fraction of a second of logs; budget enforcement is check-before / add-after, so in-flight requests can overshoot slightly |
| Rate limit and budget fail open when Redis is down | Availability of the LLM path beats strict metering during a Redis incident | Set `GK_FAIL_OPEN_ON_REDIS_ERROR=false` for strict environments |
| API-key lookups cached in-process for 60 s | Removes a Postgres round trip per request | A revoked key works for up to the TTL on each gateway process |
| Exact (not approximate) vector search within tenant + context | Correct under multi-tenancy; no ANN recall surprises | Linear in entries per (tenant, context); partition or add an index when a single context holds very many entries |
| Hashing embedder as the default | Zero dependencies, deterministic, makes CI and local runs trivial | Does not understand paraphrases; swap in Titan or an OpenAI-compatible embedder for real semantic matching |
| Eval judge calls go through the same OpenAI-compatible interface | One client for mock, gateway and any real model | Judge and subject model can be the same model; use a different, stronger judge for real evaluations |
| Spans stored in Postgres *and* exported to Jaeger | Dashboard drill-down works without an observability stack; Jaeger is there for distributed context | Two copies of timeline data |

## Data model (data-plane tables are under forced RLS)

```mermaid
erDiagram
  tenants ||--o{ api_keys : has
  tenants ||--o{ request_logs : owns
  tenants ||--o{ semantic_cache : owns
  tenants ||--o{ prompts : owns
  tenants ||--o{ guardrail_events : owns
  request_logs ||--o{ guardrail_events : "request_id"
```

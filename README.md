# Gatekeeper

[![CI](https://github.com/Manav-55/Gatekeeper/actions/workflows/ci.yml/badge.svg)](https://github.com/Manav-55/Gatekeeper/actions/workflows/ci.yml)

Gatekeeper is a multi-tenant language model gateway. Applications use a single OpenAI-compatible API
to route requests by cost, latency and task complexity. The gateway tracks usage, limits spending,
isolates cached responses by tenant and can switch providers before the first streamed token.

The local Docker Compose stack includes two deterministic mock providers. You can try routing, simulate
an outage and run prompt regression tests without an AWS account or model credentials.
See [Quick start](#quick-start-no-gpu-no-aws-account) and [Test results](#test-results).

## What it does

| Capability | How it works |
|---|---|
| **Unified API** | `POST /v1/chat/completions` (streaming and non-streaming), `GET /v1/models`. Works with the OpenAI SDK by changing `base_url`. |
| **Routing** | `model: "auto"` ranks models by the tenant's policy (`cost`, `latency`, `quality`, `balanced`) and a per-request task profile (simple / code / reasoning / long-context). An explicit model name is honoured and the rest become fallbacks. |
| **Failover** | Timeouts, connection errors, 5xx and 429 move to the next candidate; a per-model circuit breaker stops sending traffic to a dead model and probes it again after a cooldown. Streaming fails over until the first token. |
| **Tenants** | Per-tenant API keys (hashed), requests-per-minute token bucket (Redis, atomic Lua), monthly USD budget, allowed-model list, routing policy. |
| **Isolation** | Postgres **row-level security** on every data-plane table, enforced with a non-superuser role. A query that forgets `WHERE tenant_id = …` still cannot read another tenant's rows. |
| **Semantic cache** | pgvector, scoped per tenant. Hits cost $0 and the avoided cost is recorded, so savings are measured, not estimated. |
| **Eval-gated releases** | Prompts live in git with a golden dataset. A GitHub Actions job runs deterministic checks plus an LLM judge and fails the PR if quality drops versus the committed baseline. Publishing after merge requires gateway credentials. |
| **Guardrails** | PII redaction/blocking (regex + Luhn) and prompt-injection detection on the request path; every event is logged without storing the raw PII. |
| **Observability** | Per-request span timeline stored in Postgres **and** exported to Jaeger via OpenTelemetry. Next.js dashboard: usage, cost, cache savings, p50/p95 gateway overhead, failovers, trace drill-down, guardrail log, prompt versions, live circuit-breaker state. |

## Architecture

```mermaid
flowchart LR
  app[Any app / OpenAI SDK] -->|Bearer gk_...| gw

  subgraph gw[Gatekeeper gateway - FastAPI]
    direction TB
    a[Auth<br/>API key to tenant] --> rl[Rate limit<br/>Redis token bucket]
    rl --> bu[Budget check]
    bu --> pr[Prompt template<br/>versioned per tenant]
    pr --> gr[Guardrails<br/>PII + injection]
    gr --> ca{Semantic cache<br/>pgvector}
    ca -->|miss| ro[Router<br/>policy + task + breakers]
    ro --> fo[Failover loop]
  end

  ca -->|hit: $0| app
  fo --> vllm[Self-hosted Qwen<br/>vLLM]
  fo --> bed[Amazon Bedrock<br/>Nova]
  gw --> pg[(Postgres + pgvector<br/>RLS)]
  gw --> rd[(Redis)]
  gw -.OTLP.-> jg[Jaeger]
  dash[Next.js dashboard] -->|admin API| gw

  subgraph ci[GitHub Actions]
    pr1[PR changes a prompt] --> ev[Eval runner<br/>golden set + checks + judge]
    ev -->|regression| block[Merge blocked]
    ev -->|pass + merge| pub[Publish prompt version]
  end
  pub -->|admin API| gw
```

Request lifecycle, in order: **auth → rate limit → budget → prompt render → guardrails → cache lookup → route →
upstream call with failover → meter + cache store + log**. Everything after the upstream call that touches Postgres or
Redis is queued or run in the background, so it adds no latency to the response. More detail and sequence diagrams in
[docs/architecture.md](docs/architecture.md).

## Quick start (no GPU, no AWS account)

Requirements: Docker Desktop, Python 3.12+ (only for the helper scripts).

```bash
cp .env.example .env            # then set GK_ADMIN_TOKEN to a long random string
docker compose up --build       # gateway :8080, dashboard :3000, Jaeger :16686
```

In another terminal:

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r scripts/requirements.txt
python scripts/bootstrap_demo.py     # demo tenants, API keys (.demo-keys.json), prompt versions
python scripts/smoke_test.py         # 30+ end-to-end checks
```

By default two mock backends stand in for vLLM and Bedrock. They are deterministic rule-based simulators, **not real
models**: they exist so the whole platform (routing, failover, caching, evals) runs and is testable offline. To use
real backends see [Real models](#real-models).

### Call it like OpenAI

```bash
curl http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer $GATEKEEPER_KEY" -H "Content-Type: application/json" \
  -d '{"model":"auto","temperature":0,"messages":[{"role":"user","content":"What is your refund policy?"}]}' -i
```

Response headers show what the gateway did: `x-gatekeeper-model`, `x-gatekeeper-cache: hit|miss|bypass|off`,
`x-gatekeeper-cost-usd`, `x-gatekeeper-overhead-ms`, `x-gatekeeper-trace-id`, `x-gatekeeper-fallback-from`.

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8080/v1", api_key="gk_...")
resp = client.chat.completions.create(
    model="auto", temperature=0, messages=[],
    extra_body={"gatekeeper": {"prompt": {"name": "ticket-classifier",
                                          "variables": {"input": "I was charged twice, please refund me."}}}},
)
print(resp.choices[0].message.content)   # {"category": "billing", "urgency": "medium"}
```

Gatekeeper-specific options go in a `gatekeeper` object (or headers): `prompt` (template + variables), `cache: "bypass"`
(`x-gatekeeper-cache: bypass`), `task` (`x-gatekeeper-task`), `fallback: false` (`x-gatekeeper-no-fallback`).
Not supported yet: tool/function calling, `n > 1`, image inputs.

## Eval-gated prompt releases

```
evals/suites/<suite>/
  prompt.yaml     the prompt under test (system, user template, model, params, tenant)
  golden.jsonl    inputs + expected results (the golden dataset)
  suite.yaml      deterministic checks, optional LLM judge + rubric, gate thresholds
  baseline.json   per-case results of the last accepted prompt (committed)
```

On every pull request that touches `evals/**`, the **eval-gate** workflow runs each suite and fails when any of these hold:

* pass rate falls below an absolute floor, or drops more than the allowed amount versus `baseline.json`;
* the LLM-judge average falls below its floor or drops versus baseline;
* **N cases that passed in the baseline now fail** (reported by case id: "N regressions caught").

The report is posted to the job summary and uploaded as an artifact. To enforce the gate, require the **eval-gate** status check in the branch rules. After a merge, **publish-prompts** registers the new version when gateway credentials are configured.

Three deliberately broken prompts in `evals/examples/` demonstrate it: dropping the JSON instruction (every case
regresses), silently renaming a label so the JSON still parses (3 regressions that a naive validity test would miss),
and a "be creative" summariser (the judge catches the invented sentence).

```bash
pip install -e evals
docker compose up -d mock-llm-a
EVAL_BASE_URL=http://localhost:9001/v1 gatekeeper-evals run                                            # passes
EVAL_BASE_URL=http://localhost:9001/v1 gatekeeper-evals run --suite ticket-classifier \
    --prompt-file evals/examples/ticket-classifier.label-drift.yaml                                   # blocked, exit 1
```

CI defaults to the bundled mock model (free, deterministic, no secrets). Set the repo variable `EVAL_BACKEND=gateway`
plus secrets to evaluate real models; the thresholds and baselines then need to be re-calibrated on those models
(`gatekeeper-evals baseline`), and `max_regressions` should usually be 1 because real models are not deterministic.

## Multi-tenancy and what RLS does and does not give you

Data-plane tables (`request_logs`, `semantic_cache`, `prompts`, `guardrail_events`) have row-level security **forced**.
The gateway connects as `gatekeeper_app` (no superuser, no `BYPASSRLS`) and starts every transaction with
`set_config('app.tenant_id', …, true)`, which is transaction-local so it cannot leak across pooled connections.
`gateway/tests/test_rls_integration.py` proves, against a real database, that a query without a `WHERE` clause sees only the
caller's rows, that cross-tenant inserts are rejected, and that no tenant context means no rows.

Honest scope: RLS is defence in depth against **bugs in application queries**. It does not protect against a fully
compromised gateway process (which can set any tenant id), and the control-plane tables (`tenants`, `api_keys`) are
accessed only by gateway code, not via RLS.

## Routing, failover and their limits

* Candidates are scored by `cost`, measured latency (EWMA) and a quality gap versus what the task needs; breaker-open
  models are tried last. Failed models are probed again after `GK_BREAKER_COOLDOWN_S`.
* Fast failures (503, connection refused) fail over inside the same request, so clients see **no error**, just one extra
  attempt of latency. A *hung* backend is different: each request waits for the model's `timeout_s` before failing over, and
  the breaker only opens after `GK_BREAKER_FAILURE_THRESHOLD` such timeouts. Tune `timeout_s` per model; `failover_drill.py --mode hang`
  shows the effect.
* Circuit-breaker and latency state is per gateway process (run one worker, or add Redis-backed state before scaling out).
* Streaming can fail over only before the first token; a mid-stream failure is reported in the stream.

## Semantic cache and its limits

A request is cacheable when `temperature ≤ 0.3` (unset temperature is treated as non-deterministic). A hit needs the same
tenant, the same context (system prompt, earlier turns, model alias, `max_tokens`) **and** cosine similarity ≥ `GK_CACHE_SIMILARITY_THRESHOLD`
(default 0.90) between the latest user messages. When redaction is enabled, detected PII is redacted before cache lookup and storage.

* The default embedder is a dependency-free feature hasher: it matches casing, punctuation, typos and templated prompts with one changed value,
  but **not paraphrases**. Use Titan v2 (`GK_EMBEDDER=bedrock`) or any OpenAI-compatible embedding endpoint for genuine semantic matching.
* Lookup is exact cosine ranking within one tenant and context (correct under multi-tenancy, fine to tens of thousands of entries per context).
  An HNSW index with a post-filter can silently miss rows when other tenants dominate the index; partitioning by tenant is the scale-up path.
* Cache hit rate is workload-dependent. `cache_benchmark.py` prints the traffic mix next to the result; quote them together.

## Guardrails and their limits

PII: email, phone, SSN, credit card (Luhn-validated), AWS keys, `key=value` secrets: modes `off | redact | block` per tenant.
Injection: weighted heuristics for instruction-override, system-prompt exfiltration, role override, safety bypass: modes `off | flag | block`.
These are fast, explainable first-line filters. They will miss obfuscated or novel attacks and have false positives (a user *asking about*
"ignore previous instructions" is flagged). Treat them as one layer, not a guarantee.

## Observability

Each request records a span timeline (`auth`, `ratelimit`, `budget`, `prompt.render`, `guardrails`, `cache.lookup`, `route`,
`upstream.call`…) with GenAI-convention attributes (`gen_ai.request.model`, `gen_ai.usage.input_tokens`, …), stored in Postgres for the
dashboard and exported to Jaeger over OTLP. **Gateway overhead** is defined as total time minus time spent waiting on upstream models
(for streaming: time before the first upstream call), so it measures the gateway itself.

## Real models

* **Self-hosted Qwen:** run vLLM (OpenAI-compatible server) on a GPU host and use `config/models.aws.yaml` with `VLLM_BASE_URL`.
  No GPU? `config/models.ollama.yaml` runs a small Qwen on CPU through Ollama (`docker compose --profile ollama up`).
* **Bedrock Nova:** `config/models.aws.yaml` uses the Converse API with cross-region inference profiles; supply AWS credentials via `.env.aws`
  or an IAM role, and enable model access in the Bedrock console. Verify current prices before quoting cost numbers.

## Deploying to AWS (EKS)

```mermaid
flowchart LR
  user[Client] -->|HTTPS| alb[ALB<br/>AWS Load Balancer Controller]
  subgraph vpc[VPC - 2 AZs]
    subgraph pub[public subnets]
      alb
    end
    subgraph priv[private subnets - EKS]
      gw[gateway x2-6<br/>HPA]
      dash[dashboard]
      vllm[vLLM on g5.xlarge<br/>GPU group scaled to 0]
      jg[Jaeger]
      eso[External Secrets]
    end
    subgraph iso[isolated subnets]
      rds[(RDS Postgres 16<br/>pgvector + RLS)]
      rd[(ElastiCache Redis)]
    end
  end
  alb --> gw
  alb --> dash
  gw --> rds
  gw --> rd
  gw --> vllm
  gw -->|IRSA| bedrock[Amazon Bedrock<br/>Nova]
  eso -->|IRSA| sm[Secrets Manager]
  gh[GitHub Actions] -->|OIDC, no keys| ecr[ECR]
  gh -->|kubectl| priv
```

* **`infra/`** is an AWS CDK app (Python): VPC, EKS 1.33, node groups, add-ons, RDS, Redis, secrets, ECR, a keyless GitHub OIDC deploy role,
  optional budget alerts. Synth-only tests encode the security and cost decisions. See [infra/README.md](infra/README.md).
* **`deploy/`** holds the workloads as kustomize manifests plus `apply.sh` (secret, then database migration job, then workloads),
  `gpu.sh` (start/stop vLLM) and `teardown.sh` (remove the ALB before `cdk destroy`).
* Pods get no static credentials: Bedrock via IRSA, secrets via External Secrets from Secrets Manager, CI via OIDC.
* The GPU node group and vLLM are **scaled to zero by default**: with no GPU the gateway's self-hosted model fails fast and traffic fails over
  to Bedrock, so the default deployment is a live failover demo that costs no GPU money.
* Demo-grade by design, and named as such in `infra/README.md`: single NAT, single-AZ RDS, no Redis TLS, CI role is cluster-admin.

Review the [infrastructure settings](infra/README.md) and [manual deployment workflow](.github/workflows/deploy.yml) before provisioning AWS resources.

## Load tests

[`loadtest/gateway.js`](loadtest/gateway.js) is a k6 ramping-arrival-rate test with a configurable share of cache-hit traffic. It runs
against a mock backend with fixed latency, so the figure it produces is **gateway throughput**, not LLM throughput; the README in
`loadtest/` explains how to run it and how to quote the result honestly.

## Test results

| Local suite | Result | Scope |
|---|---|---|
| [Gateway](gateway/tests) | 61 passed, 1 skipped | Routing, failover, caching, input checks and API helpers. The additional isolation test requires PostgreSQL with pgvector. |
| [Evaluations](evals/tests) | 21 passed | A mock model exercises 15 ticket and 8 summary examples. The tests detected all three deliberately faulty prompt variants. |

Run the Python checks from the repository root with Python 3.12 or newer in a virtual environment.

```bash
python -m pip install -e "./gateway[dev]" -e "./evals[dev]"
(cd gateway && python -m pytest -q)
(cd evals && python -m pytest -q)
```

For performance experiments, run [the overhead benchmark](scripts/overhead_benchmark.py),
[cache benchmark](scripts/cache_benchmark.py) or [failover drill](scripts/failover_drill.py)
against a running stack. The [k6 workload](loadtest/README.md) uses a fixed-latency mock to isolate
gateway throughput.

## Repository layout

```
gateway/    FastAPI gateway: routing, failover, RLS data layer, cache, guardrails, admin API (+ unit tests)
dashboard/  Next.js 15 / TypeScript dashboard (server-side admin API calls; admin token never reaches the browser)
evals/      eval-gate runner, suites, golden datasets, deliberately broken example prompts (+ tests)
mock-llm/   deterministic OpenAI-compatible mock model with fault injection (also the CI eval backend)
config/     model catalogs: local (mocks), ollama, aws (vLLM + Bedrock), loadtest (in-cluster mock)
scripts/    bootstrap, smoke test, failover drill, cache benchmark, overhead benchmark
infra/      AWS CDK app (Python): network, EKS cluster + add-ons, data stores, budget alerts (+ synth tests)
deploy/     kustomize manifests, apply.sh, gpu.sh, teardown.sh
loadtest/   k6 script and notes
.github/    ci.yml, eval-gate.yml, publish-prompts.yml, deploy.yml
```

## Roadmap

* Per-tenant RAG indexes
* Tool/function calling pass-through, Redis-backed circuit-breaker state for multi-replica deployments
* Prometheus metrics endpoint and alerting rules
* Production hardening of the AWS stack: Multi-AZ RDS, Redis TLS + AUTH, namespace-scoped CI access, WAF on the ALB, per-AZ NAT

## License

MIT.

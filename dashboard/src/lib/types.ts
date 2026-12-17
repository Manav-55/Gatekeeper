export interface Totals {
  requests: number;
  ok: number;
  errors: number;
  throttled: number;
  blocked: number;
  cache_hits: number;
  failovers: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  saved_usd: number;
  overhead_p50_ms: number | null;
  overhead_p95_ms: number | null;
  hit_latency_p50_ms: number | null;
  hit_latency_p95_ms: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  cache_hit_rate: number;
  cost_reduction_pct: number;
  error_rate: number;
}

export interface SeriesPoint {
  bucket: string;
  requests: number;
  cache_hits: number;
  errors: number;
  cost_usd: number;
  saved_usd: number;
}

export interface Overview {
  hours: number;
  totals: Totals;
  series: SeriesPoint[];
  bucket_seconds: number;
  by_model: { model: string; requests: number; cost_usd: number; avg_latency_ms: number }[];
  by_tenant: { tenant: string; requests: number; cache_hits: number; cost_usd: number; saved_usd: number; tokens: number }[];
}

export interface Tenant {
  id: string;
  slug: string;
  name: string;
  status: string;
  rpm_limit: number;
  monthly_budget_usd: number | null;
  routing_policy: string;
  allowed_models: string[] | null;
  cache_enabled: boolean;
  pii_mode: string;
  injection_mode: string;
  created_at: string;
  requests_month?: number;
  cost_month_usd?: number;
  cache_hits_month?: number;
  saved_month_usd?: number;
}

export interface TenantDetail {
  tenant: Tenant;
  keys: { id: string; key_prefix: string; label: string | null; created_at: string; revoked_at: string | null }[];
  daily: { day: string; requests: number; cache_hits: number; cost_usd: number; saved_usd: number }[];
  spent_month_usd: number;
}

export interface RequestRow {
  id: string;
  tenant: string;
  created_at: string;
  status: string;
  http_status: number | null;
  model_requested: string | null;
  model_used: string | null;
  provider: string | null;
  task_type: string | null;
  stream: boolean;
  cache_hit: boolean;
  cache_similarity: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  cost_saved_usd: number;
  latency_ms: number | null;
  gateway_overhead_ms: number | null;
  fallback_from: string | null;
  prompt_name: string | null;
  prompt_version: number | null;
  guardrail_flags: string[] | null;
  error: string | null;
  trace_id: string | null;
}

export interface Span {
  name: string;
  start_ms: number;
  dur_ms: number | null;
  attrs: Record<string, string | number | boolean>;
}

export interface Attempt {
  model: string;
  outcome: string;
  ms: number;
  error: string | null;
}

export interface RequestDetail {
  request: RequestRow & {
    route_reason: string | null;
    upstream_ms: number | null;
    timeline: Span[] | null;
    attempts: Attempt[] | null;
  };
  guardrail_events: { kind: string; action: string; detail: Record<string, unknown>; created_at: string }[];
}

export interface GuardrailEvent {
  id: string;
  tenant: string;
  request_id: string | null;
  kind: string;
  action: string;
  detail: Record<string, unknown>;
  created_at: string;
}

export interface PromptRow {
  tenant: string;
  name: string;
  version: number;
  is_active: boolean;
  note: string | null;
  created_at: string;
  model_hint: string | null;
  params: Record<string, unknown>;
  system_template: string;
  user_template: string;
  content_hash: string;
}

export interface ModelState {
  id: string;
  provider: string;
  tier: string;
  quality: number;
  context_window: number;
  price_in_per_mtok: number;
  price_out_per_mtok: number;
  breaker: "closed" | "open" | "half_open";
  consecutive_failures: number;
  ewma_latency_ms: number | null;
  ok: number;
  errors: number;
  last_error: string | null;
}

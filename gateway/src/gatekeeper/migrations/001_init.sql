-- Gatekeeper schema v1.
-- Control-plane tables (tenants, api_keys): no RLS; only the gateway touches them.
-- Data-plane tables (request_logs, semantic_cache, prompts, guardrail_events): RLS forced,
-- so a query that forgets its `WHERE tenant_id = ...` still cannot see another tenant's rows.

CREATE EXTENSION IF NOT EXISTS vector;

DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'gatekeeper_app') THEN
    CREATE ROLE gatekeeper_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;

-- ---------------------------------------------------------------- control plane

CREATE TABLE tenants (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug               text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,38}$'),
  name               text NOT NULL,
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
  rpm_limit          integer NOT NULL DEFAULT 60 CHECK (rpm_limit > 0),
  monthly_budget_usd double precision CHECK (monthly_budget_usd IS NULL OR monthly_budget_usd >= 0),
  routing_policy     text NOT NULL DEFAULT 'balanced' CHECK (routing_policy IN ('cost', 'latency', 'quality', 'balanced')),
  allowed_models     text[],                        -- NULL = every model in the catalog
  cache_enabled      boolean NOT NULL DEFAULT true,
  pii_mode           text NOT NULL DEFAULT 'redact' CHECK (pii_mode IN ('off', 'redact', 'block')),
  injection_mode     text NOT NULL DEFAULT 'flag'   CHECK (injection_mode IN ('off', 'flag', 'block')),
  created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  key_prefix  text NOT NULL,                        -- first characters, safe to display
  key_hash    text NOT NULL UNIQUE,                 -- sha256 of the key; the key itself is never stored
  label       text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  revoked_at  timestamptz
);
CREATE INDEX api_keys_tenant_idx ON api_keys (tenant_id);

-- ---------------------------------------------------------------- data plane

CREATE TABLE request_logs (
  id                  uuid PRIMARY KEY,
  tenant_id           uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  created_at          timestamptz NOT NULL DEFAULT now(),
  trace_id            text,
  key_id              uuid,
  model_requested     text,
  model_used          text,
  provider            text,
  route_reason        text,
  task_type           text,
  stream              boolean NOT NULL DEFAULT false,
  status              text NOT NULL,                -- ok | error | blocked | rate_limited | budget_exceeded
  http_status         integer,
  cache_hit           boolean NOT NULL DEFAULT false,
  cache_similarity    double precision,
  prompt_tokens       integer NOT NULL DEFAULT 0,
  completion_tokens   integer NOT NULL DEFAULT 0,
  cost_usd            double precision NOT NULL DEFAULT 0,
  cost_saved_usd      double precision NOT NULL DEFAULT 0,
  latency_ms          double precision,
  upstream_ms         double precision,
  gateway_overhead_ms double precision,
  fallback_from       text,
  attempts            jsonb,
  timeline            jsonb,
  prompt_name         text,
  prompt_version      integer,
  guardrail_flags     text[],
  error               text
);
CREATE INDEX request_logs_tenant_time_idx ON request_logs (tenant_id, created_at DESC);
CREATE INDEX request_logs_time_idx ON request_logs (created_at DESC);

CREATE TABLE semantic_cache (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id         uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  context_hash      text NOT NULL,                  -- system prompt + earlier turns + sampling params
  embedding         vector(__EMBED_DIM__) NOT NULL, -- embedding of the latest user message
  prompt_excerpt    text,
  response          jsonb NOT NULL,
  prompt_tokens     integer NOT NULL DEFAULT 0,
  completion_tokens integer NOT NULL DEFAULT 0,
  cost_usd          double precision NOT NULL DEFAULT 0,
  model_used        text,
  hits              integer NOT NULL DEFAULT 0,
  created_at        timestamptz NOT NULL DEFAULT now(),
  last_hit_at       timestamptz,
  expires_at        timestamptz NOT NULL
);
-- Lookups filter to one tenant + one context, then rank the (small) remaining set by exact
-- cosine distance. That stays correct under multi-tenancy; an ANN index (HNSW) with a
-- post-filter can miss rows once other tenants dominate the index. See README "scaling the cache".
CREATE INDEX semantic_cache_lookup_idx ON semantic_cache (tenant_id, context_hash, expires_at);

CREATE TABLE prompts (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  name             text NOT NULL,
  version          integer NOT NULL,
  system_template  text NOT NULL DEFAULT '',
  user_template    text NOT NULL,
  params           jsonb NOT NULL DEFAULT '{}',
  model_hint       text,
  content_hash     text NOT NULL,
  is_active        boolean NOT NULL DEFAULT false,
  note             text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name, version)
);
CREATE UNIQUE INDEX prompts_one_active_idx ON prompts (tenant_id, name) WHERE is_active;

CREATE TABLE guardrail_events (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  request_id  uuid,
  kind        text NOT NULL,                        -- pii | injection
  action      text NOT NULL,                        -- redacted | blocked | flagged
  detail      jsonb NOT NULL DEFAULT '{}',          -- kinds/counts/rule names; never raw PII
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX guardrail_events_time_idx ON guardrail_events (created_at DESC);
CREATE INDEX guardrail_events_tenant_idx ON guardrail_events (tenant_id, created_at DESC);

-- ---------------------------------------------------------------- row-level security

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['request_logs', 'semantic_cache', 'prompts', 'guardrail_events'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$
      CREATE POLICY tenant_isolation ON %I
        USING (
          tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
          OR current_setting('app.is_admin', true) = 'true'
        )
        WITH CHECK (
          tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
          OR current_setting('app.is_admin', true) = 'true'
        )
    $p$, t);
  END LOOP;
END $$;

-- ---------------------------------------------------------------- privileges

GRANT USAGE ON SCHEMA public TO gatekeeper_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO gatekeeper_app;
REVOKE ALL ON schema_migrations FROM gatekeeper_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO gatekeeper_app;

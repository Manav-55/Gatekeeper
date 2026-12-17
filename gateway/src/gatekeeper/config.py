from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All gateway settings. Every field can be set with a `GK_<NAME>` environment variable."""

    model_config = SettingsConfigDict(env_prefix="GK_", env_file=".env", extra="ignore")

    env: str = "dev"
    admin_token: str = ""

    # Postgres. The gateway runs as the least-privilege `gatekeeper_app` role so that
    # row-level security applies. The admin URL (superuser/owner) is used by the migrator only.
    database_url: str = "postgresql://gatekeeper_app:app-dev-password@postgres:5432/gatekeeper"
    database_admin_url: str = "postgresql://postgres:postgres-dev-password@postgres:5432/gatekeeper"
    database_app_password: str = ""
    db_pool_min: int = 2
    db_pool_max: int = 20

    redis_url: str = "redis://redis:6379/0"
    # If Redis is unreachable, keep serving (rate limits / budgets are skipped) instead of failing requests.
    fail_open_on_redis_error: bool = True

    models_config: str = "/app/config/models.local.yaml"

    # auth
    api_key_cache_ttl_s: float = 60.0

    # routing / failover
    max_attempts: int = 3
    request_deadline_s: float = 60.0
    first_token_timeout_s: float = 15.0
    breaker_failure_threshold: int = 3
    breaker_cooldown_s: float = 15.0
    prior_latency_ms: float = 500.0

    # semantic cache
    cache_enabled: bool = True
    cache_similarity_threshold: float = 0.90
    cache_ttl_s: int = 86400
    cache_max_temperature: float = 0.3
    embedder: Literal["hash", "openai", "bedrock"] = "hash"
    embed_dim: int = 256
    embed_base_url: str = ""
    embed_api_key: str = ""
    embed_model: str = ""
    aws_region: str = "us-east-1"

    # observability
    otel_enabled: bool = True
    otlp_endpoint: str = "http://jaeger:4318"
    log_queue_size: int = 20000
    log_retention_days: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()

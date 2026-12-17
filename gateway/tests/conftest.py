from __future__ import annotations

import pytest

from gatekeeper.models_catalog import ModelSpec
from gatekeeper.router import Router


def spec(model_id: str, quality: int, ctx: int, price_in: float, price_out: float, timeout_s: float = 5.0) -> ModelSpec:
    return ModelSpec(
        id=model_id, provider="openai_compat", upstream_model=model_id, base_url="http://x/v1/", quality=quality,
        context_window=ctx, price_in_per_mtok=price_in, price_out_per_mtok=price_out, timeout_s=timeout_s,
    )


@pytest.fixture
def catalog() -> dict[str, ModelSpec]:
    return {
        "cheap": spec("cheap", 2, 32_000, 0.05, 0.10),
        "mid": spec("mid", 3, 128_000, 0.06, 0.24),
        "pro": spec("pro", 5, 300_000, 0.80, 3.20),
    }


@pytest.fixture
def router(catalog) -> Router:
    return Router(catalog, breaker_threshold=3, breaker_cooldown_s=15.0, prior_latency_ms=500.0)

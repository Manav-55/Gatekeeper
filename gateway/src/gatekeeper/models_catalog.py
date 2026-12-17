from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

KNOWN_PROVIDERS = {"openai_compat", "bedrock"}
_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_env(value: str, env: Mapping[str, str] | None = None) -> str:
    """Expand ${NAME} and ${NAME:-default} using the environment."""
    env = os.environ if env is None else env

    def repl(m: re.Match) -> str:
        name, default = m.group(1), m.group(2)
        found = env.get(name)
        if found:
            return found
        return default if default is not None else ""

    return _ENV.sub(repl, value)


@dataclass(frozen=True)
class ModelSpec:
    id: str
    provider: str
    upstream_model: str
    base_url: str = ""
    api_key: str = ""
    region: str = ""
    tier: str = "self_hosted"          # self_hosted | managed
    quality: int = 3                   # 1 (cheap/weak) .. 5 (best)
    context_window: int = 8192
    price_in_per_mtok: float = 0.0
    price_out_per_mtok: float = 0.0
    timeout_s: float = 30.0
    capabilities: tuple[str, ...] = field(default_factory=lambda: ("chat",))

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens * self.price_in_per_mtok + completion_tokens * self.price_out_per_mtok
        ) / 1_000_000


def parse_catalog(raw: dict, env: Mapping[str, str] | None = None) -> dict[str, ModelSpec]:
    entries = raw.get("models") or []
    if not entries:
        raise ValueError("model catalog is empty: expected a top-level `models:` list")
    catalog: dict[str, ModelSpec] = {}
    for item in entries:
        item = {k: (expand_env(v, env) if isinstance(v, str) else v) for k, v in item.items()}
        spec = ModelSpec(
            id=item["id"],
            provider=item["provider"],
            upstream_model=item["upstream_model"],
            base_url=item.get("base_url", ""),
            api_key=item.get("api_key", ""),
            region=item.get("region", ""),
            tier=item.get("tier", "self_hosted"),
            quality=int(item.get("quality", 3)),
            context_window=int(item.get("context_window", 8192)),
            price_in_per_mtok=float(item.get("price_in_per_mtok", 0.0)),
            price_out_per_mtok=float(item.get("price_out_per_mtok", 0.0)),
            timeout_s=float(item.get("timeout_s", 30.0)),
            capabilities=tuple(item.get("capabilities", ["chat"])),
        )
        if spec.provider not in KNOWN_PROVIDERS:
            raise ValueError(f"model {spec.id!r}: unknown provider {spec.provider!r}")
        if not 1 <= spec.quality <= 5:
            raise ValueError(f"model {spec.id!r}: quality must be 1..5")
        if spec.provider == "openai_compat" and not spec.base_url:
            raise ValueError(f"model {spec.id!r}: openai_compat models need base_url")
        if spec.id == "auto":
            raise ValueError("'auto' is reserved for policy-based routing")
        if spec.id in catalog:
            raise ValueError(f"duplicate model id {spec.id!r}")
        catalog[spec.id] = spec
    return catalog


def load_catalog(path: str | Path) -> dict[str, ModelSpec]:
    with open(path, encoding="utf-8") as fh:
        return parse_catalog(yaml.safe_load(fh))

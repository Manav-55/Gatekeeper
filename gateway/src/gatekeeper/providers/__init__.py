from __future__ import annotations

from .base import Provider, ProviderError, ProviderRegistry, StreamChunk, UpstreamRequest, UpstreamResult
from .bedrock import BedrockProvider
from .openai_compat import OpenAICompatProvider


def build_registry(default_region: str = "us-east-1") -> ProviderRegistry:
    return ProviderRegistry(
        providers={
            "openai_compat": OpenAICompatProvider(),
            "bedrock": BedrockProvider(default_region=default_region),
        }
    )


__all__ = [
    "Provider", "ProviderError", "ProviderRegistry", "StreamChunk", "UpstreamRequest",
    "UpstreamResult", "BedrockProvider", "OpenAICompatProvider", "build_registry",
]

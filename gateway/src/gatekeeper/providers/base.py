from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol

from ..models_catalog import ModelSpec


class ProviderError(Exception):
    """An upstream failure. `retryable` means 'try another model' (outage, throttling, timeout)."""

    def __init__(self, message: str, retryable: bool = True, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


@dataclass
class UpstreamRequest:
    messages: list[dict]
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    stop: list[str] | None = None


@dataclass
class UpstreamResult:
    content: str
    finish_reason: str = "stop"
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class StreamChunk:
    delta: str | None = None
    finish_reason: str | None = None
    usage: tuple[int, int] | None = None   # (prompt_tokens, completion_tokens)


class Provider(Protocol):
    async def complete(self, spec: ModelSpec, req: UpstreamRequest) -> UpstreamResult: ...

    def stream(self, spec: ModelSpec, req: UpstreamRequest) -> AsyncIterator[StreamChunk]: ...

    async def aclose(self) -> None: ...


@dataclass
class ProviderRegistry:
    providers: dict[str, Provider] = field(default_factory=dict)

    def get(self, name: str) -> Provider:
        return self.providers[name]

    async def aclose(self) -> None:
        for p in self.providers.values():
            await p.aclose()

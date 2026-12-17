"""Provider for any OpenAI-compatible server: vLLM, Ollama, LiteLLM, or the bundled mock."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx

from ..models_catalog import ModelSpec
from .base import ProviderError, StreamChunk, UpstreamRequest, UpstreamResult

RETRYABLE_STATUS = {404, 408, 409, 425, 429}


class OpenAICompatProvider:
    def __init__(self) -> None:
        self._clients: dict[str, httpx.AsyncClient] = {}

    def _client(self, spec: ModelSpec) -> httpx.AsyncClient:
        key = f"{spec.base_url}|{spec.timeout_s}"
        client = self._clients.get(key)
        if client is None:
            headers = {"Authorization": f"Bearer {spec.api_key}"} if spec.api_key else {}
            base = spec.base_url if spec.base_url.endswith("/") else spec.base_url + "/"
            client = httpx.AsyncClient(
                base_url=base,
                headers=headers,
                timeout=httpx.Timeout(spec.timeout_s, connect=3.0),
                limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
            )
            self._clients[key] = client
        return client

    @staticmethod
    def _payload(spec: ModelSpec, req: UpstreamRequest, stream: bool) -> dict:
        payload: dict = {"model": spec.upstream_model, "messages": req.messages, "stream": stream}
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if req.max_tokens is not None:
            payload["max_tokens"] = req.max_tokens
        if req.top_p is not None:
            payload["top_p"] = req.top_p
        if req.stop:
            payload["stop"] = req.stop
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    @staticmethod
    def _status_error(status: int, body: str) -> ProviderError:
        retryable = status in RETRYABLE_STATUS or status >= 500
        return ProviderError(f"upstream returned {status}: {body[:200]}", retryable=retryable, status=status)

    async def complete(self, spec: ModelSpec, req: UpstreamRequest) -> UpstreamResult:
        client = self._client(spec)
        try:
            resp = await client.post("chat/completions", json=self._payload(spec, req, stream=False))
        except httpx.TimeoutException as exc:
            raise ProviderError("upstream timeout", retryable=True) from exc
        except httpx.TransportError as exc:
            raise ProviderError(f"upstream connection failed: {exc!r}", retryable=True) from exc
        if resp.status_code >= 400:
            raise self._status_error(resp.status_code, resp.text)
        try:
            data = resp.json()
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            return UpstreamResult(
                content=choice["message"].get("content") or "",
                finish_reason=choice.get("finish_reason") or "stop",
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"malformed upstream response: {exc!r}", retryable=True) from exc

    async def stream(self, spec: ModelSpec, req: UpstreamRequest) -> AsyncIterator[StreamChunk]:
        client = self._client(spec)
        try:
            async with client.stream(
                "POST", "chat/completions", json=self._payload(spec, req, stream=True)
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    raise self._status_error(resp.status_code, body)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except ValueError:
                        continue
                    usage = obj.get("usage")
                    choices = obj.get("choices") or []
                    delta = finish = None
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content")
                        finish = choices[0].get("finish_reason")
                    yield StreamChunk(
                        delta=delta or None,
                        finish_reason=finish,
                        usage=(int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))
                        if usage
                        else None,
                    )
        except httpx.TimeoutException as exc:
            raise ProviderError("upstream timeout", retryable=True) from exc
        except httpx.TransportError as exc:
            raise ProviderError(f"upstream connection failed: {exc!r}", retryable=True) from exc

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()

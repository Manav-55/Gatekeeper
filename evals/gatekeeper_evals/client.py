from __future__ import annotations

import asyncio
import os
from typing import Protocol

import httpx

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class LLMError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class LLM(Protocol):
    async def chat(self, model: str, messages: list[dict], temperature: float = 0.0, max_tokens: int | None = None) -> str: ...


class HTTPClient:
    """OpenAI-compatible chat client. Works against the Gatekeeper gateway or any /v1 server.

    Sends `x-gatekeeper-cache: bypass` so evaluations always hit a real model, never the semantic cache.
    """

    def __init__(self, base_url: str, api_key: str = "", timeout: float = 90.0, retries: int = 2):
        base = base_url if base_url.endswith("/") else base_url + "/"
        headers = {"x-gatekeeper-cache": "bypass"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.AsyncClient(base_url=base, headers=headers, timeout=timeout)
        self.retries = retries

    async def chat(self, model: str, messages: list[dict], temperature: float = 0.0, max_tokens: int | None = None) -> str:
        payload: dict = {"model": model, "messages": messages, "temperature": temperature}
        if max_tokens:
            payload["max_tokens"] = max_tokens
        last: LLMError | None = None
        for attempt in range(self.retries + 1):
            try:
                resp = await self._client.post("chat/completions", json=payload)
            except httpx.TransportError as exc:
                last = LLMError(f"transport error: {exc!r}", retryable=True)
            else:
                if resp.status_code in RETRYABLE_STATUS:
                    last = LLMError(f"{resp.status_code}: {resp.text[:200]}", retryable=True)
                elif resp.status_code >= 400:
                    raise LLMError(f"{resp.status_code}: {resp.text[:300]}")
                else:
                    try:
                        return resp.json()["choices"][0]["message"]["content"] or ""
                    except (KeyError, IndexError, TypeError, ValueError) as exc:
                        raise LLMError(f"malformed response: {exc!r}") from exc
            if attempt < self.retries:
                await asyncio.sleep(1.5 * (attempt + 1))
        raise LLMError(f"model call failed after {self.retries + 1} attempts: {last}")

    async def aclose(self) -> None:
        await self._client.aclose()


def client_from_env() -> HTTPClient:
    return HTTPClient(os.getenv("EVAL_BASE_URL", "http://localhost:9000/v1"), os.getenv("EVAL_API_KEY", ""))

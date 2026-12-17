"""Amazon Bedrock provider using the Converse / ConverseStream APIs (works for Nova and others).

boto3 is synchronous, so calls run in a dedicated thread pool; streaming uses a worker
thread that feeds an asyncio queue. Credentials come from the standard AWS chain
(environment, shared config, or the task/pod role in AWS).
"""
from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor

from ..models_catalog import ModelSpec
from .base import ProviderError, StreamChunk, UpstreamRequest, UpstreamResult

# Anything that is not the caller's fault is worth failing over for. AccessDenied is included
# on purpose: a model that is not enabled in this account should not take requests down with it.
NON_RETRYABLE_CODES = {"ValidationException"}
STOP_REASONS = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
                "content_filtered": "content_filter", "guardrail_intervened": "content_filter"}


def to_converse(messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """OpenAI-style messages -> (system blocks, alternating user/assistant messages)."""
    system: list[dict] = []
    out: list[dict] = []
    for m in messages:
        text = m["content"] if isinstance(m["content"], str) else str(m["content"])
        if m["role"] == "system":
            system.append({"text": text})
            continue
        role = "assistant" if m["role"] == "assistant" else "user"
        if out and out[-1]["role"] == role:
            out[-1]["content"].append({"text": text})
        else:
            out.append({"role": role, "content": [{"text": text}]})
    if not out or out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"text": "."}]})
    return system, out


def inference_config(req: UpstreamRequest) -> dict:
    cfg: dict = {}
    if req.max_tokens is not None:
        cfg["maxTokens"] = req.max_tokens
    if req.temperature is not None:
        cfg["temperature"] = req.temperature
    if req.top_p is not None:
        cfg["topP"] = req.top_p
    if req.stop:
        cfg["stopSequences"] = req.stop
    return cfg


class BedrockProvider:
    def __init__(self, default_region: str = "us-east-1", max_workers: int = 64) -> None:
        self.default_region = default_region
        self._clients: dict[tuple[str, float], object] = {}
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="bedrock")

    def _client(self, spec: ModelSpec):
        import boto3
        from botocore.config import Config

        region = spec.region or self.default_region
        key = (region, spec.timeout_s)
        client = self._clients.get(key)
        if client is None:
            client = boto3.client(
                "bedrock-runtime",
                region_name=region,
                config=Config(connect_timeout=3, read_timeout=spec.timeout_s, retries={"max_attempts": 1}),
            )
            self._clients[key] = client
        return client

    def _kwargs(self, spec: ModelSpec, req: UpstreamRequest) -> dict:
        system, messages = to_converse(req.messages)
        kwargs: dict = {"modelId": spec.upstream_model, "messages": messages}
        if system:
            kwargs["system"] = system
        cfg = inference_config(req)
        if cfg:
            kwargs["inferenceConfig"] = cfg
        return kwargs

    @staticmethod
    def _wrap(exc: Exception) -> ProviderError:
        code = ""
        resp = getattr(exc, "response", None)
        if isinstance(resp, dict):
            code = resp.get("Error", {}).get("Code", "")
        name = type(exc).__name__
        if "Timeout" in name or "ReadTimeout" in name or code == "ModelTimeoutException":
            return ProviderError("bedrock timeout", retryable=True)
        if code in NON_RETRYABLE_CODES:
            return ProviderError(f"bedrock rejected the request ({code}): {exc}", retryable=False, status=400)
        return ProviderError(f"bedrock error {code or name}: {exc}", retryable=True)

    async def complete(self, spec: ModelSpec, req: UpstreamRequest) -> UpstreamResult:
        client = self._client(spec)
        kwargs = self._kwargs(spec, req)
        loop = asyncio.get_running_loop()
        try:
            resp = await loop.run_in_executor(self._pool, lambda: client.converse(**kwargs))
        except Exception as exc:  # botocore raises many types; _wrap classifies them
            raise self._wrap(exc) from exc
        try:
            parts = resp["output"]["message"]["content"]
            text = "".join(p.get("text", "") for p in parts)
            usage = resp.get("usage", {})
            return UpstreamResult(
                content=text,
                finish_reason=STOP_REASONS.get(resp.get("stopReason", "end_turn"), "stop"),
                prompt_tokens=int(usage.get("inputTokens", 0)),
                completion_tokens=int(usage.get("outputTokens", 0)),
            )
        except (KeyError, TypeError) as exc:
            raise ProviderError(f"malformed bedrock response: {exc!r}", retryable=True) from exc

    async def stream(self, spec: ModelSpec, req: UpstreamRequest) -> AsyncIterator[StreamChunk]:
        client = self._client(spec)
        kwargs = self._kwargs(spec, req)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()   # unbounded: the worker never blocks on a gone consumer
        stop = threading.Event()

        def put(item) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, item)

        def worker() -> None:
            try:
                resp = client.converse_stream(**kwargs)
                for event in resp["stream"]:
                    if stop.is_set():
                        break
                    if "contentBlockDelta" in event:
                        text = event["contentBlockDelta"].get("delta", {}).get("text")
                        if text:
                            put(StreamChunk(delta=text))
                    elif "messageStop" in event:
                        reason = event["messageStop"].get("stopReason", "end_turn")
                        put(StreamChunk(finish_reason=STOP_REASONS.get(reason, "stop")))
                    elif "metadata" in event:
                        usage = event["metadata"].get("usage", {})
                        put(StreamChunk(usage=(int(usage.get("inputTokens", 0)), int(usage.get("outputTokens", 0)))))
                put(None)
            except Exception as exc:
                put(exc)

        self._pool.submit(worker)
        try:
            while True:
                item = await queue.get()
                if item is None:
                    return
                if isinstance(item, Exception):
                    raise self._wrap(item) from item
                yield item
        finally:
            stop.set()

    async def aclose(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

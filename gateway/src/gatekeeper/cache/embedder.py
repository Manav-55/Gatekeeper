"""Embedders for the semantic cache.

  hash     - feature hashing of character n-grams + words. No model, no network, deterministic
             across restarts. Catches typos, casing, punctuation and small rewordings; it does
             NOT understand synonyms. Good default for dev and CI.
  openai   - any OpenAI-compatible /v1/embeddings endpoint (vLLM, Ollama, ...).
  bedrock  - Amazon Titan Text Embeddings v2 (256/512/1024 dimensions).

The vector dimension is fixed in the database schema (GK_EMBED_DIM, default 256) when the
first migration runs.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import zlib
from typing import Protocol

import httpx


class Embedder(Protocol):
    dim: int

    async def embed(self, text: str) -> list[float]: ...

    async def aclose(self) -> None: ...


_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalize(text: str) -> str:
    return " ".join(_NON_WORD.sub(" ", text.lower()).split())


class HashingEmbedder:
    MAX_CHARS = 3000   # head + tail of very long prompts

    def __init__(self, dim: int = 256):
        self.dim = dim

    def _features(self, text: str):
        norm = normalize(text)
        if len(norm) > self.MAX_CHARS:
            half = self.MAX_CHARS // 2
            norm = norm[:half] + " " + norm[-half:]
        words = norm.split()
        padded = f" {norm} "
        for n in (3, 4):
            for i in range(len(padded) - n + 1):
                yield padded[i:i + n], 1.0
        for w in words:
            yield "w:" + w, 1.5
        for a, b in zip(words, words[1:], strict=False):
            yield f"b:{a} {b}", 1.0

    async def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feature, weight in self._features(text):
            h = zlib.crc32(feature.encode("utf-8"))
            sign = 1.0 if (h >> 16) & 1 else -1.0
            vec[h % self.dim] += sign * weight
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    async def aclose(self) -> None:
        return None


class OpenAIEmbedder:
    def __init__(self, base_url: str, model: str, api_key: str = "", dim: int = 256):
        self.dim = dim
        self.model = model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        base = base_url if base_url.endswith("/") else base_url + "/"
        self._client = httpx.AsyncClient(base_url=base, headers=headers, timeout=10.0)

    async def embed(self, text: str) -> list[float]:
        resp = await self._client.post("embeddings", json={"model": self.model, "input": text})
        resp.raise_for_status()
        vec = resp.json()["data"][0]["embedding"]
        if len(vec) != self.dim:
            raise RuntimeError(
                f"embedding model returned {len(vec)} dimensions but GK_EMBED_DIM={self.dim}; "
                "set GK_EMBED_DIM to match and re-run the migration on an empty database"
            )
        return vec

    async def aclose(self) -> None:
        await self._client.aclose()


class BedrockTitanEmbedder:
    def __init__(self, model_id: str, region: str, dim: int = 256):
        import boto3

        self.dim = dim
        self.model_id = model_id
        self._client = boto3.client("bedrock-runtime", region_name=region)

    async def embed(self, text: str) -> list[float]:
        body = json.dumps({"inputText": text[:20000], "dimensions": self.dim, "normalize": True})

        def call() -> list[float]:
            resp = self._client.invoke_model(modelId=self.model_id, body=body)
            return json.loads(resp["body"].read())["embedding"]

        return await asyncio.to_thread(call)

    async def aclose(self) -> None:
        return None


def build_embedder(settings) -> Embedder:
    if settings.embedder == "hash":
        return HashingEmbedder(settings.embed_dim)
    if settings.embedder == "openai":
        if not (settings.embed_base_url and settings.embed_model):
            raise ValueError("GK_EMBEDDER=openai needs GK_EMBED_BASE_URL and GK_EMBED_MODEL")
        return OpenAIEmbedder(settings.embed_base_url, settings.embed_model, settings.embed_api_key, settings.embed_dim)
    model = settings.embed_model or "amazon.titan-embed-text-v2:0"
    return BedrockTitanEmbedder(model, settings.aws_region, settings.embed_dim)

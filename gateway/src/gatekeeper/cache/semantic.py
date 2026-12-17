"""Tenant-scoped semantic cache on Postgres + pgvector.

A request is a cache candidate when sampling is (nearly) deterministic. Two requests match when
  1. they belong to the same tenant (enforced by RLS *and* an explicit predicate),
  2. their `context_hash` is equal - same system prompt, same earlier turns, same model alias,
     same max_tokens/temperature bucket - and
  3. the embeddings of the latest user message have cosine similarity >= threshold.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ..db import Database
from .embedder import Embedder


@dataclass
class CacheKey:
    context_hash: str
    query_text: str
    embedding: list[float] | None = None
    excerpt: str = ""


@dataclass
class CacheHit:
    id: str
    content: str
    finish_reason: str
    similarity: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    model_used: str


def vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def make_key(messages: list[dict], requested_model: str, temperature: float | None, max_tokens: int | None) -> CacheKey:
    """Split the conversation into 'context' (hashed exactly) and the latest user turn (embedded)."""
    last_user = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=len(messages) - 1)
    context = [(m["role"], m["content"]) for i, m in enumerate(messages) if i != last_user]
    material = json.dumps(
        {"ctx": context, "model": requested_model, "t": round(temperature or 0.0, 1), "max": max_tokens},
        sort_keys=True, ensure_ascii=False,
    )
    query = str(messages[last_user]["content"]) if messages else ""
    return CacheKey(hashlib.sha256(material.encode()).hexdigest(), query, excerpt=query[:200])


@dataclass
class SemanticCache:
    db: Database
    embedder: Embedder
    threshold: float = 0.90
    ttl_s: int = 86400
    _touch_sql: str = field(default="UPDATE semantic_cache SET hits = hits + 1, last_hit_at = now() WHERE id = $1", repr=False)

    async def lookup(self, tenant_id: str, key: CacheKey) -> tuple[CacheHit | None, float | None]:
        """Returns (hit, best_similarity). The embedding is memoised on the key for the later store()."""
        key.embedding = await self.embedder.embed(key.query_text)
        vec = vector_literal(key.embedding)
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """
                SELECT id, response, prompt_tokens, completion_tokens, cost_usd, model_used,
                       1 - (embedding <=> $2::vector) AS similarity
                FROM semantic_cache
                WHERE tenant_id = $1 AND context_hash = $3 AND expires_at > now()
                ORDER BY embedding <=> $2::vector
                LIMIT 1
                """,
                tenant_id, vec, key.context_hash,
            )
        if row is None:
            return None, None
        similarity = float(row["similarity"])
        if similarity < self.threshold:
            return None, similarity
        resp = row["response"]
        return CacheHit(
            id=str(row["id"]), content=resp["content"], finish_reason=resp.get("finish_reason", "stop"),
            similarity=similarity, prompt_tokens=row["prompt_tokens"], completion_tokens=row["completion_tokens"],
            cost_usd=float(row["cost_usd"]), model_used=row["model_used"] or "cache",
        ), similarity

    async def touch(self, tenant_id: str, entry_id: str) -> None:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(self._touch_sql, entry_id)

    async def store(
        self, tenant_id: str, key: CacheKey, content: str, finish_reason: str,
        prompt_tokens: int, completion_tokens: int, cost_usd: float, model_used: str,
    ) -> None:
        if key.embedding is None:
            key.embedding = await self.embedder.embed(key.query_text)
        expires = datetime.now(UTC) + timedelta(seconds=self.ttl_s)
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """
                INSERT INTO semantic_cache
                  (tenant_id, context_hash, embedding, prompt_excerpt, response, prompt_tokens,
                   completion_tokens, cost_usd, model_used, expires_at)
                VALUES ($1, $2, $3::vector, $4, $5, $6, $7, $8, $9, $10)
                """,
                tenant_id, key.context_hash, vector_literal(key.embedding), key.excerpt,
                {"content": content, "finish_reason": finish_reason},
                prompt_tokens, completion_tokens, cost_usd, model_used, expires,
            )

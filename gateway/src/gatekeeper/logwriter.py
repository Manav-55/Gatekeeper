"""Asynchronous request-log writer.

Request handlers only enqueue a record; this task batches inserts so logging adds no database
latency to the request path. If the queue is full the record is dropped (and counted) rather than
slowing requests down.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict

from .db import Database

log = logging.getLogger("gatekeeper.logwriter")

REQUEST_COLUMNS = [
    "id", "tenant_id", "trace_id", "key_id", "model_requested", "model_used", "provider", "route_reason",
    "task_type", "stream", "status", "http_status", "cache_hit", "cache_similarity", "prompt_tokens",
    "completion_tokens", "cost_usd", "cost_saved_usd", "latency_ms", "upstream_ms", "gateway_overhead_ms",
    "fallback_from", "attempts", "timeline", "prompt_name", "prompt_version", "guardrail_flags", "error",
]
REQUEST_SQL = (
    f"INSERT INTO request_logs ({', '.join(REQUEST_COLUMNS)}) "
    f"VALUES ({', '.join(f'${i + 1}' for i in range(len(REQUEST_COLUMNS)))}) ON CONFLICT (id) DO NOTHING"
)
GUARDRAIL_SQL = "INSERT INTO guardrail_events (tenant_id, request_id, kind, action, detail) VALUES ($1, $2, $3, $4, $5)"

DEFAULTS = {
    "key_id": None, "model_requested": None, "model_used": None, "provider": None, "route_reason": None,
    "task_type": None, "stream": False, "http_status": None, "cache_hit": False, "cache_similarity": None,
    "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0, "cost_saved_usd": 0.0, "latency_ms": None,
    "upstream_ms": None, "gateway_overhead_ms": None, "fallback_from": None, "attempts": None,
    "timeline": None, "prompt_name": None, "prompt_version": None, "guardrail_flags": None, "error": None,
    "trace_id": None,
}


class LogWriter:
    def __init__(self, db: Database, queue_size: int = 20000, flush_interval: float = 0.5, batch_size: int = 200):
        self.db = db
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
        self.flush_interval = flush_interval
        self.batch_size = batch_size
        self.dropped = 0
        self._task: asyncio.Task | None = None
        self._stopping = False

    def submit_request(self, record: dict) -> None:
        self._put(("request", record))

    def submit_guardrail(self, event: dict) -> None:
        self._put(("guardrail", event))

    def _put(self, item: tuple[str, dict]) -> None:
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            self.dropped += 1

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="logwriter")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            await self._task

    async def _run(self) -> None:
        while True:
            batch: list[tuple[str, dict]] = []
            try:
                batch.append(await asyncio.wait_for(self.queue.get(), timeout=self.flush_interval))
            except TimeoutError:
                if self._stopping and self.queue.empty():
                    return
                continue
            while len(batch) < self.batch_size and not self.queue.empty():
                batch.append(self.queue.get_nowait())
            try:
                await self._flush(batch)
            except Exception:
                log.exception("failed to write %d log rows", len(batch))

    async def _flush(self, batch: list[tuple[str, dict]]) -> None:
        requests: dict[str, list[tuple]] = defaultdict(list)
        events: dict[str, list[tuple]] = defaultdict(list)
        for kind, rec in batch:
            if kind == "request":
                row = {**DEFAULTS, **rec}
                requests[row["tenant_id"]].append(tuple(row[c] for c in REQUEST_COLUMNS))
            else:
                events[rec["tenant_id"]].append(
                    (rec["tenant_id"], rec.get("request_id"), rec["kind"], rec["action"], rec.get("detail", {}))
                )
        for tenant_id, rows in requests.items():
            async with self.db.tenant(tenant_id) as conn:
                await conn.executemany(REQUEST_SQL, rows)
        for tenant_id, rows in events.items():
            async with self.db.tenant(tenant_id) as conn:
                await conn.executemany(GUARDRAIL_SQL, rows)

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

import redis.asyncio as aioredis

from .auth import AuthService
from .budget import BudgetTracker
from .cache import Embedder, SemanticCache
from .config import Settings
from .db import Database
from .logwriter import LogWriter
from .models_catalog import ModelSpec
from .prompts import PromptService
from .providers import ProviderRegistry
from .ratelimit import RateLimiter
from .router import Router

log = logging.getLogger("gatekeeper")


@dataclass
class AppContext:
    settings: Settings
    db: Database
    redis: aioredis.Redis
    catalog: dict[str, ModelSpec]
    router: Router
    providers: ProviderRegistry
    auth: AuthService
    limiter: RateLimiter
    budget: BudgetTracker
    cache: SemanticCache
    embedder: Embedder
    prompts: PromptService
    logwriter: LogWriter
    _tasks: set[asyncio.Task] = field(default_factory=set, repr=False)

    def spawn(self, coro: Coroutine[Any, Any, Any], name: str = "bg") -> None:
        """Fire-and-forget background work (metering, cache writes) that must not delay the response."""
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)

        def done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                log.warning("background task %s failed: %r", name, t.exception())

        task.add_done_callback(done)

    async def drain(self, timeout: float = 5.0) -> None:
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=timeout)

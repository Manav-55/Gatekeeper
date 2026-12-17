"""Model routing: task classification, per-model circuit breakers, latency stats, candidate ranking."""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .errors import GatewayError
from .models_catalog import ModelSpec

# ---------------------------------------------------------------------------- task profile

CODE_RE = re.compile(r"```|\bdef \w+\(|\bfunction\s+\w+\s*\(|\bclass \w+|\bSELECT\b.+\bFROM\b|#include|\bimport \w+", re.I | re.S)
REASON_RE = re.compile(
    r"step[- ]by[- ]step|\bprove\b|\bderive\b|analy[sz]e|trade-?offs?|compare and contrast|explain why|\bwhy does\b", re.I
)
TASK_KINDS = ("simple", "code", "reasoning", "long_context")
MIN_QUALITY = {"simple": 1, "code": 3, "reasoning": 4, "long_context": 2}


@dataclass(frozen=True)
class TaskProfile:
    kind: str
    est_prompt_tokens: int
    est_completion_tokens: int
    min_quality: int

    @property
    def required_context(self) -> int:
        return self.est_prompt_tokens + self.est_completion_tokens


def classify_task(messages: list[dict], max_tokens: int | None, hint: str | None = None) -> TaskProfile:
    """Cheap heuristic classifier. Overridable per request with `x-gatekeeper-task`."""
    text = "\n".join(str(m.get("content", "")) for m in messages)
    est_prompt = max(1, len(text) // 4)
    if hint in TASK_KINDS:
        kind = hint
    elif est_prompt > 12000:
        kind = "long_context"
    elif CODE_RE.search(text):
        kind = "code"
    elif REASON_RE.search(text):
        kind = "reasoning"
    else:
        kind = "simple"
    return TaskProfile(kind, est_prompt, max_tokens or 256, MIN_QUALITY[kind])


# ---------------------------------------------------------------------------- health tracking


class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (cooldown) -> half_open -> probe -> closed|open."""

    def __init__(self, threshold: int, cooldown_s: float, clock: Callable[[], float] = time.monotonic):
        self.threshold = threshold
        self.cooldown_s = cooldown_s
        self.clock = clock
        self.state = "closed"
        self.failures = 0
        self.opened_at = 0.0
        self.probe_started = 0.0

    def is_available(self) -> bool:
        """Non-mutating check used when ranking candidates."""
        if self.state == "closed":
            return True
        now = self.clock()
        if self.state == "open":
            return now - self.opened_at >= self.cooldown_s
        return now - self.probe_started >= self.cooldown_s   # half_open with a lost probe

    def allow(self) -> bool:
        """Called right before an attempt. In half-open state only one probe is let through."""
        if self.state == "closed":
            return True
        now = self.clock()
        if self.state == "open":
            if now - self.opened_at >= self.cooldown_s:
                self.state = "half_open"
                self.probe_started = now
                return True
            return False
        if now - self.probe_started >= self.cooldown_s:
            self.probe_started = now
            return True
        return False

    def success(self) -> None:
        self.failures = 0
        self.state = "closed"

    def failure(self) -> None:
        self.failures += 1
        if self.state == "half_open" or self.failures >= self.threshold:
            self.state = "open"
            self.opened_at = self.clock()


@dataclass
class ModelStats:
    ewma_ms: float | None = None
    ok: int = 0
    errors: int = 0
    last_error: str | None = None
    alpha: float = 0.2

    def record_ok(self, latency_ms: float) -> None:
        self.ok += 1
        self.ewma_ms = latency_ms if self.ewma_ms is None else self.alpha * latency_ms + (1 - self.alpha) * self.ewma_ms

    def record_error(self, message: str) -> None:
        self.errors += 1
        self.last_error = message[:200]


# ---------------------------------------------------------------------------- ranking

# (cost, latency, quality) weights per tenant routing policy. Quality only matters directly in
# the `quality` policy; in the others it acts through the per-task minimum-quality penalty.
WEIGHTS = {
    "cost": (0.85, 0.15, 0.0),
    "latency": (0.15, 0.85, 0.0),
    "balanced": (0.60, 0.40, 0.0),
    "quality": (0.10, 0.10, 0.80),
}
QUALITY_GAP_PENALTY = 0.75


@dataclass
class Candidate:
    spec: ModelSpec
    reason: str
    rank: int = 0     # position before health reordering; rank 0 is the intended primary


def intended_primary(candidates: list[Candidate]) -> str:
    """The model the request *should* have gone to, even if its breaker has pushed it down the list."""
    return min(candidates, key=lambda c: c.rank).spec.id


@dataclass
class Router:
    catalog: dict[str, ModelSpec]
    breaker_threshold: int = 3
    breaker_cooldown_s: float = 15.0
    prior_latency_ms: float = 500.0
    breakers: dict[str, CircuitBreaker] = field(default_factory=dict)
    stats: dict[str, ModelStats] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for model_id in self.catalog:
            self.breakers[model_id] = CircuitBreaker(self.breaker_threshold, self.breaker_cooldown_s)
            self.stats[model_id] = ModelStats()

    # ---- health reporting (called by the failover layer)
    def record_success(self, model_id: str, latency_ms: float) -> None:
        self.breakers[model_id].success()
        self.stats[model_id].record_ok(latency_ms)

    def record_failure(self, model_id: str, message: str) -> None:
        self.breakers[model_id].failure()
        self.stats[model_id].record_error(message)

    # ---- planning
    def _score(self, spec: ModelSpec, task: TaskProfile, policy: str, max_cost: float, max_lat: float) -> float:
        wc, wl, wq = WEIGHTS.get(policy, WEIGHTS["balanced"])
        cost = spec.cost(task.est_prompt_tokens, task.est_completion_tokens)
        lat = self.stats[spec.id].ewma_ms or self.prior_latency_ms
        gap = max(0, task.min_quality - spec.quality)
        return (
            wc * (cost / max_cost if max_cost else 0.0)
            + wl * (lat / max_lat if max_lat else 0.0)
            + wq * (5 - spec.quality) / 4
            + QUALITY_GAP_PENALTY * gap
        )

    def plan(
        self,
        requested: str,
        policy: str,
        task: TaskProfile,
        allowed: tuple[str, ...] | None = None,
        allow_fallback: bool = True,
    ) -> list[Candidate]:
        pool = [s for s in self.catalog.values() if allowed is None or s.id in allowed]

        if requested != "auto":
            if requested not in self.catalog:
                raise GatewayError(404, "model_not_found", f"The model '{requested}' does not exist", "invalid_request_error")
            if allowed is not None and requested not in allowed:
                raise GatewayError(403, "model_not_allowed", f"This tenant may not use '{requested}'", "permission_error")

        fits = [s for s in pool if s.context_window >= task.required_context]
        if not fits:
            raise GatewayError(
                400, "context_length_exceeded",
                f"Request needs ~{task.required_context} tokens of context; no allowed model is large enough",
            )
        if requested != "auto" and self.catalog[requested] not in fits:
            raise GatewayError(
                400, "context_length_exceeded",
                f"'{requested}' has a {self.catalog[requested].context_window}-token window; request needs ~{task.required_context}",
            )

        max_cost = max(s.cost(task.est_prompt_tokens, task.est_completion_tokens) for s in fits)
        max_lat = max((self.stats[s.id].ewma_ms or self.prior_latency_ms) for s in fits)
        ranked = sorted(fits, key=lambda s: (self._score(s, task, policy, max_cost, max_lat), s.id))

        if requested == "auto":
            ordered = [Candidate(s, f"auto policy={policy} task={task.kind}") for s in ranked]
        else:
            first = self.catalog[requested]
            ordered = [Candidate(first, "explicit")] + [Candidate(s, "fallback") for s in ranked if s.id != requested]
        if not allow_fallback:
            ordered = ordered[:1]
        for rank, cand in enumerate(ordered):
            cand.rank = rank

        # models whose breaker is open go last; they are still tried if nothing else is left
        healthy = [c for c in ordered if self.breakers[c.spec.id].is_available()]
        unhealthy = [c for c in ordered if not self.breakers[c.spec.id].is_available()]
        return healthy + unhealthy

    def snapshot(self) -> list[dict]:
        """For the admin API / dashboard."""
        rows = []
        for spec in self.catalog.values():
            b, st = self.breakers[spec.id], self.stats[spec.id]
            rows.append({
                "id": spec.id, "provider": spec.provider, "tier": spec.tier, "quality": spec.quality,
                "context_window": spec.context_window,
                "price_in_per_mtok": spec.price_in_per_mtok, "price_out_per_mtok": spec.price_out_per_mtok,
                "breaker": b.state, "consecutive_failures": b.failures,
                "ewma_latency_ms": round(st.ewma_ms, 1) if st.ewma_ms else None,
                "ok": st.ok, "errors": st.errors, "last_error": st.last_error,
            })
        return rows

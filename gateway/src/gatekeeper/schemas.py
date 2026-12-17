from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: Literal["system", "user", "assistant"]
    content: str

    @field_validator("content", mode="before")
    @classmethod
    def flatten_content(cls, v: Any) -> str:
        """Accept OpenAI's content-parts array as long as every part is text."""
        if isinstance(v, str):
            return v
        if isinstance(v, list):
            parts = []
            for part in v:
                if isinstance(part, dict) and part.get("type") == "text":
                    parts.append(str(part.get("text", "")))
                else:
                    raise ValueError("only text content parts are supported")
            return "\n".join(parts)
        raise ValueError("content must be a string or a list of text parts")


class PromptRef(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    version: int | None = Field(default=None, ge=1)
    variables: dict[str, str] = Field(default_factory=dict)


class GatekeeperExt(BaseModel):
    """Gatekeeper-specific request options, sent as the `gatekeeper` field (OpenAI SDK: extra_body)."""

    prompt: PromptRef | None = None
    cache: Literal["auto", "bypass"] = "auto"
    task: Literal["simple", "code", "reasoning", "long_context"] | None = None
    fallback: bool = True


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = "auto"
    messages: list[ChatMessage] = Field(default_factory=list)
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_tokens: int | None = Field(default=None, ge=1, le=64000)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=64000)
    stop: str | list[str] | None = None
    n: int = 1
    gatekeeper: GatekeeperExt | None = None

    def unsupported_fields(self) -> list[str]:
        """Request fields that are accepted by OpenAI but not (yet) by Gatekeeper."""
        extra = self.model_extra or {}
        return [k for k in ("tools", "tool_choice", "functions", "function_call") if extra.get(k)]

    def effective_max_tokens(self) -> int | None:
        return self.max_tokens if self.max_tokens is not None else self.max_completion_tokens

    def stop_list(self) -> list[str] | None:
        if self.stop is None:
            return None
        return [self.stop] if isinstance(self.stop, str) else self.stop

    def include_usage(self) -> bool:
        opts = (self.model_extra or {}).get("stream_options") or {}
        return bool(opts.get("include_usage"))


# ----------------------------------------------------------------------------- admin inputs

RoutingPolicy = Literal["cost", "latency", "quality", "balanced"]
PiiMode = Literal["off", "redact", "block"]
InjectionMode = Literal["off", "flag", "block"]


class TenantCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,38}$")
    name: str = Field(min_length=1, max_length=100)
    rpm_limit: int = Field(default=60, ge=1, le=100000)
    monthly_budget_usd: float | None = Field(default=None, ge=0)
    routing_policy: RoutingPolicy = "balanced"
    allowed_models: list[str] | None = None
    cache_enabled: bool = True
    pii_mode: PiiMode = "redact"
    injection_mode: InjectionMode = "flag"


class TenantPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    status: Literal["active", "suspended"] | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=100000)
    monthly_budget_usd: float | None = Field(default=None, ge=0)
    routing_policy: RoutingPolicy | None = None
    allowed_models: list[str] | None = None
    cache_enabled: bool | None = None
    pii_mode: PiiMode | None = None
    injection_mode: InjectionMode | None = None


class KeyCreate(BaseModel):
    label: str | None = Field(default=None, max_length=100)


class PromptPublish(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    system: str = ""
    user: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    model_hint: str | None = None
    note: str | None = None
    activate: bool = True

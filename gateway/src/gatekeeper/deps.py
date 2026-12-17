from __future__ import annotations

import hmac

from fastapi import Depends, Request

from .auth import Tenant
from .context import AppContext
from .errors import GatewayError
from .tracing import RequestTrace


async def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


async def start_trace(request: Request) -> RequestTrace:
    trace = RequestTrace()
    request.state.trace = trace
    return trace


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key", "").strip()


async def authenticate(
    request: Request,
    trace: RequestTrace = Depends(start_trace),
    ctx: AppContext = Depends(get_ctx),
) -> Tenant:
    token = _bearer(request)
    with trace.span("auth") as sp:
        tenant = await ctx.auth.authenticate(token) if token else None
        sp.set(**{"gatekeeper.tenant": tenant.slug if tenant else None, "gatekeeper.authenticated": tenant is not None})
    if tenant is None:
        raise GatewayError(
            401, "invalid_api_key", "Missing or invalid API key. Send 'Authorization: Bearer <key>'.", "authentication_error",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return tenant


async def require_admin(request: Request, ctx: AppContext = Depends(get_ctx)) -> None:
    token = _bearer(request)
    expected = ctx.settings.admin_token
    if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
        raise GatewayError(401, "invalid_admin_token", "Missing or invalid admin token", "authentication_error")

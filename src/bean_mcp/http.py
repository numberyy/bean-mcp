# SPDX-License-Identifier: GPL-2.0-or-later
"""HTTP mode: the same server behind one endpoint, with a token for each caller.

The SDK's own auth setting needs an OAuth server, which this mode has not, so
the SDK's bearer middleware is put around its app here.
"""

import contextlib
import datetime
import json
import math
import sys
import time
from typing import Any

import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import (
    AuthContextMiddleware,
    get_access_token,
)
from mcp.server.auth.middleware.bearer_auth import (
    BearerAuthBackend,
    RequireAuthMiddleware,
)
from mcp.server.auth.provider import AccessToken
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from bean_mcp.settings import Settings
from bean_mcp.tokens import Callers

LOOPBACK = ("127.0.0.1", "localhost", "[::1]")


class _Verifier:
    """The SDK's token check, on the callers from the token file."""

    def __init__(self, callers: Callers) -> None:
        self._callers = callers

    async def verify_token(self, token: str) -> AccessToken | None:
        name = self._callers.find(token)
        if name is None:
            _log("refused a request with an unknown token")
            return None
        return AccessToken(token="", client_id=name, scopes=[])


def _log(text: str) -> None:
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    print(f"{now} {text}", file=sys.stderr, flush=True)


async def log_calls(
    ctx: ServerRequestContext[Any, Any], call_next: CallNext
) -> HandlerResult:
    """SDK middleware: who used which tool or resource, never with what.

    The client can send any text as the name of a tool, so it is quoted and cut.
    """
    key = {"tools/call": "name", "resources/read": "uri"}.get(ctx.method)
    if key is None:
        return await call_next(ctx)
    access = get_access_token()
    started = time.monotonic()
    outcome, size = "error", 0
    try:
        result = await call_next(ctx)
        size = len(json.dumps(result))
        if not (isinstance(result, dict) and result.get("isError")):
            outcome = "ok"
        return result
    finally:
        _log(
            f"{access.client_id if access else '-'} {ctx.method} "
            f"{str((ctx.params or {}).get(key))[:64]!r} {outcome} "
            f"{time.monotonic() - started:.2f} s {size} characters"
        )


async def _health(_: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def build_app(server: MCPServer, callers: Callers, hosts: list[str]) -> Starlette:
    """POST /mcp for callers with a token, and GET /health for everyone.

    Only POST: for a GET the SDK opens an event stream that never ends, and this
    server has nothing to send on it. No browser origin is allowed.
    """
    inner = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[h for host in hosts for h in (host, f"{host}:*")]
        ),
    )
    guarded = AuthenticationMiddleware(
        AuthContextMiddleware(RequireAuthMiddleware(inner, required_scopes=[])),
        backend=BearerAuthBackend(_Verifier(callers)),
    )
    app = Starlette(
        routes=[
            Route("/mcp", guarded, methods=["POST"]),
            Route("/health", _health, methods=["GET"]),
        ],
        lifespan=lambda _: server.session_manager.run(),
    )
    app.router.redirect_slashes = False
    return app


def run(server: MCPServer, settings: Settings) -> None:
    """Serve until a stop signal; a stop waits for the calls that still run.

    It waits no longer than a query can take, so a client that never finishes its
    request cannot block it.
    """
    assert settings.http is not None and settings.callers is not None
    host, port = settings.http
    config = uvicorn.Config(
        build_app(server, settings.callers, settings.allowed_hosts or list(LOOPBACK)),
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=math.ceil(settings.query_timeout) + 1,
        server_header=False,
    )
    bound = config.bind_socket()
    shown = f"[{host}]" if ":" in host else host
    _log(
        f"bean-mcp listens on http://{shown}:{bound.getsockname()[1]}/mcp "
        f"for {settings.callers}"
    )
    with contextlib.suppress(KeyboardInterrupt):
        uvicorn.Server(config).run(sockets=[bound])

from __future__ import annotations

import ipaddress
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, AsyncIterator, Awaitable, Callable

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from pimpmyrice.config_paths import SERVER_PID_FILE
from pimpmyrice.daemon.api import build_v1_router
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.daemon_control import remove_address, write_address
from pimpmyrice.logger import request_id
from pimpmyrice.utils import Lock

if TYPE_CHECKING:
    from pimpmyrice.daemon.tray import TrayIcon


# Origins of the Tauri app (desktop and Android) and its Vite dev server.
ALLOWED_ORIGINS = [
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "http://localhost:1420",
]

_BODY_METHODS = {"POST", "PUT", "PATCH"}


def _is_allowed_host(host: str) -> bool:
    """Accept "localhost" and IP addresses, with or without a port.

    A DNS rebinding attack reaches the daemon under the attacker's domain
    name, and browsers send no Origin on its same-origin GETs, so only the
    Host header gives it away. Clients on the LAN connect by IP address.
    """
    if host.startswith("["):
        hostname = host[1 : host.find("]")]
    elif host.count(":") == 1:
        hostname = host.split(":")[0]
    else:
        hostname = host
    if hostname.lower() == "localhost":
        return True
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return True


class RequestGuardMiddleware:
    """Block cross-site requests before they reach a route.

    Browsers do not apply CORS to websockets, and CORS alone does not stop a
    page from sending a simple POST, so requests carrying an unknown Origin
    are rejected here. Requests without Origin (the pimp CLI, curl) pass.
    The Host must be localhost or an IP address, which stops DNS rebinding.
    Bodies must be JSON so that a form or text/plain post cannot reach a route.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        origin = headers.get("origin")
        host = headers.get("host")
        if (origin is not None and origin not in ALLOWED_ORIGINS) or (
            host is not None and not _is_allowed_host(host)
        ):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await PlainTextResponse("Forbidden origin", status_code=403)(
                    scope, receive, send
                )
            return

        if scope["type"] == "http" and scope["method"] in _BODY_METHODS:
            has_body = (
                int(headers.get("content-length") or 0) > 0
                or "transfer-encoding" in headers
            )
            media_type = headers.get("content-type", "").split(";")[0].strip()
            if has_body and media_type.lower() != "application/json":
                await PlainTextResponse(
                    "Content-Type must be application/json", status_code=415
                )(scope, receive, send)
                return

        await self._app(scope, receive, send)


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        token = request_id.set(f"request-{id(request)}")
        try:
            return await call_next(request)
        finally:
            request_id.reset(token)


def _route_id(route: APIRoute) -> str:
    return route.name


def create_app(ctx: DaemonContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await ctx.start()
        try:
            yield
        finally:
            await ctx.stop()

    app = FastAPI(generate_unique_id_function=_route_id, lifespan=lifespan)
    app.include_router(build_v1_router(ctx), prefix="/v1")
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Added last so it runs first.
    app.add_middleware(RequestGuardMiddleware)
    return app


async def run_server(
    host: str = "127.0.0.1", port: int = 5000, tray: TrayIcon | None = None
) -> None:
    ctx = DaemonContext(tray=tray)
    app = create_app(ctx)

    # without a timeout, an open websocket would hold up `pimp daemon stop`
    config = uvicorn.Config(app, host=host, port=port, timeout_graceful_shutdown=5)
    server = uvicorn.Server(config)

    with Lock(SERVER_PID_FILE):
        # Bind before writing the address, so that `pimp daemon start` cannot
        # take another program on the port for this daemon. uvicorn exits
        # here when the port is in use.
        sock = config.bind_socket()
        write_address(host, port, tray is not None)
        try:
            await server.serve(sockets=[sock])
        finally:
            remove_address()

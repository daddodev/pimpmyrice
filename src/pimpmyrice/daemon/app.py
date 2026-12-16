from __future__ import annotations

import ipaddress
import logging
import socket
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, AsyncIterator, Callable

import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import PlainTextResponse
from starlette.routing import Mount
from starlette.types import ASGIApp, Receive, Scope, Send

from pimpmyrice.config_paths import SERVER_PID_FILE
from pimpmyrice.daemon.api import build_routes, http_error
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.daemon.uploads import ZIP_TYPE
from pimpmyrice.daemon_control import load_token, remove_address, write_address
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
UPLOADS_ROUTE = "/v1/uploads"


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

    CORS alone does not stop a page from sending a simple POST, so requests
    carrying an unknown Origin are rejected here. Requests without Origin
    (the pimp CLI, curl) pass. The Host must be localhost or an IP address,
    which stops DNS rebinding. Bodies must be JSON, or an image or a .zip
    on the uploads route, so that a form or text/plain post cannot reach a
    route.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        origin = headers.get("origin")
        host = headers.get("host")
        if (origin is not None and origin not in ALLOWED_ORIGINS) or (
            host is not None and not _is_allowed_host(host)
        ):
            await PlainTextResponse("Forbidden origin", status_code=403)(
                scope, receive, send
            )
            return

        if scope["method"] in _BODY_METHODS:
            has_body = (
                int(headers.get("content-length") or 0) > 0
                or "transfer-encoding" in headers
            )
            media_type = headers.get("content-type", "").split(";")[0].strip().lower()
            if scope["path"] == UPLOADS_ROUTE:
                allowed = media_type.startswith("image/") or media_type == ZIP_TYPE
                expected = f"an image/* type or {ZIP_TYPE}"
            else:
                allowed = media_type == "application/json"
                expected = "application/json"
            if has_body and not allowed:
                await PlainTextResponse(
                    f"Content-Type must be {expected}", status_code=415
                )(scope, receive, send)
                return

        await self._app(scope, receive, send)


class _NoQueryString(logging.Filter):
    """Drop query strings from the access log: `?token=` carries the token."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) > 2 and isinstance(args[2], str):
            record.args = (*args[:2], args[2].split("?", 1)[0], *args[3:])
        return True


class _Server(uvicorn.Server):
    """
    Ends the event streams as it shuts down. uvicorn waits for open
    responses first, so a client following events would hold up
    `pimp daemon stop` for the whole graceful timeout.
    """

    def __init__(self, config: uvicorn.Config, on_shutdown: Callable[[], None]):
        super().__init__(config)
        self._on_shutdown = on_shutdown

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._on_shutdown()
        await super().shutdown(sockets=sockets)


def create_app(
    ctx: DaemonContext,
    token: str,
    shutdown: Callable[[], None],
    watch: bool = True,
) -> Starlette:
    """
    The daemon's ASGI app.

    Args:
        ctx (DaemonContext): The daemon.
        token (str): The token each request must carry.
        shutdown (Callable[[], None]): Makes the server exit as it does on
            SIGTERM, for `POST /v1/shutdown`.
        watch (bool): Whether to watch the config directory.

    Returns:
        Starlette: The app. Its lifespan starts and stops `ctx`.
    """

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        await ctx.start(watch=watch)
        try:
            yield
        finally:
            await ctx.stop()

    return Starlette(
        routes=[Mount("/v1", routes=build_routes(ctx, token, shutdown))],
        middleware=[
            # first, so it runs before CORS answers a preflight
            Middleware(RequestGuardMiddleware),
            Middleware(
                CORSMiddleware,
                allow_origins=ALLOWED_ORIGINS,
                allow_credentials=True,
                allow_methods=["*"],
                allow_headers=["*"],
            ),
        ],
        exception_handlers={HTTPException: http_error},
        lifespan=lifespan,
    )


async def run_server(
    host: str = "127.0.0.1", port: int = 5123, tray: TrayIcon | None = None
) -> None:
    ctx = DaemonContext(tray=tray)

    def shutdown() -> None:
        # what uvicorn's SIGTERM handler does, minus the signal it raises
        # again once it stopped; the tray's "Stop server" calls it too
        server.should_exit = True

    with Lock(SERVER_PID_FILE):
        # only the daemon that holds the lock makes the token, so a second
        # start cannot replace the one the running daemon checks
        app = create_app(ctx, load_token(), shutdown)
        # without a timeout, a running command would hold up `pimp daemon stop`
        config = uvicorn.Config(app, host=host, port=port, timeout_graceful_shutdown=5)
        logging.getLogger("uvicorn.access").addFilter(_NoQueryString())
        server = _Server(config, ctx.events.close)
        if tray is not None:
            tray.on_stop = shutdown

        # Bind before writing the address, so that `pimp daemon start` cannot
        # take another program on the port for this daemon. uvicorn exits
        # here when the port is in use.
        sock = config.bind_socket()
        write_address(host, port)
        try:
            await server.serve(sockets=[sock])
        finally:
            remove_address()

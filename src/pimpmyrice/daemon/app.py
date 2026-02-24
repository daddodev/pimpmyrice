from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Awaitable, Callable

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from pimpmyrice.config_paths import SERVER_PID_FILE
from pimpmyrice.logger import request_id
from pimpmyrice.utils import Lock
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from pimpmyrice_daemon.api import build_v1_router
from pimpmyrice_daemon.context import DaemonContext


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
    async def lifespan(_: FastAPI):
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
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return app


async def run_server(host: str = "127.0.0.1", port: int = 5000) -> None:
    ctx = DaemonContext()
    app = create_app(ctx)

    config = uvicorn.Config(app, host=host, port=port)
    server = uvicorn.Server(config)

    with Lock(SERVER_PID_FILE):
        await server.serve()

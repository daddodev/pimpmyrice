"""
The `/v1` routes. Each checks the token. `pimp` and the app send commands
to `/v1/command`; the other routes serve what a command cannot: the event
stream, the recent commands, wallpapers and uploads for `<img src>`, image
uploads, the .zip files that `theme share` and `theme export zip` build, and
the shutdown that `pimp daemon stop` sends on Windows.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
from importlib.metadata import version
from typing import AsyncIterator, Awaitable, Callable

from pydantic import BaseModel, Field, ValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Route

from pimpmyrice.archives import archive_file
from pimpmyrice.commands import Command, command_adapter
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.daemon.event_log import Activity
from pimpmyrice.daemon.uploads import (
    MAX_UPLOAD_BYTES,
    ZIP_TYPE,
    save_share_upload,
    save_upload,
    upload_path,
    with_upload_files,
)
from pimpmyrice.daemon_control import version_mismatch
from pimpmyrice.logger import ContextFilter, logrecord_to_dict
from pimpmyrice.protocol import (
    API_VERSIONS,
    UPLOAD_PREFIX,
    CommandEvent,
    CommandRequest,
    DaemonHello,
    ErrorEvent,
    Hello,
    LogEvent,
    encode,
)
from pimpmyrice.utils import get_thumbnail

log = logging.getLogger(__name__)

CORE_VERSION = version("pimpmyrice")

Endpoint = Callable[[Request], Awaitable[Response]]


class Upload(BaseModel):
    """What `POST /v1/uploads` returns: `gen` takes the image as `upload:<id>`."""

    id: str


class ApiError(BaseModel):
    """The body of an error response."""

    error: str
    # the API versions this daemon serves, only on a 404
    api: list[int] | None = Field(default=None, exclude_if=lambda v: v is None)


class CommandStream(logging.Handler):
    """
    A command's response: its log records, queue position, progress and
    result.

    The handler takes the records that carry its command's log key, from any
    thread, from creation until `end`: a command can finish before its
    response starts. None in the queue ends the stream, and only `end` puts
    it there, so no log message can end the stream early.
    """

    def __init__(self) -> None:
        super().__init__()
        self.log_key: str | None = None
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        self.addFilter(ContextFilter())
        logging.getLogger().addHandler(self)

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "request_id", None) == self.log_key:
            self.put(LogEvent(record=logrecord_to_dict(record)))

    def put(self, event: CommandEvent) -> None:
        self._put(encode(event))

    def end(self) -> None:
        logging.getLogger().removeHandler(self)
        self._put(None)

    def _put(self, item: bytes | None) -> None:
        try:
            # thread-safe, and keeps events in order ahead of the end marker
            self._loop.call_soon_threadsafe(self._queue.put_nowait, item)
        except RuntimeError:
            # the event loop closed; nobody reads the stream anymore
            pass

    async def events(self) -> AsyncIterator[bytes]:
        """The stream's bytes, until `end`. A command outlives its client."""
        while (item := await self._queue.get()) is not None:
            yield item


def _authorized(request: Request, token: str, allow_query: bool) -> bool:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    given = value if scheme.lower() == "bearer" else None
    if given is None and allow_query:
        given = request.query_params.get("token")
    return given is not None and hmac.compare_digest(given.encode(), token.encode())


def _guarded(endpoint: Endpoint, token: str, allow_query: bool = False) -> Endpoint:
    """
    Check the token first.

    `EventSource` and `<img src>` cannot set headers, so the event stream,
    the wallpapers and the uploads also take it as `?token=`.
    """

    async def guarded(request: Request) -> Response:
        if not _authorized(request, token, allow_query):
            return JSONResponse(
                ApiError(error="missing or wrong token").model_dump(),
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await endpoint(request)

    return guarded


def build_routes(
    ctx: DaemonContext, token: str, shutdown: Callable[[], None]
) -> list[Route]:
    """
    The routes under `/v1`.

    Args:
        ctx (DaemonContext): The daemon.
        token (str): The token each request must carry.
        shutdown (Callable[[], None]): Makes the daemon exit as it does on
            SIGTERM.

    Returns:
        list[Route]: The routes.
    """

    async def hello(_: Request) -> Response:
        answer = DaemonHello(
            version=CORE_VERSION, api=API_VERSIONS, idle=ctx.queue.idle
        )
        return JSONResponse(answer.model_dump())

    async def command(request: Request) -> Response:
        try:
            body = CommandRequest.model_validate_json(await request.body())
        except ValidationError as exc:
            raise HTTPException(422, f"invalid request: {exc}") from exc

        stream = CommandStream()
        stream.put(Hello(version=CORE_VERSION))
        parsed: Command | None = None
        if body.version is not None and body.version != CORE_VERSION:
            # a command from another core version could mean something else
            stream.put(ErrorEvent(message=version_mismatch(CORE_VERSION, body.version)))
        else:
            try:
                parsed = with_upload_files(
                    command_adapter.validate_python(body.command)
                )
            except ValidationError as exc:
                stream.put(ErrorEvent(message=f"invalid command: {exc}"))
            except Exception as exc:
                # an upload id that is malformed or gone
                stream.put(ErrorEvent(message=str(exc)))
        if parsed is None:
            stream.end()
        else:
            stream.log_key = ctx.submit(parsed, body.source, stream).log_key
        return StreamingResponse(stream.events(), media_type="application/x-ndjson")

    async def events(request: Request) -> Response:
        return StreamingResponse(
            ctx.events.follow(request.headers.get("last-event-id")),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    async def activity(_: Request) -> Response:
        return JSONResponse(Activity(commands=list(ctx.history)).model_dump())

    async def wallpaper(request: Request) -> Response:
        name = request.path_params["name"]
        theme = ctx.tm.themes.get(name)
        if theme is None:
            raise HTTPException(404, f'theme "{name}" not found')
        size = request.query_params.get("size", "full")
        if size not in ("thumb", "full"):
            raise HTTPException(400, 'size must be "thumb" or "full"')
        # the theme's wallpaper for a missing mode, or one without its own
        mode = theme.modes.get(request.query_params.get("mode", ""))
        path = (mode.wallpaper if mode and mode.wallpaper else theme.wallpaper).path
        try:
            if size == "thumb":
                path = await asyncio.to_thread(get_thumbnail, path)
            stat = await asyncio.to_thread(os.stat, path)
        except FileNotFoundError:
            raise HTTPException(404, f'wallpaper of theme "{name}" not found')

        # cached, but checked on each use: an edit keeps the URL
        response = FileResponse(
            path, stat_result=stat, headers={"Cache-Control": "no-cache"}
        )
        etags = request.headers.get("if-none-match", "")
        if response.headers["etag"] in (tag.strip() for tag in etags.split(",")):
            kept = ("etag", "last-modified", "cache-control")
            return Response(
                status_code=304, headers={k: response.headers[k] for k in kept}
            )
        return response

    async def upload(request: Request) -> Response:
        too_large = HTTPException(
            413, f"uploads are limited to {MAX_UPLOAD_BYTES} bytes"
        )
        try:
            if int(request.headers.get("content-length") or 0) > MAX_UPLOAD_BYTES:
                raise too_large
        except ValueError:
            raise HTTPException(400, "invalid Content-Length")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_UPLOAD_BYTES:
                raise too_large
        media_type = request.headers.get("content-type", "").split(";")[0]
        zipped = media_type.strip().lower() == ZIP_TYPE
        try:
            save = save_share_upload if zipped else save_upload
            upload_id = await asyncio.to_thread(save, bytes(data))
        except Exception as exc:
            log.debug("exception:", exc_info=exc)
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(Upload(id=upload_id).model_dump(), status_code=201)

    async def uploaded(request: Request) -> Response:
        try:
            image = UPLOAD_PREFIX + request.path_params["id"]
            path = await asyncio.to_thread(upload_path, image)
        except Exception as exc:
            raise HTTPException(404, str(exc)) from exc
        # an id names one image for good
        return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})

    async def archive(request: Request) -> Response:
        path = await asyncio.to_thread(archive_file, request.path_params["id"])
        if path is None:
            raise HTTPException(404, "archive not found")
        return FileResponse(path, media_type="application/zip", filename=path.name)

    async def stop(_: Request) -> Response:
        # Windows has no SIGTERM to send: os.kill there is TerminateProcess,
        # which leaves the module commands of a running apply behind
        log.info("stopping the daemon on request")
        shutdown()
        return Response(status_code=202)

    return [
        Route("/hello", _guarded(hello, token)),
        Route("/command", _guarded(command, token), methods=["POST"]),
        Route("/events", _guarded(events, token, allow_query=True)),
        Route("/activity", _guarded(activity, token)),
        Route(
            "/themes/{name}/wallpaper",
            _guarded(wallpaper, token, allow_query=True),
        ),
        Route("/uploads", _guarded(upload, token), methods=["POST"]),
        Route("/uploads/{id}", _guarded(uploaded, token, allow_query=True)),
        Route("/archives/{id}", _guarded(archive, token)),
        Route("/shutdown", _guarded(stop, token), methods=["POST"]),
    ]


async def http_error(_: Request, exc: Exception) -> Response:
    """
    Answer an HTTP error as JSON. A 404 lists the API versions, so a client
    of another `/vN` learns which ones this daemon serves.
    """
    assert isinstance(exc, HTTPException)
    body = ApiError(
        error=exc.detail, api=API_VERSIONS if exc.status_code == 404 else None
    )
    return JSONResponse(
        body.model_dump(), status_code=exc.status_code, headers=exc.headers
    )

from __future__ import annotations

import asyncio
import logging
from importlib.metadata import version
from pathlib import Path
from typing import Any, AsyncGenerator

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ValidationError

from pimpmyrice.commands import Command, command_adapter
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.logger import ContextFilter, logrecord_to_dict, request_id
from pimpmyrice.protocol import (
    ErrorEvent,
    Event,
    Hello,
    LogEvent,
    ProgressEvent,
    ResultEvent,
    encode,
)
from pimpmyrice.theme_utils import dump_style

log = logging.getLogger(__name__)

CORE_VERSION = version("pimpmyrice")


class CommandRequest(BaseModel):
    """A command from `pimp`, with the core version `pimp` runs.

    The command is validated only once the versions match, so a command
    that another version added gets the restart hint, not a 422.
    """

    version: str
    command: dict[str, Any]


class EventStream(logging.Handler):
    """Queue a command's events: its log records, progress and result.

    The handler takes the records logged in its request's context, from any
    thread. None in the queue ends the stream, and only `end` puts it there,
    so no log message can end the stream early.
    """

    def __init__(self, req_id: str) -> None:
        super().__init__()
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._request_id = req_id
        self._loop = asyncio.get_running_loop()
        self.addFilter(ContextFilter())

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "request_id", None) == self._request_id:
            self.put(LogEvent(record=logrecord_to_dict(record)))

    def put(self, event: Event) -> None:
        self._put(encode(event))

    def end(self) -> None:
        self._put(None)

    def _put(self, item: bytes | None) -> None:
        try:
            # thread-safe, and keeps events in order ahead of the end marker
            self._loop.call_soon_threadsafe(self.queue.put_nowait, item)
        except RuntimeError:
            # the event loop closed; nobody reads the stream anymore
            pass


async def _run_command(
    ctx: DaemonContext, command: Command, stream: EventStream
) -> None:
    try:
        result = await ctx.run_command(
            command, lambda event: stream.put(ProgressEvent(progress=event))
        )
        stream.put(ResultEvent(result=result))
    except Exception as exc:
        log.debug("exception:", exc_info=exc)
        result = exc.result if isinstance(exc, CommandFailed) else None
        stream.put(ErrorEvent(message=str(exc), result=result))
    finally:
        stream.end()


def build_v1_router(ctx: DaemonContext) -> APIRouter:
    router = APIRouter()
    # commands keep running when their client disconnects
    running: set[asyncio.Task[None]] = set()

    @router.websocket("/ws/{client_id}")
    async def websocket_endpoint(websocket: WebSocket, client_id: int) -> None:
        _ = client_id
        await ctx.hub.connect(websocket)
        await ctx.hub.send(
            websocket,
            {
                "type": "config_changed",
                "config": ctx.to_json(ctx.tm.config),
            },
        )

        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            log.error("Unexpected WebSocket error: %s", exc, exc_info=True)
        finally:
            await ctx.hub.disconnect(websocket)

    @router.get("/tags")
    async def get_tags() -> list[str]:
        return sorted(ctx.tm.tags)

    @router.get("/current_theme")
    async def get_current_theme() -> Any:
        if not ctx.tm.config.theme:
            return None
        if ctx.tm.config.theme not in ctx.tm.themes:
            return None
        return ctx.to_json(ctx.tm.themes[ctx.tm.config.theme])

    @router.put("/current_theme")
    async def set_current_theme(
        name: str | None = None, random: str | None = None, mode: str | None = None
    ) -> dict[str, Any]:
        return await ctx.set_theme(name=name, random=random, mode=mode)

    @router.get("/config")
    async def get_config() -> Any:
        return ctx.to_json(ctx.tm.config)

    @router.get("/theme/{name}")
    async def get_theme(name: str) -> Any:
        if name not in ctx.tm.themes:
            raise HTTPException(status_code=404, detail=f"Theme '{name}' not found")
        return ctx.to_json(ctx.tm.themes[name])

    @router.put("/theme/{name}")
    async def update_theme(name: str, theme_data: dict[str, Any]) -> dict[str, Any]:
        return await ctx.update_theme(name, theme_data)

    @router.delete("/theme/{name}")
    async def delete_theme(name: str) -> dict[str, str]:
        await ctx.delete_theme(name)
        return {"status": "success"}

    @router.get("/themes")
    async def get_themes() -> dict[str, Any]:
        return {name: ctx.to_json(theme) for name, theme in ctx.tm.themes.items()}

    @router.post("/themes")
    async def generate_theme(image_path: str, apply: bool = False) -> dict[str, Any]:
        return await ctx.generate_theme(image_path=image_path, apply=apply)

    @router.get("/image")
    async def get_image(path: str) -> FileResponse:
        file_path = Path(path)
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {path}")
        return FileResponse(file_path)

    @router.get("/base_style")
    async def get_base_style() -> dict[str, Any]:
        return dump_style(ctx.tm.base_style)

    @router.put("/base_style")
    async def set_base_style(keywords: dict[str, Any]) -> dict[str, str]:
        return await ctx.save_base_style(keywords)

    @router.get("/gui_config")
    async def get_gui_config() -> dict[str, Any]:
        return ctx.get_gui_config()

    @router.post("/command")
    async def run_command(request: CommandRequest) -> StreamingResponse:
        stream = EventStream(request_id.get())
        stream.put(Hello(version=CORE_VERSION))
        command: Command | None = None
        if request.version != CORE_VERSION:
            # a command from another core version could mean something else
            stream.put(
                ErrorEvent(
                    message=f"the daemon runs pimpmyrice {CORE_VERSION} and this "
                    f"pimp {request.version}: run `pimp daemon restart`"
                )
            )
        else:
            try:
                command = command_adapter.validate_python(request.command)
            except ValidationError as exc:
                stream.put(ErrorEvent(message=f"invalid command: {exc}"))
        if command is None:
            stream.end()
        else:
            logging.getLogger().addHandler(stream)
            task = asyncio.create_task(_run_command(ctx, command, stream))
            running.add(task)
            task.add_done_callback(running.discard)

        async def events() -> AsyncGenerator[bytes, None]:
            try:
                while (item := await stream.queue.get()) is not None:
                    yield item
            finally:
                logging.getLogger().removeHandler(stream)

        return StreamingResponse(events(), media_type="application/x-ndjson")

    @router.get("/modules")
    async def get_modules() -> dict[str, Any]:
        return {
            name: module.model_dump(mode="json")
            for name, module in ctx.tm.mm.modules.items()
        }

    @router.post("/modules/clone")
    async def clone_modules(source: str | list[str]) -> dict[str, str]:
        sources = [source] if isinstance(source, str) else source
        for item in sources:
            await ctx.tm.mm.clone_module(item)
        await ctx.emit_modules_changed()
        return {"status": "success", "message": "Module(s) cloned successfully"}

    @router.post("/modules/create")
    async def create_module(module_name: str) -> dict[str, str]:
        await ctx.tm.mm.create_module(module_name)
        await ctx.emit_modules_changed()
        return {
            "status": "success",
            "message": f"Module {module_name} created successfully",
        }

    @router.delete("/modules/{module_name}")
    async def delete_module(module_name: str) -> dict[str, str]:
        await ctx.tm.mm.delete_module(module_name)
        await ctx.emit_modules_changed()
        return {
            "status": "success",
            "message": f"Module {module_name} deleted successfully",
        }

    @router.post("/modules/{module_name}/init")
    async def init_module(module_name: str) -> dict[str, str]:
        await ctx.tm.mm.init_module(module_name)
        return {
            "status": "success",
            "message": f"Module {module_name} initialized successfully",
        }

    @router.post("/modules/{module_name}/command/{command_name}")
    async def run_module_script(
        module_name: str, command_name: str, request: Request
    ) -> dict[str, str]:
        payload = await request.json()
        args = payload.get("args", [])
        kwargs = payload.get("kwargs", {})
        await ctx.tm.mm.run_module_script(
            ctx.tm, module_name, command_name, *args, **kwargs
        )
        return {
            "status": "success",
            "message": f"Command {command_name} executed on module {module_name} successfully",
        }

    @router.post("/modules/rewrite")
    async def rewrite_modules(name_includes: str | None = None) -> dict[str, str]:
        await ctx.tm.mm.rewrite_modules(name_includes)
        await ctx.emit_modules_changed()
        return {"status": "success", "message": "Modules rewritten successfully"}

    return router

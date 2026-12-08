from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.commands import Command
from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    MODULES_DIR,
    PIMP_CONFIG_DIR,
    THEMES_DIR,
)
from pimpmyrice.daemon.events import WebSocketHub
from pimpmyrice.daemon.watcher import ConfigDirWatchdog
from pimpmyrice.execute import execute
from pimpmyrice.files import load_yaml
from pimpmyrice.migrations.json_migrations import migrate_json_to_yaml
from pimpmyrice.progress import ProgressSink
from pimpmyrice.results import ApplyResult, Result
from pimpmyrice.theme import ThemeManager

if TYPE_CHECKING:
    from pimpmyrice.daemon.tray import TrayIcon

log = logging.getLogger(__name__)

_APPLY_SIGNATURE = inspect.signature(ThemeManager.apply_theme)


class _ApplyReportingThemeManager(ThemeManager):
    """Calls `on_applied` with the palette of every successful apply.

    Every apply goes through apply_theme, whether it starts from the CLI, the
    API, the file watcher, `gen --apply`, `random` or a mode change, so the tray
    follows the palette the modules last got.
    """

    on_applied: Callable[[Palette | None], None] | None = None

    async def apply_theme(self, *args: Any, **kwargs: Any) -> ApplyResult:
        bound = _APPLY_SIGNATURE.bind(self, *args, **kwargs)
        arguments = bound.arguments
        # nothing awaits between here and gen_theme_dict, so this is the palette
        # the modules get, even if the watcher reloads the theme mid-apply
        palette = self.palette_for(
            arguments.get("theme_name"),
            arguments.get("mode_name"),
            arguments.get("palette_name"),
        )
        result = await super().apply_theme(*args, **kwargs)
        # an apply limited to some modules, like the watcher's module reloads,
        # leaves the rest of the desktop as it was. `module install` applies to
        # its one module without apply_theme, so it leaves the tray alone too.
        if self.on_applied is not None and not arguments.get("include_modules"):
            self.on_applied(palette)
        return result

    def palette_for(
        self,
        theme_name: str | None,
        mode_name: str | None,
        palette_name: str | None,
    ) -> Palette | None:
        """The palette an apply with these arguments uses, picked like gen_theme_dict."""
        if palette_name:
            return self.palettes.get(palette_name)
        theme = self.themes.get(theme_name or self.config.theme or "")
        if theme is None or not theme.modes:
            return None
        mode = theme.modes.get(mode_name or self.config.mode)
        mode = mode or next(iter(theme.modes.values()))
        if isinstance(mode.palette, LinkPalette):
            return self.palettes.get(mode.palette.from_global)
        return mode.palette


class DaemonContext:
    """Owns ThemeManager state and daemon side-effects."""

    def __init__(self, tray: TrayIcon | None = None) -> None:
        self.tm = _ApplyReportingThemeManager()
        self.tm.on_applied = self.theme_applied
        self.hub = WebSocketHub()
        self.watcher: ConfigDirWatchdog | None = None
        self.tray = tray
        # commands whose client disconnected and applies the watcher started
        self.tasks: set[asyncio.Task[None]] = set()
        self._stopping = False
        # palette of the last apply, starting with the saved theme's
        self.applied_palette = self.tm.palette_for(None, None, None)
        self.refresh_tray()

    def to_json(self, value: Any) -> Any:
        return jsonable_encoder(value)

    def refresh_tray(self) -> None:
        if self.tray is None:
            return
        try:
            # with no theme set, as after deleting the current one, the tray
            # goes back to the default colors
            self.tray.set_palette(
                self.applied_palette if self.tm.config.theme else None
            )
        except Exception:
            log.exception("error while recoloring the tray icon")

    async def start(self) -> None:
        if self.watcher is not None:
            return
        self.watcher = ConfigDirWatchdog(self)
        self.watcher.start()

    def start_task(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run a coroutine in the background until it ends or `stop` cancels it."""
        if self._stopping:
            coro.close()
            return
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def stop(self) -> None:
        # Cancel the tasks still running, so that their module commands are
        # killed. uvicorn re-raises SIGTERM once it returns, which would end
        # the process before asyncio cancels them. A file event that the
        # watcher queued before it stopped starts nothing.
        self._stopping = True
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def emit_config(self) -> None:
        await self.hub.broadcast(
            {
                "type": "config_changed",
                "config": self.to_json(self.tm.config),
            }
        )

    def theme_applied(self, palette: Palette | None) -> None:
        self.applied_palette = palette
        self.refresh_tray()

    async def emit_theme_applied(self) -> None:
        await self.hub.broadcast(
            {
                "type": "theme_applied",
                "config": self.to_json(self.tm.config),
            }
        )

    async def emit_themes_changed(self) -> None:
        await self.hub.broadcast({"type": "themes_changed"})

    async def emit_modules_changed(self) -> None:
        await self.hub.broadcast({"type": "modules_changed"})

    async def set_theme(
        self,
        name: str | None = None,
        random: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        if random is None:
            await self.tm.apply_theme(theme_name=name, mode_name=mode)
        else:
            await self.tm.set_random_theme(name_includes=name, mode_name=mode)

        await self.emit_theme_applied()
        return {"event": "theme_applied", "config": self.to_json(self.tm.config)}

    async def update_theme(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if name not in self.tm.themes:
            raise HTTPException(status_code=404, detail=f"Theme '{name}' not found")

        # a failed save leaves the cached theme as it was
        current = self.tm.themes[name].model_copy(deep=True)

        if "name" in payload:
            current.name = payload["name"]
        if "tags" in payload:
            current.tags = set(payload["tags"])
        if "style" in payload:
            current.style = payload["style"]

        new_name = await self.tm.save_theme(current, old_name=name)
        if self.tm.config.theme == new_name:
            await self.tm.apply_theme()

        await self.emit_themes_changed()
        return {"status": "success", "message": f"Theme '{name}' updated successfully"}

    async def delete_theme(self, name: str) -> None:
        await self.tm.delete_theme(name)
        self.refresh_tray()
        await self.emit_themes_changed()
        await self.emit_config()

    async def generate_theme(
        self, image_path: str, apply: bool = False
    ) -> dict[str, Any]:
        await self.tm.generate_theme(image_path, apply=apply)
        await self.emit_themes_changed()
        if apply:
            await self.emit_theme_applied()
        return {"event": "theme_generated", "config": self.to_json(self.tm.config)}

    async def save_base_style(self, keywords: dict[str, Any]) -> dict[str, str]:
        await self.tm.save_base_style(keywords)
        await self.tm.apply_theme()
        await self.emit_theme_applied()
        return {"status": "success", "message": "Base style updated successfully"}

    async def run_command(
        self, command: Command, progress: ProgressSink
    ) -> Result | None:
        try:
            return await execute(self.tm, command, progress)
        finally:
            # applies recolor the tray themselves; this catches `theme delete`
            self.refresh_tray()
            await self.emit_config()

    async def on_filesystem_event(self, path: Path, event_type: str) -> None:
        try:
            if path == BASE_STYLE_FILE and event_type in {"modified", "created"}:
                log.info("reloading the base style")
                self.tm.base_style = self.tm.get_base_style()
                if self.tm.config.theme:
                    await self.tm.apply_theme()
                    await self.emit_theme_applied()
                return

            if path.name == "theme.yaml" and path.parent.parent == THEMES_DIR:
                theme_name = path.parent.name
                if event_type == "deleted":
                    self.tm.themes.pop(theme_name, None)
                elif event_type in {"modified", "created"}:
                    if not path.exists():
                        return
                    self.tm.themes[theme_name] = self.tm.parse_theme(path.parent)
                    if self.tm.config.theme == theme_name:
                        await self.tm.apply_theme()
                        await self.emit_theme_applied()

                await self.emit_themes_changed()
                return

            if MODULES_DIR in path.parents:
                interesting = path.suffix == ".j2" or path.name in {
                    "module.yaml",
                    "module.json",
                }
                if not interesting and "templates" not in path.parts:
                    return

                module_name = path.relative_to(MODULES_DIR).parts[0]
                module_dir = MODULES_DIR / module_name

                if module_dir.exists() and event_type in {"modified", "created"}:
                    self.tm.mm.load_module(module_dir)
                    module = self.tm.mm.modules.get(module_name)
                    if (
                        module
                        and module.enabled
                        and module.compatible
                        and self.tm.config.theme
                    ):
                        await self.tm.apply_theme(include_modules=[module.name])
                        await self.emit_theme_applied()

                if event_type == "deleted" and not module_dir.exists():
                    self.tm.mm.modules.pop(module_name, None)

                await self.emit_modules_changed()
        except Exception:
            log.exception("error while handling filesystem event")

    def get_gui_config(self) -> dict[str, Any]:
        config_path = PIMP_CONFIG_DIR / "gui_config.yaml"
        try:
            migrate_json_to_yaml(config_path)
            return load_yaml(config_path)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail="gui_config.yaml not found"
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=500, detail=f"Invalid gui_config.yaml: {exc}"
            ) from exc

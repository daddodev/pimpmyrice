from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from pimpmyrice.args import process_args
from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    MODULES_DIR,
    PIMP_CONFIG_DIR,
    THEMES_DIR,
)
from pimpmyrice.files import load_yaml
from pimpmyrice.migrations.json_migrations import migrate_json_to_yaml
from pimpmyrice.theme import ThemeManager

from pimpmyrice_daemon.events import WebSocketHub
from pimpmyrice_daemon.watcher import ConfigDirWatchdog

log = logging.getLogger(__name__)


class DaemonContext:
    """Owns ThemeManager state and daemon side-effects."""

    def __init__(self) -> None:
        self.tm = ThemeManager()
        self.hub = WebSocketHub()
        self.watcher: ConfigDirWatchdog | None = None

    def to_json(self, value: Any) -> Any:
        return jsonable_encoder(value)

    async def start(self) -> None:
        if self.watcher is not None:
            return
        self.watcher = ConfigDirWatchdog(self)
        self.watcher.start()

    async def stop(self) -> None:
        if self.watcher is None:
            return
        self.watcher.stop()
        self.watcher = None

    async def emit_config(self) -> None:
        await self.hub.broadcast(
            {
                "type": "config_changed",
                "config": self.to_json(self.tm.config),
            }
        )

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

    async def run_cli_command(self, args: dict[str, Any]) -> None:
        await process_args(self.tm, args)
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

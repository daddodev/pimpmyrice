"""
Watch the config directory and reload what changed.

A reload changes memory and reports only when the file differs from it, so
the daemon's own writes do nothing. Applies go through the queue, where a
waiting refresh covers the next ones, so a burst of saves ends in one apply.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from pimpmyrice import commands as c
from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    CONFIG_FILE,
    GUI_CONFIG_FILE,
    JSON_SCHEMA_DIR,
    MODULES_DIR,
    PALETTE_GENERATORS_DIR,
    PALETTES_DIR,
    PIMP_CONFIG_DIR,
    STYLES_DIR,
    THEMES_DIR,
)
from pimpmyrice.daemon.event_log import GuiConfigChanged

if TYPE_CHECKING:
    from pimpmyrice.daemon.context import DaemonContext

log = logging.getLogger(__name__)

# What a changed file asks for: nothing, an apply of the current theme, or
# an apply limited to one module.
_ALL = "all"


async def watch_config(ctx: DaemonContext) -> None:
    """
    Reload each batch of changed files until cancelled.

    Args:
        ctx (DaemonContext): The daemon.

    Returns:
        None
    """
    from watchfiles import DefaultFilter, awatch

    class Filter(DefaultFilter):
        def __call__(self, change: object, path: str) -> bool:
            name = os.path.basename(path)
            # the temporary files of `files.write_atomic`
            if name.startswith(".") and name.endswith(".tmp"):
                return False
            return super().__call__(change, path)  # type: ignore[arg-type]

    watch_filter = Filter(ignore_paths=[JSON_SCHEMA_DIR])
    async for changes in awatch(PIMP_CONFIG_DIR, watch_filter=watch_filter):
        reload_paths(ctx, {Path(path) for _, path in changes})


def reload_paths(ctx: DaemonContext, paths: set[Path]) -> None:
    """
    Reload the changed files, then queue the applies they ask for, once.

    Args:
        ctx (DaemonContext): The daemon.
        paths (set[Path]): Files and folders that changed.

    Returns:
        None
    """
    applies: set[str] = set()
    for path in sorted(paths):
        try:
            if apply := _reload(ctx, path):
                applies.add(apply)
        except Exception as e:
            log.debug("exception:", exc_info=e)
            log.error(f'error reloading "{path}": {e}')

    if _ALL in applies:
        ctx.submit(c.Refresh(), "watcher")
    elif applies:
        ctx.submit(c.Refresh(modules=sorted(applies)), "watcher")


def _reload(ctx: DaemonContext, path: Path) -> str | None:
    """
    Reload what a changed path holds.

    Returns:
        str | None: `_ALL` to apply the current theme, a module name to
            apply that module only, or None.
    """
    tm = ctx.tm
    current = tm.config.theme

    if path == BASE_STYLE_FILE:
        return _ALL if tm.reload_base_style() and current else None
    if path == CONFIG_FILE:
        # never applies: a dotfiles rebuild must not change the desktop
        tm.config_file.reload()
        return None
    if path == GUI_CONFIG_FILE:
        ctx.events.publish(GuiConfigChanged())
        return None

    if path.parent in (STYLES_DIR, PALETTES_DIR) and path.suffix == ".yaml":
        if path.parent == STYLES_DIR:
            changed = tm.reload_style(path.stem)
            used = tm.uses_global("style", path.stem)
        else:
            changed = tm.reload_palette(path.stem)
            used = tm.uses_global("palette", path.stem)
        return _ALL if changed and used else None

    if path.parent == PALETTE_GENERATORS_DIR and path.suffix == ".py":
        tm.reload_palette_generators()
        return None

    if THEMES_DIR in path.parents:
        name, *rest = path.relative_to(THEMES_DIR).parts
        # the theme folder itself, when moved in or out as a whole
        if rest in ([], ["theme.yaml"], ["theme.json"]):
            # The running `theme set` built its theme_dict from the old file,
            # and the config names its theme only once it ends.
            running = ctx.queue.running
            applying = running.theme if isinstance(running, c.ThemeSet) else None
            changed = tm.reload_theme(name)
            if changed and name in (current, applying) and name in tm.themes:
                return _ALL
        return None

    if MODULES_DIR in path.parents:
        name, *rest = path.relative_to(MODULES_DIR).parts
        if rest in ([], ["module.yaml"], ["module.json"]) or rest[0] == "templates":
            if not tm.mm.reload_module(name):
                return None
            module = tm.mm.modules.get(name)
            if module and module.enabled and module.compatible and current:
                return name
        return None

    return None

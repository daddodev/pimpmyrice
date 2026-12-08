from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from pimpmyrice.config_paths import (
    MODULES_DIR,
    PALETTES_DIR,
    PIMP_CONFIG_DIR,
    STYLES_DIR,
    THEMES_DIR,
)

if TYPE_CHECKING:
    from pimpmyrice.daemon.context import DaemonContext

log = logging.getLogger(__name__)


class ConfigDirWatchdog(FileSystemEventHandler):
    """Watch config directories and delegate async handling to daemon context."""

    def __init__(self, context: DaemonContext, debounce_seconds: float = 1.0) -> None:
        self._context = context
        self._debounce_seconds = debounce_seconds
        self._debounce_table: dict[str, float] = {}
        self._observer = Observer()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()

        logging.getLogger("watchdog.observers.inotify_buffer").setLevel(logging.WARNING)

        for directory in (
            PIMP_CONFIG_DIR,
            PALETTES_DIR,
            THEMES_DIR,
            STYLES_DIR,
            MODULES_DIR,
        ):
            if directory.exists():
                self._observer.schedule(self, str(directory), recursive=True)

        self._observer.start()

    def stop(self) -> None:
        self._observer.stop()
        self._observer.join()

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return

        # A move is a delete at the source and a change at the destination.
        # Atomic saves write a temporary file and rename it over the target.
        if event.event_type == "moved":
            self._dispatch(Path(os.fsdecode(event.src_path)), "deleted")
            self._dispatch(Path(os.fsdecode(event.dest_path)), "modified")
        else:
            self._dispatch(Path(os.fsdecode(event.src_path)), event.event_type)

    def _dispatch(self, path: Path, event_type: str) -> None:
        if path.name.startswith(".") and path.name.endswith(".tmp"):
            return

        event_id = f"{path}:{event_type}"
        now = time.time()

        with self._lock:
            last = self._debounce_table.get(event_id)
            if last is not None and now - last < self._debounce_seconds:
                return
            self._debounce_table[event_id] = now

        loop = self._loop
        if loop is None:
            return

        loop.call_soon_threadsafe(
            self._context.start_task,
            self._context.on_filesystem_event(path=path, event_type=event_type),
        )

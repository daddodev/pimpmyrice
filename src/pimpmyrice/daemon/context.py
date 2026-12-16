from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections import deque
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any, Literal

from pimpmyrice.archives import remove_old_folders
from pimpmyrice.changes import Applied, Change, ConfigChanged, Previewed
from pimpmyrice.colors import Palette
from pimpmyrice.commands import Command
from pimpmyrice.config_paths import ARCHIVES_DIR, UPLOADS_DIR
from pimpmyrice.daemon.event_log import (
    CommandProgress,
    CommandRecord,
    EventLog,
    Source,
)
from pimpmyrice.daemon.queue import Client, CommandQueue, Job, Status
from pimpmyrice.daemon.watcher import watch_config
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.execute import execute
from pimpmyrice.logger import ContextFilter, request_id
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.protocol import ErrorEvent, ProgressEvent, ResultEvent
from pimpmyrice.theme import ThemeManager

if TYPE_CHECKING:
    from pimpmyrice.daemon.tray import TrayIcon

log = logging.getLogger(__name__)


# how many finished commands `GET /v1/activity` returns
_HISTORY = 100


class _ErrorLog(logging.Handler):
    """
    The errors each running command logged, by log key: `pimp` exits 1 for
    them, so their `command_finished` says `failed`.
    """

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.addFilter(ContextFilter())
        self.lines: dict[str, list[str]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        key = getattr(record, "request_id", "")
        # an error outside a command has no command to end with
        if not key.startswith("command-"):
            return
        module = getattr(record, "module_name", "")
        line = record.getMessage()
        self.lines.setdefault(key, []).append(f"[{module}] {line}" if module else line)


class DaemonContext:
    """
    The daemon's state: one ThemeManager, the queue its state-changing
    commands wait in, the events clients follow, the file watcher and the
    tray.

    Every change the managers report goes to the event log, whatever sent
    the command, and the tray follows the applies.
    """

    def __init__(self, tray: TrayIcon | None = None) -> None:
        self.events = EventLog()
        self.tray = tray
        # off while the manager loads: it may report a change before it exists
        self._tray_follows = False
        # whether the desktop shows a preview, which only a full apply covers
        self._previewing = False
        self.tm = ThemeManager(changes=self._on_change)
        self._tray_follows = True
        self.queue = CommandQueue(self._run, self.events.publish)
        self._ids = itertools.count(1)
        # reads, which skip the queue, and the watcher
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stopping = False
        self._errors = _ErrorLog()
        self.history: deque[CommandRecord] = deque(maxlen=_HISTORY)
        self._recolor_tray(self.tm.palette_for() if self.tm.config.theme else None)

    async def start(self, watch: bool = True) -> None:
        """
        Start following the event loop, and watching the config directory.

        Args:
            watch (bool): Whether to start the file watcher.

        Returns:
            None
        """
        self.events.start()
        logging.getLogger().addHandler(self._errors)
        await asyncio.to_thread(remove_old_folders, UPLOADS_DIR)
        await asyncio.to_thread(remove_old_folders, ARCHIVES_DIR)
        if watch:
            self._track(watch_config(self))

    async def stop(self) -> None:
        """
        Stop the watcher, end the waiting commands and cancel the running
        ones, which kills their module commands. uvicorn re-raises SIGTERM
        once it returns, which would end the process before asyncio cancels
        them.

        Returns:
            None
        """
        self._stopping = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.queue.stop()
        self.events.close()
        logging.getLogger().removeHandler(self._errors)

    def submit(
        self, command: Command, source: Source, client: Client | None = None
    ) -> Job:
        """
        Run a read now, or queue a state-changing command.

        Args:
            command (Command): The command.
            source (Source): Who sent it.
            client (Client | None): The stream its events go to.

        Returns:
            Job: The command's job. It starts once the caller awaits.
        """
        job = Job(next(self._ids), command, source, client)
        if self._stopping:
            job.end("the daemon is stopping")
        elif command.kind == "read":
            self._track(self._run(job))
        else:
            self.queue.submit(job)
        return job

    def _track(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, job: Job) -> Status:
        """
        Execute a job and end its stream. Its log records carry its key. A
        state-changing command joins the history, except a preview: the
        editor sends one for each pause in typing, which would push the rest
        out.
        """
        token = request_id.set(job.log_key)
        started, start = time.time(), time.monotonic()
        raised: list[str] = []

        def progress(event: ModuleProgress) -> None:
            job.put(ProgressEvent(progress=event))
            self.events.publish(CommandProgress(**job.describe(), progress=event))

        try:
            result = await execute(self.tm, job.command, progress)
        except Exception as exc:
            log.debug("exception:", exc_info=exc)
            if job.client is None:
                # nobody else sees the watcher's errors
                log.error(f"{job.command.command} failed: {exc}")
            else:
                raised.append(str(exc))
            failed = exc.result if isinstance(exc, CommandFailed) else None
            job.put(ErrorEvent(message=str(exc), result=failed))
        else:
            job.put(ResultEvent(result=result))
        finally:
            errors = self._errors.lines.pop(job.log_key, []) + raised
            request_id.reset(token)
            job.end()

        status: Literal["ok", "failed"] = "failed" if errors else "ok"
        if job.command.kind not in ("read", "preview"):
            self.history.append(
                CommandRecord(
                    **job.describe(),
                    status=status,
                    started=started,
                    elapsed=time.monotonic() - start,
                    errors=errors,
                )
            )
        return status

    def _on_change(self, change: Change) -> None:
        self.events.publish(change)
        if not self._tray_follows:
            return
        # an apply limited to some modules, like the watcher's module
        # reloads, leaves the rest of the desktop as it was
        if isinstance(change, Applied) and not change.modules:
            self._previewing = False
            self._recolor_tray(change.palette)
        elif isinstance(change, Previewed):
            self._previewing = True
            self._recolor_tray(change.palette)
        elif (
            isinstance(change, ConfigChanged)
            and not self.tm.config.theme
            and not self._previewing
        ):
            # the current theme was deleted
            self._recolor_tray(None)

    def _recolor_tray(self, palette: Palette | None) -> None:
        """Recolor the tray icon, or back to the default colors for None."""
        if self.tray is None:
            return
        try:
            self.tray.set_palette(palette)
        except Exception:
            log.exception("error while recoloring the tray icon")

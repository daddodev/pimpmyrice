"""
The daemon's command queue: state-changing commands run one at a time, in
arrival order, whoever sends them. `commands.CommandKind` says how a newer
apply replaces a waiting one.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Protocol

from pimpmyrice.commands import Command
from pimpmyrice.daemon.event_log import (
    CommandFinished,
    CommandQueued,
    CommandStarted,
    DaemonEvent,
    Source,
)
from pimpmyrice.protocol import CommandEvent, ErrorEvent, QueuedEvent

log = logging.getLogger(__name__)

Status = Literal["ok", "failed", "replaced"]

REPLACED = "replaced by a newer apply"
# a refresh that arrives while a full apply or refresh waits
COVERED = "replaced by an apply that was already waiting"


class Client(Protocol):
    """The response stream of the client that sent a command."""

    def put(self, event: CommandEvent) -> None: ...

    def end(self) -> None: ...


@dataclass(eq=False)
class Job:
    """A command, who sent it, and the stream its events go to, if any."""

    id: int
    command: Command
    source: Source
    # None for the watcher's applies
    client: Client | None = None

    def describe(self) -> dict[str, Any]:
        """The fields every activity event about it carries."""
        return {"id": self.id, "command": self.command.command, "source": self.source}

    @property
    def log_key(self) -> str:
        """The `request_id` its log records carry, which picks its stream."""
        return f"command-{self.id}"

    def put(self, event: CommandEvent) -> None:
        if self.client is not None:
            self.client.put(event)

    def end(self, error: str | None = None) -> None:
        if self.client is not None:
            if error is not None:
                self.client.put(ErrorEvent(message=error))
            self.client.end()


class CommandQueue:
    """
    Run state-changing commands one at a time, in arrival order.

    `run` executes a job and ends its stream. The queue reports each job's
    activity to `publish`.
    """

    def __init__(
        self,
        run: Callable[[Job], Awaitable[Status]],
        publish: Callable[[DaemonEvent], None],
    ) -> None:
        self._run = run
        self._publish = publish
        self._waiting: list[Job] = []
        self._running: Job | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    @property
    def running(self) -> Command | None:
        """The command that runs now."""
        return self._running.command if self._running is not None else None

    @property
    def idle(self) -> bool:
        """Whether nothing runs or waits."""
        return self._running is None and not self._waiting

    def submit(self, job: Job) -> None:
        """
        Queue a job, or end it at once when an apply that waits covers it.

        Args:
            job (Job): A state-changing command.

        Returns:
            None
        """
        if self._stopped:
            job.end("the daemon is stopping")
            return

        self._publish(CommandQueued(**job.describe()))
        kind = job.command.kind
        if kind in ("full_apply", "refresh", "preview"):
            # A preview shows until the next apply covers the desktop. They
            # go before a refresh counts as covered, so that the apply that
            # covers it runs after every preview.
            self._replace([j for j in self._waiting if j.command.kind == "preview"])
        waiting_applies = [
            j for j in self._waiting if j.command.kind in ("full_apply", "refresh")
        ]
        if kind == "refresh" and waiting_applies:
            self._finish(job, "replaced")
            job.end(COVERED)
            return
        if kind == "full_apply":
            self._replace(waiting_applies)

        ahead = [j for j in (self._running, *self._waiting) if j is not None]
        if ahead:
            job.put(QueuedEvent(ahead=[j.command.command for j in ahead]))
        self._waiting.append(job)
        if self._task is None:
            self._task = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        try:
            while self._waiting:
                job = self._running = self._waiting.pop(0)
                self._publish(CommandStarted(**job.describe()))
                status = await self._run(job)
                self._finish(job, status)
                self._running = None
        finally:
            self._running = None
            self._task = None

    async def stop(self) -> None:
        """
        End the waiting jobs and cancel the running one, which kills its
        module commands.

        Returns:
            None
        """
        self._stopped = True
        waiting, self._waiting = self._waiting, []
        for job in waiting:
            job.end("the daemon stopped")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def _replace(self, jobs: list[Job]) -> None:
        """End waiting jobs that a newer one replaces."""
        for job in jobs:
            self._waiting.remove(job)
            self._finish(job, "replaced")
            job.end(REPLACED)

    def _finish(self, job: Job, status: Status) -> None:
        self._publish(CommandFinished(**job.describe(), status=status))

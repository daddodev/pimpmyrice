"""
The events `GET /v1/events` sends as server-sent events: the changes the
managers report and the activity of each state-changing command.

Each event has the id `<daemon start time>-<n>`. The daemon keeps the last
1000, so a client that reconnects gets the ones it missed, or `resync` when
it missed more or its id is from another run.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Annotated, AsyncIterator, Literal

from pydantic import BaseModel, Field

from pimpmyrice.changes import Change
from pimpmyrice.progress import ModuleProgress

Source = Literal["cli", "app", "watcher"]


class _Activity(BaseModel):
    # the command's id, its type and who sent it
    id: int
    command: str
    source: Source


class CommandQueued(_Activity):
    """A state-changing command joined the queue."""

    type: Literal["command_queued"] = "command_queued"


class CommandStarted(_Activity):
    """The command started."""

    type: Literal["command_started"] = "command_started"


class CommandProgress(_Activity):
    """A module's progress in the command's apply."""

    type: Literal["progress"] = "progress"
    progress: ModuleProgress


class CommandFinished(_Activity):
    """
    The command ended. A `replaced` command never ran: a newer apply took
    its place, or an apply that already waited does what it would have done.
    """

    type: Literal["command_finished"] = "command_finished"
    status: Literal["ok", "failed", "replaced"]


class CommandRecord(BaseModel):
    """A state-changing command the daemon ran, and its error lines."""

    id: int
    command: str
    source: Source
    status: Literal["ok", "failed"]
    # seconds since the epoch
    started: float
    elapsed: float
    # the errors it logged, a module's as "[module] message", and the
    # exception that ended it
    errors: list[str]
    # the theme and mode it applied, or the theme or module it names
    subject: str | None = None


class Activity(BaseModel):
    """What `GET /v1/activity` returns: the latest commands, oldest first."""

    commands: list[CommandRecord]


class Resync(BaseModel):
    """The client missed events: it reads everything again."""

    type: Literal["resync"] = "resync"


# a type statement, so schemas/api-v1.json names the union
type DaemonEvent = Annotated[
    Change
    | CommandQueued
    | CommandStarted
    | CommandProgress
    | CommandFinished
    | Resync,
    Field(discriminator="type"),
]

_KEPT = 1000
# a comment line, so a connection to a client that went away fails within
# this many seconds instead of staying open
_PING_INTERVAL = 30.0


def _frame(event_id: str, event: DaemonEvent) -> bytes:
    """One server-sent event. JSON escapes newlines, so `data` is one line."""
    return f"id: {event_id}\ndata: {event.model_dump_json()}\n\n".encode()


class EventLog:
    """The events of this daemon run, and the clients that follow them."""

    def __init__(self) -> None:
        self._run = str(time.time_ns() // 1_000_000)
        self._last = 0
        self._kept: deque[tuple[int, bytes]] = deque(maxlen=_KEPT)
        self._clients: set[asyncio.Queue[bytes | None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread = 0

    def start(self) -> None:
        """Bind to the running event loop, which every client uses."""
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()

    def close(self) -> None:
        """End every client's stream."""
        for queue in list(self._clients):
            self._drop(queue)

    def _drop(self, queue: asyncio.Queue[bytes | None]) -> None:
        """End a client's stream at once, dropping what it has not read."""
        self._clients.discard(queue)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    def publish(self, event: DaemonEvent) -> None:
        """
        Number an event, keep it and send it to every client.

        Callable from any thread: a module script may change a theme.

        Args:
            event (DaemonEvent): The event.

        Returns:
            None
        """
        if self._loop is not None and threading.get_ident() != self._loop_thread:
            self._loop.call_soon_threadsafe(self._publish, event)
        else:
            self._publish(event)

    def _publish(self, event: DaemonEvent) -> None:
        self._last += 1
        frame = _frame(f"{self._run}-{self._last}", event)
        self._kept.append((self._last, frame))
        for queue in list(self._clients):
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                # A client that stopped reading. When it reconnects it gets
                # `resync`, since the log no longer holds what it missed.
                self._drop(queue)

    def _since(self, last_event_id: str) -> list[bytes]:
        """The kept events after `last_event_id`, or `resync` if some are gone."""
        run, _, n = last_event_id.rpartition("-")
        if run == self._run and n.isdigit():
            oldest = self._kept[0][0] if self._kept else self._last + 1
            if oldest - 1 <= int(n) <= self._last:
                return [frame for i, frame in self._kept if i > int(n)]
        # the id of the newest event, so the client's next reconnect resumes
        return [_frame(f"{self._run}-{self._last}", Resync())]

    async def follow(self, last_event_id: str | None) -> AsyncIterator[bytes]:
        """
        A client's stream: the events it missed, then each new one.

        Args:
            last_event_id (str | None): The `Last-Event-ID` header of a
                client that reconnects. None sends the newest id, then new
                events.

        Returns:
            AsyncIterator[bytes]: Server-sent events.
        """
        # as many as the log keeps, which a replay may queue at once
        queue: asyncio.Queue[bytes | None] = asyncio.Queue(_KEPT)
        if last_event_id is not None:
            for missed in self._since(last_event_id):
                queue.put_nowait(missed)
        else:
            # An id without data sets the client's Last-Event-ID without an
            # event, so a reconnect before its first event still resumes.
            queue.put_nowait(f"id: {self._run}-{self._last}\n\n".encode())
        self._clients.add(queue)
        try:
            while True:
                try:
                    frame = await asyncio.wait_for(queue.get(), _PING_INTERVAL)
                except TimeoutError:
                    yield b": ping\n\n"
                    continue
                if frame is None:
                    return
                yield frame
        finally:
            self._clients.discard(queue)

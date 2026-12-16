import asyncio
import json
from collections import deque
from typing import AsyncIterator

import pytest

from pimpmyrice import commands as c
from pimpmyrice.changes import PalettesChanged, StylesChanged
from pimpmyrice.daemon import context, event_log
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.daemon.event_log import (
    CommandFinished,
    CommandQueued,
    CommandStarted,
    DaemonEvent,
    EventLog,
)
from pimpmyrice.daemon.queue import COVERED, REPLACED, CommandQueue, Job, Status
from pimpmyrice.execute import execute as real_execute
from pimpmyrice.files import create_config_dirs
from pimpmyrice.progress import ProgressSink
from pimpmyrice.protocol import CommandEvent, ErrorEvent, QueuedEvent, ResultEvent
from pimpmyrice.results import Result
from pimpmyrice.theme import ThemeManager


class Stream:
    """A client's response stream."""

    def __init__(self) -> None:
        self.events: list[CommandEvent] = []
        self.ended = False

    def put(self, event: CommandEvent) -> None:
        self.events.append(event)

    def end(self) -> None:
        self.ended = True

    @property
    def error(self) -> str | None:
        errors = [e.message for e in self.events if isinstance(e, ErrorEvent)]
        return errors[-1] if errors else None


class Runner:
    """Runs each job until the test releases it, and records the order."""

    def __init__(self) -> None:
        self.ran: list[int] = []
        self.release = asyncio.Event()

    async def __call__(self, job: Job) -> Status:
        self.ran.append(job.id)
        await self.release.wait()
        self.release.clear()
        if job.client is not None:
            job.client.end()
        return "ok"


def queue_with(runner: Runner) -> tuple[CommandQueue, list[DaemonEvent]]:
    published: list[DaemonEvent] = []
    return CommandQueue(runner, published.append), published


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def drain(queue: CommandQueue, runner: Runner) -> None:
    while not queue.idle:
        runner.release.set()
        await settle()


@pytest.mark.asyncio
async def test_commands_run_one_at_a_time_in_arrival_order() -> None:
    runner = Runner()
    queue, published = queue_with(runner)
    streams = [Stream() for _ in range(3)]
    commands: list[c.Command] = [
        c.TagsAdd(themes=["t"], tags=["x"]),
        c.ModeToggle(),
        c.ThemeRename(theme="t", new_name="u"),
    ]
    for i, (command, stream) in enumerate(zip(commands, streams), 1):
        queue.submit(Job(i, command, "cli", stream))
    await settle()

    assert runner.ran == [1]
    # each waiting client learns what it waits for
    assert streams[0].events == []
    assert streams[2].events == [QueuedEvent(ahead=["tags add", "mode toggle"])]

    await drain(queue, runner)
    assert runner.ran == [1, 2, 3]
    assert [(type(e), getattr(e, "id", None)) for e in published] == [
        (CommandQueued, 1),
        (CommandQueued, 2),
        (CommandQueued, 3),
        (CommandStarted, 1),
        (CommandFinished, 1),
        (CommandStarted, 2),
        (CommandFinished, 2),
        (CommandStarted, 3),
        (CommandFinished, 3),
    ]


@pytest.mark.asyncio
async def test_a_newer_theme_set_replaces_the_waiting_apply() -> None:
    runner = Runner()
    queue, published = queue_with(runner)
    running, waiting, newer = Stream(), Stream(), Stream()

    queue.submit(Job(1, c.ThemeSet(theme="a"), "cli", running))
    await settle()
    queue.submit(Job(2, c.ThemeSet(theme="b"), "app", waiting))
    queue.submit(Job(3, c.Random(), "cli", newer))

    assert waiting.ended and waiting.error == REPLACED
    replaced = [e for e in published if isinstance(e, CommandFinished)]
    assert [(e.id, e.status, e.source) for e in replaced] == [(2, "replaced", "app")]

    await drain(queue, runner)
    assert runner.ran == [1, 3]
    assert newer.error is None


@pytest.mark.asyncio
async def test_a_refresh_is_dropped_while_an_apply_waits() -> None:
    runner = Runner()
    queue, _ = queue_with(runner)
    late = Stream()

    queue.submit(Job(1, c.ThemeSet(theme="a"), "cli"))
    await settle()
    queue.submit(Job(2, c.ThemeSet(theme="b"), "cli"))
    queue.submit(Job(3, c.Refresh(), "watcher"))
    queue.submit(Job(4, c.Refresh(), "cli", late))
    assert late.ended and late.error == COVERED

    # a waiting refresh is covered too, and a newer theme set replaces it
    await drain(queue, runner)
    queue.submit(Job(5, c.ThemeSet(theme="a"), "cli"))
    await settle()
    queue.submit(Job(6, c.Refresh(), "watcher"))
    queue.submit(Job(7, c.Refresh(), "watcher"))
    queue.submit(Job(8, c.ThemeSet(theme="c"), "cli"))
    await drain(queue, runner)
    assert runner.ran == [1, 2, 5, 8]


@pytest.mark.asyncio
async def test_previews_replace_waiting_previews_and_applies_replace_them() -> None:
    runner = Runner()
    queue, published = queue_with(runner)
    first, second, third = Stream(), Stream(), Stream()

    def preview() -> c.ThemePreview:
        return c.ThemePreview(theme="t", file={})

    queue.submit(Job(1, c.ThemeSet(theme="a"), "cli"))
    await settle()
    queue.submit(Job(2, preview(), "app", first))
    queue.submit(Job(3, preview(), "app", second))
    assert first.ended and first.error == REPLACED
    # an apply that would run after it covers the desktop anyway
    queue.submit(Job(4, c.Refresh(), "app"))
    assert second.ended and second.error == REPLACED
    # a preview waits behind an apply and leaves edits alone
    queue.submit(Job(5, c.TagsAdd(themes=["t"], tags=["x"]), "cli"))
    queue.submit(Job(6, preview(), "app", third))
    queue.submit(Job(7, c.ThemeSet(theme="b"), "cli"))
    assert third.ended and third.error == REPLACED

    await drain(queue, runner)
    # the newer theme set also replaced the waiting refresh
    assert runner.ran == [1, 5, 7]
    replaced = [
        e.id
        for e in published
        if isinstance(e, CommandFinished) and e.status == "replaced"
    ]
    assert replaced == [2, 3, 6, 4]


@pytest.mark.asyncio
async def test_a_refresh_after_a_preview_runs_after_it() -> None:
    runner = Runner()
    queue, _ = queue_with(runner)
    preview = Stream()

    queue.submit(Job(1, c.TagsAdd(themes=["t"], tags=["x"]), "cli"))
    await settle()
    queue.submit(Job(2, c.Refresh(), "watcher"))
    queue.submit(Job(3, c.ThemePreview(theme="t", file={}), "app", preview))
    # the editor's discard: the watcher's refresh covers it, once the
    # preview is gone, since it now runs last
    queue.submit(Job(4, c.Refresh(), "app"))
    assert preview.ended and preview.error == REPLACED

    await drain(queue, runner)
    assert runner.ran == [1, 2]


@pytest.mark.asyncio
async def test_mode_set_and_partial_applies_wait_their_turn() -> None:
    runner = Runner()
    queue, _ = queue_with(runner)
    commands: list[c.Command] = [
        c.ThemeSet(theme="a"),
        c.ModeSet(mode="light"),
        c.Refresh(modules=["kitty"]),
        c.Refresh(palette="paper"),
        # waits behind them, and a refresh behind it is dropped
        c.ThemeSet(theme="b"),
        c.Refresh(),
        c.ThemeSet(theme="c"),
    ]
    for i, command in enumerate(commands, 1):
        queue.submit(Job(i, command, "cli"))
        await settle()
    await drain(queue, runner)
    assert runner.ran == [1, 2, 3, 4, 7]


@pytest.mark.asyncio
async def test_stopping_ends_the_waiting_commands() -> None:
    runner = Runner()
    queue, _ = queue_with(runner)
    running, waiting, late = Stream(), Stream(), Stream()
    queue.submit(Job(1, c.ThemeSet(theme="a"), "cli", running))
    queue.submit(Job(2, c.ModeToggle(), "cli", waiting))
    await settle()

    await queue.stop()
    assert waiting.ended and waiting.error == "the daemon stopped"
    queue.submit(Job(3, c.ModeToggle(), "cli", late))
    assert late.ended and late.error == "the daemon is stopping"
    assert runner.ran == [1]


@pytest.mark.asyncio
async def test_reads_skip_the_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    create_config_dirs()
    ctx = DaemonContext(tray=None)
    ctx.events.start()
    release = asyncio.Event()

    async def execute(
        tm: ThemeManager, command: c.Command, progress: ProgressSink
    ) -> Result | None:
        if command.kind != "read":
            await release.wait()
            return None
        return await real_execute(tm, command, progress)

    monkeypatch.setattr(context, "execute", execute)
    write, read = Stream(), Stream()
    ctx.submit(c.ModeToggle(), "cli", write)
    await settle()
    ctx.submit(c.ThemeList(), "app", read)
    await settle()

    assert read.ended and not write.ended
    assert any(isinstance(e, ResultEvent) for e in read.events)
    assert not ctx.queue.idle

    release.set()
    await settle()
    assert write.ended and ctx.queue.idle
    await ctx.stop()


@pytest.mark.asyncio
async def test_a_command_that_logs_an_error_finishes_failed() -> None:
    create_config_dirs()
    ctx = DaemonContext(tray=None)
    await ctx.start(watch=False)
    try:
        # `pimp` exits 1 for it, so clients of the events see it fail too
        missing = c.TagsAdd(themes=["queue_missing"], tags=["x"])
        assert await ctx._run(Job(1, missing, "cli")) == "failed"
        assert await ctx._run(Job(2, c.ThemeList(), "cli")) == "ok"
    finally:
        await ctx.stop()


def frames(chunks: list[bytes]) -> list[tuple[str, str]]:
    """The id and type of each server-sent event."""
    found = []
    for chunk in chunks:
        lines = dict(line.split(": ", 1) for line in chunk.decode().split("\n") if line)
        found.append((lines["id"], json.loads(lines["data"])["type"]))
    return found


async def take(stream: AsyncIterator[bytes], count: int) -> list[bytes]:
    return [await anext(stream) for _ in range(count)]


@pytest.mark.asyncio
async def test_a_reconnecting_client_gets_what_it_missed_or_resync() -> None:
    log = EventLog()
    log.start()
    for _ in range(3):
        log.publish(StylesChanged())
    run = frames(await take(log.follow("x-0"), 1))[0][0].rsplit("-", 1)[0]

    # after event 1: events 2 and 3, then the new ones
    stream = log.follow(f"{run}-1")
    missed = await take(stream, 2)
    log.publish(PalettesChanged())
    assert frames([*missed, *await take(stream, 1)]) == [
        (f"{run}-2", "styles_changed"),
        (f"{run}-3", "styles_changed"),
        (f"{run}-4", "palettes_changed"),
    ]
    # an id from another run, or from the future
    for stale in ("1-1", f"{run}-9"):
        assert frames(await take(log.follow(stale), 1)) == [(f"{run}-4", "resync")]

    # past the events the log keeps
    log._kept = deque(list(log._kept)[-2:], maxlen=2)
    assert frames(await take(log.follow(f"{run}-1"), 1)) == [(f"{run}-4", "resync")]
    assert frames(await take(log.follow(f"{run}-2"), 2)) == [
        (f"{run}-3", "styles_changed"),
        (f"{run}-4", "palettes_changed"),
    ]

    # a client without an id gets the newest id, so a reconnect before its
    # first event still resumes, then only new events
    fresh = log.follow(None)
    assert await anext(fresh) == f"id: {run}-4\n\n".encode()
    pending = asyncio.ensure_future(anext(fresh))
    await settle()
    assert not pending.done()
    log.publish(StylesChanged())
    assert frames([await pending]) == [(f"{run}-5", "styles_changed")]

    log.close()
    with pytest.raises(StopAsyncIteration):
        await anext(fresh)


@pytest.mark.asyncio
async def test_a_client_that_stops_reading_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(event_log, "_KEPT", 3)
    log = EventLog()
    log.start()
    stalled = log.follow(None)
    await anext(stalled)
    for _ in range(10):
        log.publish(StylesChanged())

    # its stream ends instead of holding every event, and a reconnect resyncs
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(stalled), 5)
    assert not log._clients

    # shutdown ends a stream whose queue is full
    full = log.follow(None)
    await anext(full)
    for _ in range(3):
        log.publish(StylesChanged())
    log.close()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(full), 5)

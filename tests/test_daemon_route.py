import logging
import shutil
from importlib.metadata import version
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from pimpmyrice import commands as c
from pimpmyrice.config_paths import MODULES_DIR
from pimpmyrice.daemon.app import create_app
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.dispatch import COMMAND_ROUTE, read_events
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.files import create_config_dirs
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.protocol import Hello, encode
from pimpmyrice.results import ApplyResult
from tests.helpers import example_theme, write_module


@pytest.fixture
def ctx() -> Iterator[DaemonContext]:
    create_config_dirs()
    context = DaemonContext(tray=None)
    yield context
    for name in [n for n in context.tm.themes if n.startswith("route_")]:
        context.tm.store.delete(name)
    for name in [n for n in context.tm.mm.modules if n.startswith("route_")]:
        shutil.rmtree(MODULES_DIR / name, ignore_errors=True)


def post(
    ctx: DaemonContext,
    command: c.Command | dict[str, str],
    client_version: str | None = None,
) -> Iterator[bytes]:
    """The daemon's response body, without the lifespan that starts the watcher."""
    client = TestClient(create_app(ctx), base_url="http://127.0.0.1")
    body = {
        "version": client_version or version("pimpmyrice"),
        "command": command if isinstance(command, dict) else command.model_dump(),
    }
    with client.stream("POST", COMMAND_ROUTE, json=body) as response:
        assert response.status_code == 200
        yield from response.iter_bytes()


def test_a_command_streams_progress_and_its_result(ctx: DaemonContext) -> None:
    ctx.tm.store.save(example_theme("route_apply"))
    ctx.tm.mm.load_module(write_module("route_ok"))
    events: list[ModuleProgress] = []

    command = c.ThemeSet(theme="route_apply", modules=["route_ok"])
    result = read_events(post(ctx, command), events.append)

    assert isinstance(result, ApplyResult)
    assert [m.name for m in result.modules] == ["route_ok"]
    assert [(e.module, e.status) for e in events] == [
        ("route_ok", "started"),
        ("route_ok", "finished"),
    ]

    # a failed apply still reports its modules
    ctx.tm.mm.load_module(write_module("route_boom", "boom"))
    command = c.ThemeSet(theme="route_apply", modules=["route_boom"])
    with pytest.raises(CommandFailed, match="every module failed") as failed:
        read_events(post(ctx, command), lambda _: None)
    assert isinstance(failed.value.result, ApplyResult)
    assert failed.value.result.modules[0].error == "boom"


def test_logs_replay_and_errors_raise(
    ctx: DaemonContext, caplog: pytest.LogCaptureFixture
) -> None:
    ctx.tm.store.save(example_theme("route_tagged"))

    with caplog.at_level(logging.INFO):
        command = c.TagsAdd(themes=["route_tagged", "route_gone"], tags=["warm"])
        assert read_events(post(ctx, command), lambda _: None) is None
    assert 'tag "warm" added to theme "route_tagged"' in caplog.text
    assert 'theme "route_gone" not found' in caplog.text

    with pytest.raises(Exception, match='did you mean "route_tagged"'):
        read_events(post(ctx, c.ThemeShow(theme="route_taged")), lambda _: None)


def test_another_core_version_does_not_run(ctx: DaemonContext) -> None:
    command = c.ThemeRename(theme="route_x", new_name="route_y")
    with pytest.raises(Exception, match="pimp daemon restart"):
        read_events(post(ctx, command, client_version="0.0.1"), lambda _: None)
    # a command this daemon does not know, from a newer pimp
    newer = {"command": "theme fly"}
    with pytest.raises(Exception, match="pimp daemon restart"):
        read_events(post(ctx, newer, client_version="9.9.9"), lambda _: None)

    # a daemon that answers with another version stops the client too
    with pytest.raises(Exception, match="pimp daemon restart"):
        read_events([encode(Hello(version="0.0.1"))], lambda _: None)

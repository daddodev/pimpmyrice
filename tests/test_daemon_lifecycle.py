import asyncio
import json
import socket
import stat
import subprocess
import sys

import pytest

from pimpmyrice import commands as c
from pimpmyrice import daemon_control
from pimpmyrice.config_paths import (
    DAEMON_TOKEN_FILE,
    SERVER_ADDRESS_FILE,
    SERVER_PID_FILE,
)
from pimpmyrice.daemon import app, context
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.files import create_config_dirs
from pimpmyrice.utils import Lock


def test_a_daemon_without_an_address_is_not_guessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    monkeypatch.setattr(daemon_control, "_ADDRESS_TIMEOUT", 0.2)
    with Lock(SERVER_PID_FILE):
        # a daemon still starting, or the old pimp-daemon
        with pytest.raises(Exception, match="pimp daemon restart"):
            daemon_control.daemon_address()

        daemon_control.write_address("127.0.0.1", 5917, tray=False)
        try:
            assert daemon_control.daemon_address() == ("127.0.0.1", 5917)
        finally:
            daemon_control.remove_address()


def test_restart_keeps_the_address_or_falls_back_to_the_defaults() -> None:
    create_config_dirs()
    with Lock(SERVER_PID_FILE):
        daemon_control.write_address("10.0.0.1", 5917, tray=False)
        try:
            assert daemon_control.previous_settings() == ("10.0.0.1", 5917, False)
            assert daemon_control.status().version is not None

            data = json.loads(SERVER_ADDRESS_FILE.read_text(encoding="utf-8"))
            SERVER_ADDRESS_FILE.write_text(json.dumps({**data, "port": "5917"}))
            assert daemon_control.previous_settings() == ("127.0.0.1", 5000, True)
            assert daemon_control.status().host is None
        finally:
            daemon_control.remove_address()


def test_start_does_not_report_another_daemon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()

    class Child:
        """A child that loses the race for the lock and exits."""

        pid = -1
        returncode: int | None = None

        def poll(self) -> int | None:
            if self.returncode is None:
                self.returncode = 1
                return None
            return self.returncode

    monkeypatch.setattr(daemon_control, "_check_can_start", lambda: None)
    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: Child())

    # the daemon of a concurrent start on another port, and another program
    # on the port this start asked for
    with Lock(SERVER_PID_FILE), socket.socket() as other, socket.socket() as taken:
        other.bind(("127.0.0.1", 0))
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        daemon_control.write_address("127.0.0.1", other.getsockname()[1], tray=False)
        try:
            with pytest.raises(Exception, match="exited with status 1"):
                daemon_control.start(
                    "127.0.0.1", taken.getsockname()[1], tray=False, verbose=False
                )
        finally:
            daemon_control.remove_address()


@pytest.mark.asyncio
async def test_a_port_in_use_writes_no_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    written: list[int] = []
    monkeypatch.setattr(
        app, "write_address", lambda _host, port, _tray: written.append(port)
    )
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]

        with pytest.raises(SystemExit):
            await app.run_server(host="127.0.0.1", port=port)

    # `pimp daemon start` would have connected to the other program
    assert written == []


@pytest.mark.asyncio
async def test_stopping_cancels_the_running_command_and_ends_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    ctx = DaemonContext(tray=None)
    await ctx.start(watch=False)
    started = asyncio.Event()
    cleaned_up: list[str] = []

    async def execute(_tm: object, command: c.Command, _progress: object) -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            cleaned_up.append(command.command)

    monkeypatch.setattr(context, "execute", execute)
    # an apply the watcher started, and a command waiting behind it
    ctx.submit(c.Refresh(), "watcher")
    ctx.submit(c.ModeToggle(), "cli")
    await asyncio.wait_for(started.wait(), timeout=5)
    await ctx.stop()
    assert cleaned_up == ["refresh"]
    assert ctx.queue.idle

    # a file event that arrives during shutdown starts nothing
    ctx.submit(c.Refresh(), "watcher")
    assert ctx.queue.idle


def test_the_token_is_private_and_kept_across_restarts() -> None:
    create_config_dirs()
    DAEMON_TOKEN_FILE.unlink(missing_ok=True)
    with pytest.raises(Exception, match="pimp daemon restart"):
        daemon_control.read_token()

    token = daemon_control.load_token()
    assert len(token) >= 32
    if sys.platform != "win32":
        assert stat.S_IMODE(DAEMON_TOKEN_FILE.stat().st_mode) == 0o600
    assert daemon_control.load_token() == token
    assert daemon_control.read_token() == token

    # an empty file, as a crash could leave, gets a new token
    DAEMON_TOKEN_FILE.write_text("")
    assert daemon_control.load_token() not in ("", token)

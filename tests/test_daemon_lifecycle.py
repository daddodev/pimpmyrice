import asyncio
import json
import logging
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest

from pimpmyrice import commands as c
from pimpmyrice import config_file, daemon_control, dispatch
from pimpmyrice.cli.local import Daemon, run_local
from pimpmyrice.config_file import DaemonConfig
from pimpmyrice.config_paths import (
    DAEMON_RESTART_LOCK,
    DAEMON_TOKEN_FILE,
    SERVER_ADDRESS_FILE,
    SERVER_PID_FILE,
)
from pimpmyrice.daemon import app, context
from pimpmyrice.daemon.__main__ import warn_without_display
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.files import create_config_dirs
from pimpmyrice.progress import no_progress
from pimpmyrice.results import DaemonStatus
from pimpmyrice.utils import Lock, is_locked


def test_a_daemon_without_an_address_is_not_guessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    monkeypatch.setattr(daemon_control, "_ADDRESS_TIMEOUT", 0.2)
    with Lock(SERVER_PID_FILE):
        # a daemon still starting, or the old pimp-daemon
        with pytest.raises(Exception, match="pimp daemon restart"):
            daemon_control.daemon_address()

        daemon_control.write_address("127.0.0.1", 5917)
        try:
            assert daemon_control.daemon_address() == ("127.0.0.1", 5917)
        finally:
            daemon_control.remove_address()


def test_status_ignores_an_invalid_address_file() -> None:
    create_config_dirs()
    with Lock(SERVER_PID_FILE):
        daemon_control.write_address("10.0.0.1", 5917)
        try:
            assert daemon_control.status().version is not None

            data = json.loads(SERVER_ADDRESS_FILE.read_text(encoding="utf-8"))
            SERVER_ADDRESS_FILE.write_text(json.dumps({**data, "port": "5917"}))
            assert daemon_control.status().host is None
        finally:
            daemon_control.remove_address()


class Ran(Exception):
    """Stands in for a start, with the arguments it got."""


def test_start_and_restart_take_the_config_and_their_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    config = DaemonConfig(host="0.0.0.0", port=5917, tray=True)
    monkeypatch.setattr(config_file, "read_daemon_config", lambda: config)
    monkeypatch.setattr(daemon_control, "unit_state", lambda: None)

    def foreground(*args: Any) -> None:
        raise Ran("foreground", *args)

    def detached(*args: Any) -> None:
        raise Ran("detached", *args)

    stopped: list[int] = []

    def stop() -> int:
        stopped.append(7)
        return 7

    monkeypatch.setattr(daemon_control, "run_foreground", foreground)
    monkeypatch.setattr(daemon_control, "start_detached", detached)
    monkeypatch.setattr(daemon_control, "stop_process", stop)

    def started(action: Daemon) -> tuple[Any, ...]:
        with pytest.raises(Ran) as ran:
            run_local(action, verbose=False)
        return ran.value.args

    # in the terminal unless --detach, with flags over the config
    assert started(Daemon("start")) == ("foreground", "0.0.0.0", 5917, True, False)
    assert started(Daemon("start", port=5918, no_tray=True, detach=True)) == (
        "detached",
        "0.0.0.0",
        5918,
        False,
        False,
    )
    assert stopped == []
    # a restart reads the config again; it never copies the running settings
    with Lock(SERVER_PID_FILE):
        assert started(Daemon("restart", host="127.0.0.1", detach=True)) == (
            "detached",
            "127.0.0.1",
            5917,
            True,
            False,
        )
    assert stopped == [7]

    # in the foreground, pimp exits with the daemon's status
    restarted: list[tuple[Any, ...]] = []

    def restart_foreground(*args: Any) -> int:
        restarted.append(args)
        return 3

    monkeypatch.setattr(daemon_control, "restart_foreground", restart_foreground)
    with pytest.raises(SystemExit) as exited:
        run_local(Daemon("restart", port=5918), verbose=False)
    assert exited.value.code == 3
    assert restarted == [("0.0.0.0", 5918, True, False)]


def test_a_foreground_restart_holds_the_lock_until_the_daemon_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    events: list[str] = []

    class Child:
        def wait(self) -> int:
            events.append(f"waiting, locked: {is_locked(DAEMON_RESTART_LOCK)[0]}")
            return -signal.SIGTERM if "terminated" in events else 3

        def terminate(self) -> None:
            events.append("terminated")

    def spawn(_argv: list[str]) -> Child:
        events.append("spawned")
        return Child()

    def answered(*_: Any) -> DaemonStatus:
        events.append(f"answered, locked: {is_locked(DAEMON_RESTART_LOCK)[0]}")
        return DaemonStatus(running=True)

    def stop() -> int:
        events.append("stopped")
        return 7

    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(daemon_control, "_wait_until_serving", answered)
    monkeypatch.setattr(daemon_control, "stop_process", stop)
    monkeypatch.setattr(daemon_control, "_check_can_start", lambda: None)

    def restart() -> int:
        with Lock(SERVER_PID_FILE):
            return daemon_control.restart_foreground("127.0.0.1", 5917, False, False)

    handler = signal.getsignal(signal.SIGTERM)
    assert restart() == 3
    # commands wait for the new daemon, not for it to exit
    assert events == [
        "stopped",
        "spawned",
        "answered, locked: True",
        "waiting, locked: False",
    ]

    # SIGTERM for pimp reaches the daemon as it would after exec, from the
    # stop of the old daemon to the exit of the new one
    def stop_then_term() -> int:
        events.append("stopped")
        signal.raise_signal(signal.SIGTERM)
        return 7

    events.clear()
    monkeypatch.setattr(daemon_control, "stop_process", stop_then_term)
    assert restart() == 128 + signal.SIGTERM
    assert events == ["stopped"]

    def spawn_then_term(_argv: list[str]) -> Child:
        events.append("spawned")
        child = Child()
        # before Popen returns the child
        signal.raise_signal(signal.SIGTERM)
        return child

    events.clear()
    monkeypatch.setattr(daemon_control, "stop_process", stop)
    monkeypatch.setattr(subprocess, "Popen", spawn_then_term)
    assert restart() == 128 + signal.SIGTERM
    assert events[:3] == ["stopped", "spawned", "terminated"]

    def answer_then_term(*_: Any) -> DaemonStatus:
        signal.raise_signal(signal.SIGTERM)
        return DaemonStatus(running=True)

    events.clear()
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(daemon_control, "_wait_until_serving", answer_then_term)
    assert restart() == 128 + signal.SIGTERM
    assert events == ["stopped", "spawned", "terminated", "waiting, locked: False"]

    assert signal.getsignal(signal.SIGTERM) == handler
    assert not is_locked(DAEMON_RESTART_LOCK)[0]


def test_an_enabled_unit_starts_and_restarts_the_daemon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(daemon_control, "unit_state", lambda: "enabled")
    monkeypatch.setattr(
        daemon_control, "start_unit", lambda: DaemonStatus(running=True, pid=7)
    )
    restarted: list[str] = []

    def restart_unit(state: str) -> DaemonStatus:
        restarted.append(state)
        return DaemonStatus(running=True, pid=8)

    monkeypatch.setattr(daemon_control, "restart_unit", restart_unit)

    started = run_local(Daemon("start", detach=True), verbose=False)
    assert isinstance(started, DaemonStatus) and started.pid == 7
    again = run_local(Daemon("restart"), verbose=False)
    assert isinstance(again, DaemonStatus) and again.pid == 8
    assert restarted == ["enabled"]

    # systemd cannot pass them on
    with pytest.raises(Exception, match="instead of --port and --no-tray"):
        run_local(Daemon("start", port=5918, no_tray=True), verbose=False)


def test_stop_goes_through_a_running_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    create_config_dirs()
    calls: list[str] = []

    def systemctl(action: str) -> None:
        # a reset holding the daemon's lock is never mistaken for the daemon
        calls.append(f"{action}, locked: {is_locked(DAEMON_RESTART_LOCK)[0]}")

    monkeypatch.setattr(daemon_control, "unit_state", lambda: "active")
    monkeypatch.setattr(daemon_control, "_systemctl", systemctl)

    daemon_control.stop()
    assert calls == ["stop, locked: True"]


def test_the_unit_counts_when_enabled_or_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown = ("", 0)

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert argv[:4] == ["systemctl", "--user", "show", daemon_control.UNIT]
        stdout, code = shown
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(daemon_control, "_in_unit", lambda: False)
    cases = [
        ("LoadState=not-found\nActiveState=inactive\nUnitFileState=", 0, None),
        ("LoadState=loaded\nActiveState=active\nUnitFileState=disabled", 0, "active"),
        (
            "LoadState=loaded\nActiveState=activating\nUnitFileState=enabled",
            0,
            "active",
        ),
        ("LoadState=loaded\nActiveState=inactive\nUnitFileState=enabled", 0, "enabled"),
        ("LoadState=loaded\nActiveState=failed\nUnitFileState=disabled", 0, None),
        # no user manager, as in an ssh session
        ("", 1, None),
    ]
    for stdout, code, state in cases:
        shown = (stdout, code)
        assert daemon_control.unit_state() == state, stdout

    # the unit's own `pimp daemon start` runs the daemon itself
    shown = ("LoadState=loaded\nActiveState=activating\nUnitFileState=enabled", 0)
    monkeypatch.setattr(daemon_control, "_in_unit", lambda: True)
    assert daemon_control.unit_state() is None

    def no_systemctl(*_: Any, **__: Any) -> None:
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(daemon_control, "_in_unit", lambda: False)
    monkeypatch.setattr(subprocess, "run", no_systemctl)
    assert daemon_control.unit_state() is None


def test_a_process_knows_its_own_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    groups = Path("/proc/self/cgroup")
    if not groups.exists():
        pytest.skip("no control groups")
    own = groups.read_text(encoding="utf-8").splitlines()[0].rsplit("/", 1)[-1]
    if not own:
        pytest.skip("in the root control group")

    monkeypatch.setattr(daemon_control, "UNIT", own)
    assert daemon_control._in_unit()
    monkeypatch.setattr(daemon_control, "UNIT", "pimpmyrice-other.service")
    assert not daemon_control._in_unit()


def _version_mismatch_once(
    monkeypatch: pytest.MonkeyPatch, daemon_version: str
) -> list[tuple[str, int]]:
    """Make the first send meet a daemon of another version; record each send."""
    sent: list[tuple[str, int]] = []

    def send(_body: bytes, _progress: object, host: str, port: int) -> None:
        sent.append((host, port))
        if len(sent) == 1:
            raise dispatch.VersionMismatch(daemon_version)

    monkeypatch.setattr(dispatch, "_send", send)
    monkeypatch.setattr(dispatch, "daemon_address", lambda: ("127.0.0.1", 5918))
    monkeypatch.setattr(
        daemon_control,
        "status",
        lambda: DaemonStatus(
            running=True, pid=7, host="127.0.0.1", port=5917, version=daemon_version
        ),
    )
    return sent


def test_pimp_restarts_an_idle_daemon_of_another_version(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    create_config_dirs()
    sent = _version_mismatch_once(monkeypatch, "0.0.1")
    restarted: list[bool] = []
    monkeypatch.setattr(dispatch, "_idle", lambda _host, _port: True)
    monkeypatch.setattr(
        daemon_control, "restart_in_background", lambda _config: restarted.append(True)
    )

    with caplog.at_level(logging.INFO, logger=dispatch.__name__):
        dispatch.send(c.Info(), no_progress, "127.0.0.1", 5917)

    # the refused command goes to the new daemon, once
    assert sent == [("127.0.0.1", 5917), ("127.0.0.1", 5918)]
    assert restarted == [True]
    assert f"restarted the daemon to load pimpmyrice {version('pimpmyrice')}" in (
        caplog.text
    )


def test_pimp_leaves_a_busy_daemon_of_another_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    sent = _version_mismatch_once(monkeypatch, "0.0.1")
    monkeypatch.setattr(dispatch, "_idle", lambda _host, _port: False)
    monkeypatch.setattr(
        daemon_control,
        "restart_in_background",
        lambda _config: pytest.fail("restarted"),
    )

    with pytest.raises(Exception, match="0.0.1.*busy: retry once it is done"):
        dispatch.send(c.Info(), no_progress, "127.0.0.1", 5917)
    assert len(sent) == 1


def test_pimp_finds_the_daemon_another_pimp_restarted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    # the address file names the new version by the time this pimp asks
    sent = _version_mismatch_once(monkeypatch, version("pimpmyrice"))
    monkeypatch.setattr(dispatch, "_idle", lambda _host, _port: pytest.fail("asked"))
    monkeypatch.setattr(
        daemon_control,
        "restart_in_background",
        lambda _config: pytest.fail("restarted"),
    )

    dispatch.send(c.Info(), no_progress, "127.0.0.1", 5917)
    assert len(sent) == 2


def test_pimp_waits_for_a_restart_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    sent: list[int] = []

    def send(_body: bytes, _progress: object, _host: str, port: int) -> None:
        sent.append(port)
        if len(sent) == 1:
            # the old daemon stopped listening, and still holds its lock
            raise dispatch.Unreachable("not reachable")

    monkeypatch.setattr(dispatch, "_send", send)
    monkeypatch.setattr(dispatch, "daemon_address", lambda: ("127.0.0.1", 5918))

    released = threading.Event()

    def restart() -> None:
        with daemon_control.restarting():
            held.set()
            time.sleep(0.3)
        released.set()

    held = threading.Event()
    thread = threading.Thread(target=restart)
    thread.start()
    held.wait(5)
    dispatch.send(c.Info(), no_progress, "127.0.0.1", 5917)
    assert released.is_set()
    thread.join()
    assert sent == [5917, 5918]

    # a restart that ended before the failed connect moved the daemon
    sent.clear()
    assert not daemon_control.wait_for_restart()
    moved = DaemonStatus(running=True, pid=8, host="127.0.0.1", port=5918)
    monkeypatch.setattr(daemon_control, "status", lambda: moved)
    dispatch.send(c.Info(), no_progress, "127.0.0.1", 5917)
    assert sent == [5917, 5918]

    # without a restart, the daemon is just unreachable
    sent.clear()
    with pytest.raises(dispatch.Unreachable):
        dispatch.send(c.Info(), no_progress, "127.0.0.1", 5918)
    assert sent == [5918]


def test_the_daemon_warns_without_a_display(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with caplog.at_level(logging.WARNING):
        warn_without_display()
    assert "DISPLAY and WAYLAND_DISPLAY are unset" in caplog.text

    caplog.clear()
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    with caplog.at_level(logging.WARNING):
        warn_without_display()
    assert not caplog.records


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
        daemon_control.write_address("127.0.0.1", other.getsockname()[1])
        try:
            with pytest.raises(Exception, match="exited with status 1"):
                daemon_control.start_detached(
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
    monkeypatch.setattr(app, "write_address", lambda _host, port: written.append(port))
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

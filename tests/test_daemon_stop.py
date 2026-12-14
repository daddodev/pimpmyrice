"""
A real daemon, stopped while an apply runs a long module command. On
Windows `pimp daemon stop` goes through `POST /v1/shutdown`, since os.kill
there is TerminateProcess and would leave the command running.
"""

import asyncio
import http.client
import shutil
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urlsplit

import psutil
import pytest

from pimpmyrice import commands as c
from pimpmyrice import daemon_control, dispatch
from pimpmyrice.config_paths import MODULES_DIR, SERVER_ADDRESS_FILE, SERVER_PID_FILE
from pimpmyrice.daemon import app
from pimpmyrice.files import create_config_dirs, save_yaml
from pimpmyrice.theme import ThemeManager
from pimpmyrice.utils import is_locked
from tests.helpers import example_theme

THEME = "stop_theme"
MODULE = "stop_long_command"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _wait_until(condition: Callable[[], object], timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.1)


def _post_shutdown(host: str, port: int, token: str | None) -> int:
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        connection.request("POST", daemon_control.SHUTDOWN_ROUTE, headers=headers)
        status: int = connection.getresponse().status
        return status
    finally:
        connection.close()


def _lan_host(port: int) -> str:
    """This machine's address on its default route, or loopback without one."""
    try:
        return urlsplit(daemon_control.lan_url("0.0.0.0", port)).hostname or ""
    except Exception:
        return "127.0.0.1"


@pytest.fixture
def pid_file() -> Iterator[Path]:
    """A theme, and a module whose apply writes its PID here and sleeps."""
    create_config_dirs()
    ThemeManager().store.save(example_theme(THEME))
    path = MODULES_DIR / MODULE / "command.pid"
    path.parent.mkdir(parents=True)
    # the path goes in as an argument: repr() could quote it with the
    # double quotes that delimit the program
    code = (
        "import os, sys, time; "
        "open(sys.argv[1], 'w').write(str(os.getpid())); "
        "time.sleep(120)"
    )
    command = f'"{sys.executable}" -c "{code}" "{path.as_posix()}"'
    save_yaml(
        MODULES_DIR / MODULE / "module.yaml",
        {"on_events": {"theme_apply": [{"action": "shell", "command": command}]}},
    )
    yield path
    if is_locked(SERVER_PID_FILE)[0]:
        try:
            daemon_control.stop_process()
        except Exception:
            psutil.Process(is_locked(SERVER_PID_FILE)[1]).kill()
    shutil.rmtree(MODULES_DIR / MODULE, ignore_errors=True)


@pytest.mark.parametrize("stop", ["pimp daemon stop", "POST /v1/shutdown"])
def test_a_stop_during_a_module_command_leaves_no_orphan(
    pid_file: Path, stop: str
) -> None:
    port = _free_port()
    # bound to every interface, as `host: 0.0.0.0` for LAN clients
    daemon = daemon_control.start_detached("0.0.0.0", port, tray=False, verbose=False)
    assert daemon.pid is not None

    # nobody stops it without the token, from this machine or the LAN
    for host in {"127.0.0.1", _lan_host(port)}:
        assert _post_shutdown(host, port, None) == 401, host
        assert _post_shutdown(host, port, "wrong") == 401, host
    time.sleep(0.5)
    assert daemon_control.status().pid == daemon.pid

    def apply() -> None:
        # the stop ends the stream with an error or a lost connection
        try:
            dispatch.send(
                c.ThemeSet(theme=THEME, modules=[MODULE]),
                lambda _: None,
                "0.0.0.0",
                port,
            )
        except Exception:
            pass

    threading.Thread(target=apply, daemon=True).start()
    _wait_until(
        lambda: pid_file.exists() and pid_file.read_text(), 60, "the module command"
    )
    command_pid = int(pid_file.read_text())
    assert psutil.pid_exists(command_pid)

    if stop == "pimp daemon stop":
        assert daemon_control.stop() == daemon.pid
    else:
        assert daemon_control.request_shutdown(daemon.pid)
        _wait_until(lambda: not is_locked(SERVER_PID_FILE)[0], 15, "the daemon")

    def gone() -> bool:
        try:
            # a killed child of a process that has not reaped it yet
            return bool(psutil.Process(command_pid).status() == psutil.STATUS_ZOMBIE)
        except psutil.NoSuchProcess:
            return True

    _wait_until(gone, 5, "the module command to end")
    if stop == "POST /v1/shutdown" or sys.platform == "win32":
        # a clean exit, which TerminateProcess would not give
        assert not SERVER_ADDRESS_FILE.exists()


class FakeTray:
    """What the server gives the tray: the stop its "Stop server" calls."""

    def __init__(self) -> None:
        self.on_stop: Callable[[], None] | None = None

    def set_palette(self, _palette: object) -> None:
        pass


@pytest.mark.asyncio
async def test_the_trays_stop_ends_the_server() -> None:
    create_config_dirs()
    tray = FakeTray()
    server = asyncio.create_task(
        app.run_server(host="127.0.0.1", port=_free_port(), tray=tray)  # type: ignore[arg-type]
    )
    deadline = time.monotonic() + 30
    while not SERVER_ADDRESS_FILE.exists():
        assert time.monotonic() < deadline and not server.done()
        await asyncio.sleep(0.1)

    assert tray.on_stop is not None
    tray.on_stop()
    await asyncio.wait_for(server, timeout=10)
    assert not SERVER_ADDRESS_FILE.exists()

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import sys
import warnings
from contextlib import nullcontext
from importlib.metadata import PackageNotFoundError, version

# Python 3.13 surfaces SyntaxWarning in docopt's legacy regex strings.
warnings.filterwarnings(
    "ignore",
    message=r"invalid escape sequence.*",
    category=SyntaxWarning,
    module=r"docopt",
)

from docopt import DocoptExit, docopt
from pimpmyrice.config_paths import PIMP_RUNTIME_DIR, SERVER_PID_FILE
from pimpmyrice.utils import is_locked

from pimpmyrice_daemon.app import run_server
from pimpmyrice_daemon.tray import TrayIcon

log = logging.getLogger(__name__)

DOC = """
Usage:
    pimp-daemon [--daemon] [--host <host>] [--port <port>] [--no-tray] [--verbose]
    pimp-daemon stop [--verbose]
    pimp-daemon info [--verbose]

Options:
    --daemon           Run in background process
    --host <host>      Host to bind [default: 127.0.0.1]
    --port <port>      Port to bind [default: 5000]
    --no-tray          Disable system tray integration
    --verbose -v       Enable debug logs
"""


def _pkg_version() -> str:
    try:
        return version("pimpmyrice_daemon")
    except PackageNotFoundError:
        return "0.1.0"


def _spawn_background() -> None:
    argv = [arg for arg in sys.argv if arg != "--daemon"]

    if sys.platform == "win32":
        subprocess.Popen(
            [sys.executable, *argv],
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    else:
        subprocess.Popen(
            [sys.executable, *argv],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            preexec_fn=os.setpgrp,
        )


async def cli() -> None:
    try:
        args = docopt(DOC)
    except DocoptExit:
        print(DOC)
        return

    if args["--verbose"]:
        logging.getLogger().setLevel(logging.DEBUG)

    PIMP_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    server_running, server_pid = is_locked(SERVER_PID_FILE)

    if args["info"]:
        log.info("pimpmyrice_daemon %s", _pkg_version())
        if server_running:
            log.info("running (pid=%s)", server_pid)
        else:
            log.info("not running")
        return

    if args["stop"]:
        if not server_running:
            log.error("daemon not running")
            return
        # is_locked returns pid 0 while the daemon is still writing its PID;
        # os.kill(0, ...) would signal this whole process group
        if server_pid <= 0:
            log.error("daemon is starting, try again")
            return
        os.kill(server_pid, signal.SIGTERM)
        log.info("daemon stopped")
        return

    if server_running:
        log.error("daemon already running")
        return

    if args["--daemon"]:
        _spawn_background()
        log.info("daemon started in background")
        return

    host = args["--host"] or "127.0.0.1"
    port = int(args["--port"])

    tray: TrayIcon | None = None
    if not args["--no-tray"]:
        try:
            tray = TrayIcon()
        except Exception as exc:
            log.debug("tray unavailable", exc_info=exc)

    with tray or nullcontext():
        await run_server(host=host, port=port, tray=tray)

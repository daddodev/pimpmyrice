"""
Run the daemon. `pimp daemon start` runs `main`, which is not a command of
its own: its arguments may change with any release.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from contextlib import nullcontext
from types import FrameType
from typing import TYPE_CHECKING

from pimpmyrice.config_paths import PIMP_RUNTIME_DIR, SERVER_PID_FILE
from pimpmyrice.logger import set_up_logging
from pimpmyrice.utils import is_locked

if TYPE_CHECKING:
    from pimpmyrice.daemon.tray import TrayIcon

log = logging.getLogger(__name__)


async def serve(host: str, port: int, tray: bool) -> None:
    """
    Serve the API until the process is stopped.

    Args:
        host (str): Host to bind.
        port (int): Port to bind.
        tray (bool): Whether to show the tray icon.

    Returns:
        None
    """
    from pimpmyrice.daemon.app import run_server

    icon: TrayIcon | None = None
    if tray:
        try:
            from pimpmyrice.daemon.tray import TrayIcon

            icon = TrayIcon()
        except Exception as exc:
            log.debug("tray unavailable", exc_info=exc)

    async with icon or nullcontext():
        await run_server(host=host, port=port, tray=icon)


def warn_without_display() -> None:
    """
    Warn when module commands would not reach the graphical session.

    Module commands run in the daemon's environment, whoever sends the
    command. A daemon that systemd started before the session exported its
    variables has neither display variable.

    Returns:
        None
    """
    if sys.platform in ("darwin", "win32"):
        return
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        log.warning(
            "DISPLAY and WAYLAND_DISPLAY are unset, so module commands may not "
            "reach the desktop: start the daemon from the graphical session, "
            "or run `dbus-update-activation-environment --systemd --all` in it "
            "and restart the daemon"
        )


def _stop(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main() -> None:
    """Parse the daemon's arguments and serve."""
    parser = argparse.ArgumentParser(prog="pimpmyrice.daemon")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--no-tray", action="store_true")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    # Records are made down to DEBUG, so a `pimp -v` command gets them through
    # its stream; the daemon's own console shows only its level.
    handler = set_up_logging(level=logging.DEBUG)
    handler.setLevel(logging.DEBUG if args.verbose else logging.INFO)

    PIMP_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    running, pid = is_locked(SERVER_PID_FILE)
    if running:
        log.error(f"the daemon is already running (pid {pid})")
        raise SystemExit(1)
    warn_without_display()

    # uvicorn shuts down on SIGTERM, then restores this handler and raises the
    # signal again. Without it the process would end by the signal, which
    # launchd's KeepAlive takes for a crash and restarts. With it SIGTERM stops
    # the daemon as Ctrl+C does, with status 0.
    signal.signal(signal.SIGTERM, _stop)
    try:
        asyncio.run(serve(args.host, args.port, not args.no_tray))
    except KeyboardInterrupt:
        log.info("daemon stopped")


if __name__ == "__main__":
    main()

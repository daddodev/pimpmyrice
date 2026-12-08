"""
Run the daemon. `pimp daemon start` runs `main`, which is not a command of
its own: its arguments may change with any release.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from contextlib import nullcontext

from pimpmyrice.config_paths import PIMP_RUNTIME_DIR, SERVER_PID_FILE
from pimpmyrice.daemon_control import DEFAULT_HOST, DEFAULT_PORT
from pimpmyrice.logger import set_up_logging
from pimpmyrice.utils import is_locked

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
    from pimpmyrice.daemon.tray import TrayIcon

    icon: TrayIcon | None = None
    if tray:
        try:
            icon = TrayIcon()
        except Exception as exc:
            log.debug("tray unavailable", exc_info=exc)

    with icon or nullcontext():
        await run_server(host=host, port=port, tray=icon)


def main() -> None:
    """Parse the daemon's arguments and serve."""
    parser = argparse.ArgumentParser(prog="pimpmyrice.daemon")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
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

    try:
        asyncio.run(serve(args.host, args.port, not args.no_tray))
    except KeyboardInterrupt:
        log.info("daemon stopped")


if __name__ == "__main__":
    main()

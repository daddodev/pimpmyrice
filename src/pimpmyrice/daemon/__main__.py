from __future__ import annotations

import asyncio
import logging

from pimpmyrice.daemon.cli import cli

log = logging.getLogger(__name__)


def main() -> None:
    try:
        asyncio.run(cli())
    except KeyboardInterrupt:
        log.info("daemon stopped")


if __name__ == "__main__":
    main()

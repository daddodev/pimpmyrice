import asyncio
import logging
import sys

from pimpmyrice.cli import cli

log = logging.getLogger(__name__)


def main() -> None:
    """Entrypoint for the `pimp` CLI."""
    try:
        sys.exit(asyncio.run(cli()))
    except KeyboardInterrupt:
        log.info("stopped")
        sys.exit(130)


if __name__ == "__main__":
    main()

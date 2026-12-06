import codecs
import json
import logging
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from docopt import DocoptExit, docopt

from pimpmyrice.config_paths import SERVER_PID_FILE
from pimpmyrice.doc import __doc__ as cli_doc
from pimpmyrice.edit_args import process_edit_args
from pimpmyrice.logger import logrecord_from_dict
from pimpmyrice.utils import is_locked

log = logging.getLogger(__name__)

DAEMON_ADDRESS = "http://127.0.0.1:5000"


class ErrorCounter(logging.Handler):
    """Count ERROR and higher records, to set the exit status."""

    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.ERROR:
            self.count += 1


def daemon_accepts_connections(address: str = DAEMON_ADDRESS) -> bool:
    """
    Check whether something listens at the daemon's address.

    Args:
        address (str): Daemon base URL.

    Returns:
        bool: False only if the connection is refused or cannot be made. A
            listener too busy to accept within the timeout counts as there.
    """
    url = urlsplit(address)
    try:
        with socket.create_connection(
            (url.hostname or "127.0.0.1", url.port or 80), timeout=2
        ):
            return True
    except TimeoutError:
        return True
    except OSError:
        return False


def send_to_server(args: dict[str, Any], address: str = DAEMON_ADDRESS) -> None:
    """
    Forward CLI args to a running server and stream back logs.

    Args:
        args (dict[str, Any]): Parsed docopt arguments.
        address (str): Server base URL. Defaults to localhost.

    Returns:
        None
    """
    import requests

    if "IMAGE" in args and args["IMAGE"]:
        args["IMAGE"] = [
            (
                img
                if img.startswith(("http://", "https://"))
                else str(Path(img).absolute())
            )
            for img in args["IMAGE"]
        ]

    for key in ("OUT_DIR", "--out"):
        if args.get(key):
            args[key] = str(Path(args[key]).absolute())

    log.debug(f"connecting to {address}")

    # commands can run for minutes, so only connecting has a timeout
    response = requests.post(
        f"{address}/v1/cli_command", json=args, stream=True, timeout=(5, None)
    )

    with response:
        if response.status_code != 200:
            log.error(f"daemon returned status {response.status_code}: {response.text}")
            return

        # records arrive with no delimiter and chunks can split or join them
        text_decoder = codecs.getincrementaldecoder("utf-8")()
        json_decoder = json.JSONDecoder()
        buffer = ""

        for chunk in response.iter_content(chunk_size=8192):
            buffer += text_decoder.decode(chunk)
            while True:
                buffer = buffer.lstrip()
                if not buffer:
                    break
                try:
                    log_dict, end = json_decoder.raw_decode(buffer)
                except json.JSONDecodeError:
                    break
                buffer = buffer[end:]

                log_record = logrecord_from_dict(log_dict)
                if log_record.levelno >= log.getEffectiveLevel():
                    log.handle(log_record)

        buffer += text_decoder.decode(b"", final=True)
        if buffer.strip():
            log.error("daemon sent an incomplete log record")

    log.debug("closing connection")


async def run_command(args: dict[str, Any]) -> None:
    """
    Run a parsed command locally or on the daemon.

    Args:
        args (dict[str, Any]): Parsed docopt arguments.

    Returns:
        None
    """
    if args["edit"]:
        await process_edit_args(args)
        return

    server_running, server_pid = is_locked(SERVER_PID_FILE)

    if server_running:
        # Fall back only when nothing listens: once the daemon has the
        # request it may run the command even if the connection drops.
        if daemon_accepts_connections():
            send_to_server(args)
            return
        log.warning("daemon not reachable, running the command locally")

    from pimpmyrice.args import process_args
    from pimpmyrice.theme import ThemeManager

    tm = ThemeManager()
    await process_args(tm, args)


async def cli() -> int:
    """
    Parse CLI args and execute locally or proxy to server.

    Returns:
        int: Exit status, 1 if the command logged an error or raised.
    """
    try:
        args = docopt(cli_doc)
    except DocoptExit:
        log.info(cli_doc)
        return 1

    if args["--verbose"]:
        logging.getLogger().setLevel(logging.DEBUG)

    errors = ErrorCounter()
    root_logger = logging.getLogger()
    root_logger.addHandler(errors)

    try:
        await run_command(args)
    except Exception as e:
        log.debug("exception:", exc_info=e)
        log.error(e)
    finally:
        root_logger.removeHandler(errors)

    return 1 if errors.count else 0

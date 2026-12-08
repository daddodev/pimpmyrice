"""
Run a command in the daemon when one runs, here otherwise.
"""

from __future__ import annotations

import http.client
import json
import logging
import socket
from importlib.metadata import version
from pathlib import Path
from typing import Iterable, Iterator

from pimpmyrice import commands as c
from pimpmyrice.config_paths import SERVER_PID_FILE
from pimpmyrice.daemon_control import connect_host, connect_url, daemon_address
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.logger import logrecord_from_dict
from pimpmyrice.progress import ProgressSink, no_progress
from pimpmyrice.protocol import (
    ErrorEvent,
    EventDecoder,
    Hello,
    LogEvent,
    ProgressEvent,
    ResultEvent,
)
from pimpmyrice.results import Result
from pimpmyrice.utils import is_locked

log = logging.getLogger(__name__)

COMMAND_ROUTE = "/v1/command"
_RESTART_HINT = "run `pimp daemon restart`"


async def dispatch(
    command: c.Command, progress: ProgressSink = no_progress
) -> Result | None:
    """
    Run a command and return its result.

    When a process holds the daemon's lock, the daemon runs the command and
    its logs replay here. Otherwise a ThemeManager runs it in this process.

    Args:
        command (Command): The command.
        progress (ProgressSink): Gets each module's progress during an apply.

    Returns:
        Result | None: The command's result.
    """
    if is_locked(SERVER_PID_FILE)[0]:
        host, port = daemon_address()
        return send(absolute_paths(command), progress, host, port)

    from pimpmyrice.execute import execute
    from pimpmyrice.theme import ThemeManager

    return await execute(ThemeManager(), command, progress)


def absolute_paths(command: c.Command) -> c.Command:
    """
    Resolve a command's relative paths against this working directory.

    The daemon runs in its own working directory.

    Args:
        command (Command): The command.

    Returns:
        Command: A copy with absolute image, output and clone paths.
    """
    match command:
        case c.Gen():
            images = [
                image
                if image.startswith(("http://", "https://"))
                else str(Path(image).absolute())
                for image in command.images
            ]
            return command.model_copy(update={"images": images})
        case c.ThemeExport():
            out_dir = str(Path(command.out_dir).absolute())
            return command.model_copy(update={"out_dir": out_dir})
        case c.ModuleClone() if command.out:
            return command.model_copy(update={"out": str(Path(command.out).absolute())})
    return command


def send(
    command: c.Command, progress: ProgressSink, host: str, port: int
) -> Result | None:
    """
    Post a command to the daemon and read its events.

    Args:
        command (Command): The command, with absolute paths.
        progress (ProgressSink): Gets each module's progress.
        host (str): Host the daemon binds.
        port (int): Port the daemon binds.

    Returns:
        Result | None: The command's result.
    """
    body = json.dumps(
        {"version": version("pimpmyrice"), "command": command.model_dump(mode="json")}
    ).encode()
    return read_events(_post(host, port, body), progress)


def _post(host: str, port: int, body: bytes) -> Iterator[bytes]:
    url = connect_url(host, port)
    log.debug(f"connecting to {url}")
    try:
        # by address, so the Host header passes the daemon's host check
        # whatever name it was started with
        address = socket.getaddrinfo(connect_host(host), port, type=socket.SOCK_STREAM)[
            0
        ][4][0]
    except OSError:
        raise Exception(f"the daemon is running but {url} does not resolve") from None
    connection = http.client.HTTPConnection(str(address), port, timeout=5)
    try:
        try:
            connection.request(
                "POST",
                COMMAND_ROUTE,
                body=body,
                headers={"Content-Type": "application/json"},
            )
            # commands can run for minutes, so only connecting has a timeout
            if connection.sock is not None:
                connection.sock.settimeout(None)
            response = connection.getresponse()
        except OSError:
            # The daemon holds its lock, so it is alive. Running the command
            # here as well could apply two themes at once.
            raise Exception(
                f"the daemon is running but not reachable at {url}"
            ) from None

        if response.status == 404:
            raise Exception(f"the daemon is older than this pimp: {_RESTART_HINT}")
        if response.status != 200:
            detail = response.read().decode(errors="replace")
            raise Exception(f"the daemon returned status {response.status}: {detail}")

        while chunk := response.read1(65536):
            yield chunk
    finally:
        connection.close()


def read_events(chunks: Iterable[bytes], progress: ProgressSink) -> Result | None:
    """
    Read a command's events: replay its logs, pass on its progress.

    Args:
        chunks (Iterable[bytes]): The response body, in chunks of any size.
        progress (ProgressSink): Gets each module's progress.

    Returns:
        Result | None: The command's result.

    Raises:
        Exception: The command's error, a daemon that runs another core
            version, or a stream that ends without a result.
    """
    decoder = EventDecoder()
    mine = version("pimpmyrice")
    for chunk in chunks:
        for event in decoder.feed(chunk):
            match event:
                case Hello():
                    if event.version != mine:
                        raise Exception(
                            f"the daemon runs pimpmyrice {event.version} and this "
                            f"pimp {mine}: {_RESTART_HINT}"
                        )
                case LogEvent():
                    record = logrecord_from_dict(event.record)
                    if record.levelno >= log.getEffectiveLevel():
                        log.handle(record)
                case ProgressEvent():
                    progress(event.progress)
                case ResultEvent():
                    return event.result
                case ErrorEvent():
                    raise CommandFailed(event.message, event.result)
    decoder.close()
    raise Exception("the daemon closed the connection before the command finished")

"""
Run a command in the daemon when one runs, here otherwise.
"""

from __future__ import annotations

import http.client
import json
import logging
from importlib.metadata import version
from pathlib import Path
from typing import Iterable, Iterator

from pimpmyrice import commands as c
from pimpmyrice.config_paths import SERVER_PID_FILE
from pimpmyrice.daemon_control import (
    connect_host,
    connect_url,
    daemon_address,
    read_token,
    version_mismatch,
)
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.logger import logrecord_from_dict
from pimpmyrice.progress import ProgressSink, no_progress
from pimpmyrice.protocol import (
    ErrorEvent,
    EventDecoder,
    Hello,
    LogEvent,
    ProgressEvent,
    QueuedEvent,
    ResultEvent,
)
from pimpmyrice.results import Result
from pimpmyrice.uploads import UPLOAD_PREFIX
from pimpmyrice.utils import is_locked

log = logging.getLogger(__name__)

COMMAND_ROUTE = "/v1/command"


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
                if image.startswith(("http://", "https://", UPLOAD_PREFIX))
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
        {
            "version": version("pimpmyrice"),
            "source": "cli",
            "command": command.model_dump(mode="json"),
        }
    ).encode()
    return read_events(_post(host, port, body, read_token()), progress)


def _post(host: str, port: int, body: bytes, token: str) -> Iterator[bytes]:
    url = connect_url(host, port)
    log.debug(f"connecting to {url}")
    connection = http.client.HTTPConnection(connect_host(host), port, timeout=5)
    try:
        try:
            connection.connect()
            # the address it reached, so the Host header passes the daemon's
            # host check whatever name the daemon was started with
            peer = str(connection.sock.getpeername()[0])
            host_header = f"[{peer}]:{port}" if ":" in peer else f"{peer}:{port}"
            connection.request(
                "POST",
                COMMAND_ROUTE,
                body=body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Host": host_header,
                },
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
                        raise Exception(version_mismatch(event.version, mine))
                case QueuedEvent():
                    log.info(f"waiting for {', '.join(event.ahead)}")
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

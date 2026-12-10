"""
Run a command in the daemon when one runs, here otherwise.
"""

from __future__ import annotations

import http.client
import json
import logging
from importlib.metadata import version
from pathlib import Path
from typing import Generator, Iterable

from pimpmyrice import commands as c
from pimpmyrice import daemon_control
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
    UPLOAD_PREFIX,
    DaemonHello,
    ErrorEvent,
    EventDecoder,
    Hello,
    LogEvent,
    ProgressEvent,
    QueuedEvent,
    ResultEvent,
)
from pimpmyrice.results import Result
from pimpmyrice.utils import is_locked

log = logging.getLogger(__name__)

COMMAND_ROUTE = "/v1/command"
HELLO_ROUTE = "/v1/hello"


class VersionMismatch(Exception):
    """The daemon runs another core version, and refused the command."""

    def __init__(self, daemon_version: str) -> None:
        super().__init__(version_mismatch(daemon_version, version("pimpmyrice")))
        self.daemon_version = daemon_version


class Unreachable(Exception):
    """Connecting to the daemon failed, so it got nothing."""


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
    # between two daemons of a restart, the command would run here
    daemon_control.wait_for_restart()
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

    A daemon of another core version refuses the command. If it is idle,
    `pimp` restarts it with this core and sends the command again.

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
    try:
        return _send(body, progress, host, port)
    except VersionMismatch as mismatch:
        restart_for_version(mismatch.daemon_version)
    except Unreachable:
        # another pimp may be restarting the daemon, or has moved it
        restarted = daemon_control.wait_for_restart()
        current = daemon_control.status()
        if not restarted and (current.host, current.port) in (
            (host, port),
            (None, None),
        ):
            raise
    # the daemon refused the command or never got it, so it runs once
    return _send(body, progress, *daemon_address())


def _send(body: bytes, progress: ProgressSink, host: str, port: int) -> Result | None:
    chunks = _post(host, port, body)
    try:
        return read_events(chunks, progress)
    finally:
        chunks.close()


def restart_for_version(daemon_version: str) -> None:
    """
    Restart a daemon of another core version with this one, unless another
    `pimp` did that first.

    Args:
        daemon_version (str): The version the daemon reported.

    Returns:
        None

    Raises:
        Exception: If the daemon runs or queues commands, which a restart
            would end, or the restart fails.
    """
    mine = version("pimpmyrice")
    # one pimp restarts at a time; the others find the new daemon
    with daemon_control.restarting():
        current = daemon_control.status()
        if current.version == mine:
            return
        if current.running and not _idle(current.host, current.port):
            raise Exception(
                version_mismatch(current.version or daemon_version, mine, busy=True)
            )
        daemon_control.restart_in_background()
    log.info(f"restarted the daemon to load pimpmyrice {mine}")


def _idle(host: str | None, port: int | None) -> bool:
    """Whether the daemon has nothing running or queued. False when unsure."""
    if host is None or port is None:
        return False
    try:
        connection, response = _open(host, port, "GET", HELLO_ROUTE, None)
        try:
            return DaemonHello.model_validate_json(response.read()).idle
        finally:
            connection.close()
    except Exception as exc:
        log.debug("could not ask the daemon whether it is idle", exc_info=exc)
        return False


def _open(
    host: str, port: int, method: str, route: str, body: bytes | None
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    """
    Send a request to the daemon, with its token.

    Args:
        host (str): Host the daemon binds.
        port (int): Port the daemon binds.
        method (str): "GET" or "POST".
        route (str): Path, such as "/v1/hello".
        body (bytes | None): JSON body.

    Returns:
        tuple: The open connection, for the caller to close, and the
            response, whose status is 200. A POST's response has no timeout.

    Raises:
        Unreachable: If connecting fails.
        Exception: If the request fails, or the daemon answers another
            status.
    """
    url = connect_url(host, port)
    log.debug(f"connecting to {url}")
    connection = http.client.HTTPConnection(connect_host(host), port, timeout=5)
    try:
        try:
            connection.connect()
        except OSError:
            # The daemon holds its lock, so it is alive. Running the command
            # here as well could apply two themes at once.
            raise Unreachable(
                f"the daemon is running but not reachable at {url}"
            ) from None
        try:
            # the address it reached, so the Host header passes the daemon's
            # host check whatever name the daemon was started with
            peer = str(connection.sock.getpeername()[0])
            host_header = f"[{peer}]:{port}" if ":" in peer else f"{peer}:{port}"
            headers = {
                "Authorization": f"Bearer {read_token()}",
                "Host": host_header,
            }
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection.request(method, route, body=body, headers=headers)
            # commands can run for minutes, so only connecting has a timeout
            if method == "POST" and connection.sock is not None:
                connection.sock.settimeout(None)
            response = connection.getresponse()
        except OSError as exc:
            # the daemon may have got the command, so it is not sent again
            raise Exception(
                f"lost the connection to the daemon at {url}: {exc}"
            ) from None

        if response.status != 200:
            detail = response.read().decode(errors="replace")
            raise Exception(f"the daemon returned status {response.status}: {detail}")
    except BaseException:
        connection.close()
        raise
    return connection, response


def _post(host: str, port: int, body: bytes) -> Generator[bytes, None, None]:
    connection, response = _open(host, port, "POST", COMMAND_ROUTE, body)
    try:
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
                        raise VersionMismatch(event.version)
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

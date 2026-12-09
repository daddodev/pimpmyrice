"""
Start, stop and inspect the daemon.

This module imports none of the daemon's dependencies, so `pimp daemon`
works, and says what to install, without the daemon extra.
"""

from __future__ import annotations

import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from importlib.metadata import version
from importlib.util import find_spec
from typing import Any, NoReturn

from pydantic import BaseModel, ConfigDict, ValidationError

from pimpmyrice.config_paths import (
    DAEMON_TOKEN_FILE,
    LOGS_DIR,
    PIMP_RUNTIME_DIR,
    SERVER_ADDRESS_FILE,
    SERVER_PID_FILE,
)
from pimpmyrice.results import DaemonStatus
from pimpmyrice.utils import is_locked

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000
DAEMON_LOG_FILE = LOGS_DIR / "daemon.log"

# the packages of the daemon extra that the daemon cannot run without
_REQUIRED = ("starlette", "uvicorn", "watchfiles")
_INSTALL_HINT = (
    "the daemon needs the daemon extra: run "
    '`uv tool install "pimpmyrice[daemon]"` or `pip install "pimpmyrice[daemon]"`'
)
RESTART_HINT = "run `pimp daemon restart`"
_ADDRESS_TIMEOUT = 2.0
_START_TIMEOUT = 15.0
_STOP_TIMEOUT = 10.0


class DaemonAddress(BaseModel):
    """The contents of `server.json`, which the daemon writes as it starts."""

    model_config = ConfigDict(strict=True)

    host: str
    port: int
    tray: bool
    pid: int
    version: str
    # a Unix timestamp
    started: float


def write_address(host: str, port: int, tray: bool) -> None:
    """
    Record where this daemon listens. The daemon calls it holding its lock.

    Args:
        host (str): Host the daemon binds.
        port (int): Port the daemon binds.
        tray (bool): Whether the daemon shows a tray icon.

    Returns:
        None
    """
    from pimpmyrice.files import write_atomic

    address = DaemonAddress(
        host=host,
        port=port,
        tray=tray,
        pid=os.getpid(),
        version=version("pimpmyrice"),
        started=time.time(),
    )
    write_atomic(SERVER_ADDRESS_FILE, address.model_dump_json())


def remove_address() -> None:
    """Remove the address file, as the daemon exits."""
    SERVER_ADDRESS_FILE.unlink(missing_ok=True)


def read_address(pid: int) -> DaemonAddress | None:
    """
    The address file of the daemon with this PID.

    Args:
        pid (int): PID of the process that holds the daemon's lock.

    Returns:
        DaemonAddress | None: The file's data, or None when it is missing,
            invalid or written by another process, such as a daemon that
            crashed or one that predates the file.
    """
    try:
        address = DaemonAddress.model_validate_json(SERVER_ADDRESS_FILE.read_bytes())
    except (OSError, ValidationError):
        return None
    return address if address.pid == pid else None


def version_mismatch(daemon_version: str, client_version: str) -> str:
    """
    The error for a daemon that runs another core version than `pimp`.

    Args:
        daemon_version (str): The daemon's core version.
        client_version (str): The client's core version.

    Returns:
        str: The message, with the restart hint.
    """
    return (
        f"the daemon runs pimpmyrice {daemon_version} and this pimp "
        f"{client_version}: {RESTART_HINT}"
    )


def read_token() -> str:
    """
    The token the daemon checks on every request.

    Returns:
        str: The token.

    Raises:
        Exception: If the file is missing or empty, as with a daemon older
            than the token.
    """
    try:
        token = DAEMON_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        token = ""
    if not token:
        raise Exception(
            f'the daemon wrote no token to "{DAEMON_TOKEN_FILE}": {RESTART_HINT}'
        )
    return token


def load_token() -> str:
    """
    The daemon's token, created on its first run and kept across restarts.

    Returns:
        str: The token.
    """
    try:
        token = read_token()
    except Exception:
        pass
    else:
        if sys.platform != "win32":
            # only this user may read it, even if the file was copied in
            os.chmod(DAEMON_TOKEN_FILE, 0o600)
        return token

    token = secrets.token_urlsafe(32)
    DAEMON_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DAEMON_TOKEN_FILE.with_name(f".{DAEMON_TOKEN_FILE.name}.{os.getpid()}.tmp")
    # a new file, so a leftover one cannot keep a wider mode
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token)
    os.replace(tmp, DAEMON_TOKEN_FILE)
    return token


def connect_host(host: str) -> str:
    """
    The host a client on this machine connects to, for a daemon bound to `host`.

    Args:
        host (str): Host the daemon binds. A wildcard address means loopback.

    Returns:
        str: Host name or address.
    """
    if host in ("", "0.0.0.0"):
        return "127.0.0.1"
    if host == "::":
        return "::1"
    return host


def connect_url(host: str, port: int) -> str:
    """
    The URL a client on this machine uses to reach a daemon.

    Args:
        host (str): Host the daemon binds.
        port (int): Port the daemon binds.

    Returns:
        str: Base URL, such as "http://127.0.0.1:5000".
    """
    host = connect_host(host)
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{port}"


def daemon_address() -> tuple[str, int]:
    """
    Where the running daemon listens.

    A starting daemon takes its lock before it writes the address file, so
    this waits briefly for the file. It never guesses an address: another
    daemon could listen there.

    Returns:
        tuple[str, int]: Host and port from the address file.

    Raises:
        Exception: If the daemon writes no address within 2 seconds, as the
            old pimp-daemon never does.
    """
    deadline = time.monotonic() + _ADDRESS_TIMEOUT
    while True:
        _, pid = is_locked(SERVER_PID_FILE)
        address = read_address(pid)
        if address is not None:
            return address.host, address.port
        if time.monotonic() >= deadline:
            raise Exception(
                f"the daemon (pid {pid}) has written no address: "
                f"if it is the old pimp-daemon, {RESTART_HINT}"
            )
        time.sleep(0.05)


def status() -> DaemonStatus:
    """
    Whether the daemon runs, with its PID, address, version and uptime.

    Returns:
        DaemonStatus: The daemon's state.
    """
    running, pid = is_locked(SERVER_PID_FILE)
    if not running:
        return DaemonStatus(running=False)

    address = read_address(pid)
    if address is None:
        return DaemonStatus(running=True, pid=pid or None)
    return DaemonStatus(
        running=True,
        pid=pid,
        host=address.host,
        port=address.port,
        version=address.version,
        uptime=max(0.0, time.time() - address.started),
    )


def daemon_argv(host: str, port: int, tray: bool, verbose: bool) -> list[str]:
    """
    The command that runs the daemon with this interpreter.

    Args:
        host (str): Host to bind.
        port (int): Port to bind.
        tray (bool): Whether to show the tray icon.
        verbose (bool): Whether to log at debug level.

    Returns:
        list[str]: The command line.
    """
    # The child gets this process's import path: nix wraps pimp in a script
    # that sets sys.path itself, so the bare interpreter would not find
    # pimpmyrice. -P keeps the working directory off the path.
    paths = [path for path in sys.path if path]
    bootstrap = (
        f"import sys; sys.path[:0] = {paths!r}; "
        "from pimpmyrice.daemon.__main__ import main; main()"
    )
    argv = [sys.executable, "-P", "-c", bootstrap, "--host", host]
    argv += ["--port", str(port)]
    if not tray:
        argv.append("--no-tray")
    if verbose:
        argv.append("--verbose")
    return argv


def _check_can_start() -> None:
    running, pid = is_locked(SERVER_PID_FILE)
    if running:
        raise Exception(f"the daemon is already running (pid {pid})")
    if any(find_spec(package) is None for package in _REQUIRED):
        raise Exception(_INSTALL_HINT)


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((connect_host(host), port), timeout=0.5):
            return True
    except OSError:
        return False


def start(host: str, port: int, tray: bool, verbose: bool) -> DaemonStatus:
    """
    Start the daemon in the background and wait until it accepts connections.

    Its output goes to `DAEMON_LOG_FILE`, which each start overwrites.

    Args:
        host (str): Host to bind.
        port (int): Port to bind.
        tray (bool): Whether to show the tray icon.
        verbose (bool): Whether to log at debug level.

    Returns:
        DaemonStatus: The started daemon.

    Raises:
        Exception: If it already runs, the daemon extra is missing, or it
            exits or does not answer within 15 seconds.
    """
    _check_can_start()
    PIMP_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    detach: dict[str, Any]
    if sys.platform == "win32":
        detach = {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.DETACHED_PROCESS
        }
    else:
        detach = {"start_new_session": True}
    with open(DAEMON_LOG_FILE, "wb") as output:
        process = subprocess.Popen(
            daemon_argv(host, port, tray, verbose),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            **detach,
        )

    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise Exception(
                f"the daemon exited with status {process.returncode}, "
                f'see "{DAEMON_LOG_FILE}"'
            )
        current = status()
        # A concurrent start can have launched the daemon that holds the lock,
        # on another address; this child then exits. The PIDs cannot tell:
        # on Windows a venv's python.exe runs the interpreter as a child.
        if current.host == host and current.port == port and _reachable(host, port):
            return current
        time.sleep(0.1)
    raise Exception(
        f'the daemon did not start in {_START_TIMEOUT:.0f} s, see "{DAEMON_LOG_FILE}"'
    )


def run_foreground(host: str, port: int, tray: bool, verbose: bool) -> NoReturn:
    """
    Replace this process with the daemon.

    Args:
        host (str): Host to bind.
        port (int): Port to bind.
        tray (bool): Whether to show the tray icon.
        verbose (bool): Whether to log at debug level.
    """
    _check_can_start()
    argv = daemon_argv(host, port, tray, verbose)
    if sys.platform == "win32":
        # Windows has no exec: os.execv starts a new process and exits
        sys.exit(subprocess.call(argv))
    os.execv(argv[0], argv)


def stop() -> int:
    """
    Stop the daemon and wait until it releases its lock.

    Returns:
        int: The PID of the stopped daemon.

    Raises:
        Exception: If it does not run, is still starting, or does not stop
            within 10 seconds.
    """
    running, pid = is_locked(SERVER_PID_FILE)
    if not running:
        raise Exception("the daemon is not running")
    # is_locked returns pid 0 while the daemon is still writing its PID;
    # os.kill(0, ...) would signal this whole process group
    if pid <= 0:
        raise Exception("the daemon is starting, try again")

    os.kill(pid, signal.SIGTERM)

    deadline = time.monotonic() + _STOP_TIMEOUT
    while time.monotonic() < deadline:
        if not is_locked(SERVER_PID_FILE)[0]:
            return pid
        time.sleep(0.1)
    raise Exception(f"the daemon (pid {pid}) did not stop in {_STOP_TIMEOUT:.0f} s")


def previous_settings() -> tuple[str, int, bool]:
    """
    The host, port and tray setting of the running daemon, for a restart.

    Returns:
        tuple[str, int, bool]: The running daemon's settings, or the defaults.
    """
    _, pid = is_locked(SERVER_PID_FILE)
    address = read_address(pid)
    if address is None:
        return DEFAULT_HOST, DEFAULT_PORT, True
    return address.host, address.port, address.tray

"""
Start, stop and inspect the daemon, directly or through its systemd user
unit or LaunchAgent, start it at login, and make the link that pairs a device
with it.

This module imports none of the daemon's dependencies, so `pimp daemon`
works, and says what to install, without the daemon extra.
"""

from __future__ import annotations

import http.client
import ipaddress
import logging
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NoReturn
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from pimpmyrice.config_paths import (
    DAEMON_RESTART_LOCK,
    DAEMON_TOKEN_FILE,
    HOME_DIR,
    LOGS_DIR,
    OS_CONFIG_DIR,
    PIMP_RUNTIME_DIR,
    SERVER_ADDRESS_FILE,
    SERVER_PID_FILE,
    TESTING,
)
from pimpmyrice.results import DaemonStatus
from pimpmyrice.utils import Lock, is_locked

if TYPE_CHECKING:
    from pimpmyrice.config_file import DaemonConfig

log = logging.getLogger(__name__)

DAEMON_LOG_FILE = LOGS_DIR / "daemon.log"
# The systemd user unit that packages ship. Tests use another name, so they
# never reach the user's daemon.
UNIT = "pimpmyrice-testing.service" if TESTING else "pimpmyrice.service"
# The unit `pimp daemon enable` writes for an install without a packaged one.
# Under PIMP_TESTING it lands in the test home, where systemd never reads it.
USER_UNIT_FILE = OS_CONFIG_DIR / "systemd" / "user" / UNIT
# The value under this HKEY_CURRENT_USER key that starts the daemon at login
# on Windows. Tests use another name, so they never touch the user's value.
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "PimpMyRice-testing" if TESTING else "PimpMyRice"
# Where Windows records that the user turned a Run entry off, in Task Manager's
# Startup tab or in Settings, as a binary value of the same name. It keeps the
# Run value itself.
STARTUP_APPROVED_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)
# The LaunchAgent `pimp daemon enable` writes on macOS. Under PIMP_TESTING its
# plist lands in the test home, which launchd never reads at login;
# `launchctl bootstrap` loads it from any path.
AGENT_LABEL = "com.pimpmyrice.daemon-testing" if TESTING else "com.pimpmyrice.daemon"
AGENT_FILE = HOME_DIR / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"

# the packages of the daemon extra that the daemon cannot run without
_REQUIRED = ("starlette", "uvicorn", "watchfiles")
_INSTALL_HINT = (
    # PyApp sets PYAPP; its executables bundle the extra
    "this pimp executable lacks the daemon extra: download it again from "
    "https://github.com/daddodev/pimpmyrice/releases"
    if "PYAPP" in os.environ
    else "the daemon needs the daemon extra: run "
    '`uv tool install "pimpmyrice[daemon]"` or `pip install "pimpmyrice[daemon]"`'
)
RESTART_HINT = "run `pimp daemon restart`"
SHUTDOWN_ROUTE = "/v1/shutdown"
_ADDRESS_TIMEOUT = 2.0
_START_TIMEOUT = 15.0
_STOP_TIMEOUT = 10.0
# long enough for another pimp to stop the daemon and start the next one
_RESTART_WAIT = _STOP_TIMEOUT + _START_TIMEOUT + 5.0


class DaemonAddress(BaseModel):
    """The contents of `server.json`, which the daemon writes as it starts."""

    model_config = ConfigDict(strict=True)

    host: str
    port: int
    pid: int
    version: str
    # a Unix timestamp
    started: float


def write_address(host: str, port: int) -> None:
    """
    Record where this daemon listens. The daemon calls it holding its lock.

    Args:
        host (str): Host the daemon binds.
        port (int): Port the daemon binds.

    Returns:
        None
    """
    from pimpmyrice.files import write_atomic

    address = DaemonAddress(
        host=host,
        port=port,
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


def version_mismatch(
    daemon_version: str, client_version: str, busy: bool = False
) -> str:
    """
    The error for a daemon that runs another core version than `pimp`.

    Args:
        daemon_version (str): The daemon's core version.
        client_version (str): The client's core version.
        busy (bool): Whether the daemon was running or queueing commands, so
            `pimp` did not restart it.

    Returns:
        str: The message, with what to do.
    """
    versions = (
        f"the daemon runs pimpmyrice {daemon_version} and this pimp {client_version}"
    )
    if busy:
        return f"{versions}, and it is busy: retry once it is done"
    return f"{versions}: {RESTART_HINT}"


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


def reset_token(config: DaemonConfig) -> DaemonStatus | None:
    """
    Replace the token: stop a running daemon, remove the token and start the
    next daemon, through its unit when the unit is in use, which makes a new
    one. Every device has to pair again.

    The token goes only once no daemon runs, so a daemon that does not stop
    keeps the token file that matches it.

    Args:
        config (DaemonConfig): Settings for a detached daemon, read before
            the token goes. The unit's daemon reads them itself.

    Returns:
        DaemonStatus | None: The new daemon, or None when none ran: the next
            one to start makes the token.

    Raises:
        Exception: If the daemon does not stop, or another one holds its
            lock, which keeps the old token, or the next one does not start.
    """
    with restarting():
        running = is_locked(SERVER_PID_FILE)[0]
        state = unit_state() if running else None
        if state == "active" and sys.platform == "darwin":
            _stop_agent_daemon()
        elif state == "active":
            # systemctl returns once the daemon is gone
            _systemctl("stop")
        elif running:
            stop_process()
        try:
            # a daemon reads the token only once it holds this lock
            with Lock(SERVER_PID_FILE):
                DAEMON_TOKEN_FILE.unlink(missing_ok=True)
        except Exception as exc:
            raise Exception(
                f"could not remove the token, so it still pairs: {exc}"
            ) from None
        if not running:
            return None
        if state is not None:
            return start_unit()
        return start_detached(config.host, config.port, config.tray, verbose=False)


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
        str: Base URL, such as "http://127.0.0.1:5123".
    """
    return _http_url(connect_host(host), port)


def _http_url(address: str, port: int) -> str:
    if ":" in address:
        address = f"[{address}]"
    return f"http://{address}:{port}"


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
    Whether the daemon runs, with its PID, address, version and uptime, and
    whether it starts at login.

    Returns:
        DaemonStatus: The daemon's state.
    """
    return _with_login(_process_status())


def _with_login(current: DaemonStatus) -> DaemonStatus:
    return current.model_copy(update={"login": starts_at_login()})


def _process_status() -> DaemonStatus:
    # status() without the login entry, which can cost a systemctl call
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


def _check_not_running() -> None:
    running, pid = is_locked(SERVER_PID_FILE)
    if running:
        raise Exception(f"the daemon is already running (pid {pid})")


def _check_can_start() -> None:
    _check_not_running()
    if any(find_spec(package) is None for package in _REQUIRED):
        raise Exception(_INSTALL_HINT)


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((connect_host(host), port), timeout=0.5):
            return True
    except OSError:
        return False


def start_detached(host: str, port: int, tray: bool, verbose: bool) -> DaemonStatus:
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
    return _wait_until_serving(process, host, port, f'see "{DAEMON_LOG_FILE}"')


def _wait_until_serving(
    process: subprocess.Popen[bytes], host: str, port: int, hint: str
) -> DaemonStatus:
    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise Exception(
                f"the daemon exited with status {process.returncode}, {hint}"
            )
        current = _process_status()
        # A concurrent start can have launched the daemon that holds the lock,
        # on another address; this child then exits. The PIDs cannot tell:
        # on Windows a venv's python.exe runs the interpreter as a child.
        if current.host == host and current.port == port and _reachable(host, port):
            return _with_login(current)
        time.sleep(0.1)
    raise Exception(f"the daemon did not start in {_START_TIMEOUT:.0f} s, {hint}")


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
        if sys.__stderr__ is None:
            # pythonw has no console, and the daemon's output would be lost
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            with open(DAEMON_LOG_FILE, "wb") as output:
                sys.exit(
                    subprocess.call(
                        argv,
                        stdin=subprocess.DEVNULL,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                    )
                )
        sys.exit(subprocess.call(argv))
    os.execv(argv[0], argv)


def restart_foreground(host: str, port: int, tray: bool, verbose: bool) -> int:
    """
    Stop the daemon if it runs, past its unit, start the next one in this
    terminal and wait until it exits.

    The restart lock holds until the new daemon accepts connections, so
    the daemon runs as a child: exec, as `run_foreground` does, would drop
    the lock before then.

    Args:
        host (str): Host to bind.
        port (int): Port to bind.
        tray (bool): Whether to show the tray icon.
        verbose (bool): Whether to log at debug level.

    Returns:
        int: The daemon's exit status, or 128 plus the number of the
            signal that ended it, as a shell reports it.

    Raises:
        Exception: If the old daemon does not stop, the daemon extra is
            missing, or the new one exits or does not answer within 15
            seconds.
    """
    process: subprocess.Popen[bytes] | None = None
    terminated = False

    def forward(_signum: int, _frame: object) -> None:
        # SIGTERM for pimp stops the daemon too, as it would after exec
        nonlocal terminated
        terminated = True
        if process is not None:
            process.terminate()

    previous = signal.signal(signal.SIGTERM, forward)
    try:
        with restarting():
            if is_locked(SERVER_PID_FILE)[0]:
                stop_process()
            _check_can_start()
            if terminated:
                return 128 + signal.SIGTERM
            process = subprocess.Popen(daemon_argv(host, port, tray, verbose))
            if terminated:
                # it came while the child started, before `process` named it
                process.terminate()
            try:
                _wait_until_serving(process, host, port, "see its output above")
            except BaseException:
                process.terminate()
                raise
        while True:
            try:
                code = process.wait()
            except KeyboardInterrupt:
                # the terminal sent Ctrl+C to the daemon too, which shuts down
                continue
            return 128 - code if code < 0 else code
    finally:
        # None: the handler was set outside Python
        signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)


def stop() -> int:
    """
    Stop the daemon and wait until it releases its lock. While its systemd
    unit runs, the unit stops it. A LaunchAgent's daemon gets SIGTERM like
    any other, its clean exit keeps the agent from restarting it, and the
    stop waits until launchd sees the job end. A restart running meanwhile
    finishes first, since a reset holds the daemon's lock itself for a
    moment.

    Returns:
        int: The PID of the stopped daemon, 0 for a unit still starting it.

    Raises:
        Exception: If it does not run, is still starting, or does not stop
            within 10 seconds, or, for a LaunchAgent, launchd still shows
            its process 10 seconds later.
    """
    with restarting():
        state = unit_state()
        if state == "active" and sys.platform == "darwin":
            return _stop_agent_daemon()
        if state == "active":
            pid = is_locked(SERVER_PID_FILE)[1]
            # systemctl returns once the daemon is gone
            _systemctl("stop")
            return pid
        return stop_process()


def stop_process() -> int:
    """
    Stop the daemon, past its systemd unit, and wait until it releases its
    lock.

    On Linux and macOS it sends SIGTERM. Windows has no such signal: os.kill
    there is TerminateProcess, which leaves the module commands of a running
    apply behind. So on Windows it asks the daemon to stop through
    `POST /v1/shutdown`, and terminates it only when the request fails or
    the daemon does not stop within 10 seconds.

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

    if sys.platform == "win32" and request_shutdown(pid):
        if _wait_for_exit():
            return pid
        log.warning(
            f"the daemon (pid {pid}) did not stop in {_STOP_TIMEOUT:.0f} s, "
            "terminating it"
        )

    os.kill(pid, signal.SIGTERM)
    if _wait_for_exit():
        return pid
    raise Exception(f"the daemon (pid {pid}) did not stop in {_STOP_TIMEOUT:.0f} s")


def _wait_for_exit() -> bool:
    """Wait up to the stop timeout for the daemon to release its lock."""
    deadline = time.monotonic() + _STOP_TIMEOUT
    while time.monotonic() < deadline:
        if not is_locked(SERVER_PID_FILE)[0]:
            return True
        time.sleep(0.1)
    return False


def request_shutdown(pid: int) -> bool:
    """
    Ask the daemon to stop through `POST /v1/shutdown`, as SIGTERM would.

    Args:
        pid (int): PID of the process that holds the daemon's lock.

    Returns:
        bool: Whether the daemon accepted. It exits once its commands end.
    """
    address = read_address(pid)
    if address is None:
        return False
    connection = http.client.HTTPConnection(
        connect_host(address.host), address.port, timeout=5
    )
    try:
        connection.connect()
        # the address it reached, so the Host header passes the daemon's
        # host check whatever name the daemon was started with
        peer = str(connection.sock.getpeername()[0])
        headers = {
            "Authorization": f"Bearer {read_token()}",
            "Host": f"[{peer}]:{address.port}"
            if ":" in peer
            else f"{peer}:{address.port}",
        }
        connection.request("POST", SHUTDOWN_ROUTE, headers=headers)
        status = connection.getresponse().status
    except Exception as exc:
        log.debug("could not ask the daemon to stop", exc_info=exc)
        return False
    finally:
        connection.close()
    if status != 202:
        log.debug(f"the daemon answered the shutdown with status {status}")
    return status == 202


def restarting() -> Lock:
    """
    The lock a restart holds, from stopping the daemon until the next one
    answers. `pimp` commands sent meanwhile wait for it, instead of failing
    to connect or running without the daemon.

    Returns:
        Lock: The lock, which waits up to 30 seconds for another restart.
    """
    PIMP_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    return Lock(DAEMON_RESTART_LOCK, wait=_RESTART_WAIT)


def wait_for_restart() -> bool:
    """
    Wait until no restart runs.

    Returns:
        bool: Whether one ran.
    """
    if not is_locked(DAEMON_RESTART_LOCK)[0]:
        return False
    with restarting():
        pass
    return True


# --- the systemd unit ---

UnitState = Literal["active", "enabled"]


def unit_state() -> UnitState | None:
    """
    Whether the daemon's systemd user unit, or its LaunchAgent on macOS, is
    in use.

    Returns:
        UnitState | None: "active" while the unit runs, starts, stops or
            waits to restart the daemon, or the agent runs it, "enabled" when
            the unit is enabled or the agent loaded but neither runs it, and
            None when there is no such unit or agent, or when this process
            is the unit's main process or the agent's job, as their own
            `pimp daemon start` is.
    """
    if sys.platform == "darwin":
        return _agent_state()
    if not sys.platform.startswith("linux"):
        return None
    properties = _unit_properties(
        "LoadState", "ActiveState", "UnitFileState", "MainPID"
    )
    if properties is None or properties.get("LoadState") != "loaded":
        return None
    # The unit's own `pimp daemon start` runs the daemon itself. The control
    # group cannot tell it apart: programs that module commands started, and
    # a `pimp` they run, are in the unit's group too.
    if properties.get("MainPID") == str(os.getpid()):
        return None
    if properties.get("ActiveState") in (
        "active",
        "activating",
        "reloading",
        "deactivating",
    ):
        return "active"
    if properties.get("UnitFileState") in ("enabled", "enabled-runtime"):
        return "enabled"
    return None


def _unit_properties(*names: str) -> dict[str, str] | None:
    """
    Properties of the daemon's unit, from `systemctl --user show`.

    Returns:
        dict[str, str] | None: Each property's value, or None without
            systemd or a user manager, as in an ssh session.
    """
    try:
        shown = subprocess.run(
            ["systemctl", "--user", "show", UNIT, f"--property={','.join(names)}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if shown.returncode != 0:
        return None
    properties: dict[str, str] = {}
    for line in shown.stdout.splitlines():
        key, _, value = line.partition("=")
        properties[key] = value
    return properties


def _systemctl(
    action: Literal["start", "stop", "restart", "enable", "disable"],
    now: bool = False,
) -> None:
    argv = ["systemctl", "--user", action] + (["--now"] if now else []) + [UNIT]
    done = subprocess.run(argv, capture_output=True, text=True)
    if done.returncode != 0:
        raise Exception(f"`{' '.join(argv)}` failed: {done.stderr.strip()}")


def _reload_units() -> None:
    argv = ["systemctl", "--user", "daemon-reload"]
    done = subprocess.run(argv, capture_output=True, text=True)
    if done.returncode != 0:
        raise Exception(f"`{' '.join(argv)}` failed: {done.stderr.strip()}")


def start_unit() -> DaemonStatus:
    """
    Start the daemon's unit or LaunchAgent and wait until its daemon accepts
    connections.

    Returns:
        DaemonStatus: The started daemon.

    Raises:
        Exception: If a daemon already runs, systemctl or launchctl fails,
            or the daemon does not answer within 15 seconds.
    """
    _check_not_running()
    _start_service(restart=False)
    return _wait_for_unit(None)


def restart_unit(state: UnitState) -> DaemonStatus:
    """
    Restart the daemon's unit or LaunchAgent, or start it, and wait until
    its daemon accepts connections.

    Args:
        state (UnitState): The unit's state. A daemon that runs while the
            unit does not was started outside it, and stops first.

    Returns:
        DaemonStatus: The new daemon.

    Raises:
        Exception: If systemctl or launchctl fails, or the daemon does not
            answer within 15 seconds.
    """
    running, pid = is_locked(SERVER_PID_FILE)
    if running and state != "active":
        stop_process()
    _start_service(restart=True)
    return _wait_for_unit(pid or None)


def _start_service(restart: bool) -> None:
    if sys.platform == "darwin":
        # -k ends a running daemon first
        _launchctl("kickstart", *(["-k"] if restart else []), _agent_target())
    else:
        _systemctl("restart" if restart else "start")


def _wait_for_unit(previous_pid: int | None) -> DaemonStatus:
    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        current = _process_status()
        if (
            current.pid not in (None, previous_pid)
            and current.host is not None
            and current.port is not None
            and _reachable(current.host, current.port)
        ):
            return _with_login(current)
        time.sleep(0.1)
    hint = (
        f'see "{DAEMON_LOG_FILE}"'
        if sys.platform == "darwin"
        else f"see `journalctl --user -u {UNIT}`"
    )
    raise Exception(f"the daemon did not start in {_START_TIMEOUT:.0f} s, {hint}")


def restart_in_background(config: DaemonConfig) -> DaemonStatus:
    """
    Restart the daemon, or start it: through its unit when the unit is in
    use, detached otherwise.

    Args:
        config (DaemonConfig): Settings for a detached daemon. The unit's
            daemon reads them from config.yaml itself.

    Returns:
        DaemonStatus: The new daemon.
    """
    state = unit_state()
    if state is not None:
        return restart_unit(state)
    return restart_detached(config.host, config.port, config.tray, verbose=False)


def restart_detached(host: str, port: int, tray: bool, verbose: bool) -> DaemonStatus:
    """
    Stop the daemon if it runs, past its unit, and start the next one
    detached. The caller holds `restarting()`.

    Args:
        host (str): Host to bind.
        port (int): Port to bind.
        tray (bool): Whether to show the tray icon.
        verbose (bool): Whether to log at debug level.

    Returns:
        DaemonStatus: The new daemon.
    """
    if is_locked(SERVER_PID_FILE)[0]:
        stop_process()
    return start_detached(host, port, tray, verbose)


# --- starting at login ---

# Windows skips a Run command line longer than this.
_RUN_MAX = 260
_UNIT_MARKER = "# Written by `pimp daemon enable`; `pimp daemon disable` removes it."
_NO_USER_MANAGER = (
    "`systemctl --user` reaches no user manager, as in an ssh session: run "
    "`pimp daemon {action}` in the graphical session"
)


def starts_at_login() -> bool:
    """
    Whether the daemon starts at login: its systemd unit is enabled on
    Linux, its Run value exists on Windows and the user did not turn it off
    in the Startup settings, or its LaunchAgent's plist exists on macOS.

    Returns:
        bool: Whether it starts at login.
    """
    if sys.platform == "win32":
        return _approved_run_value() is not None
    if sys.platform == "darwin":
        return AGENT_FILE.exists()
    if sys.platform.startswith("linux"):
        properties = _unit_properties("LoadState", "UnitFileState")
        return (
            properties is not None
            and properties.get("LoadState") == "loaded"
            and properties.get("UnitFileState") in ("enabled", "enabled-runtime")
        )
    return False


def login_entry() -> str:
    """
    What starts the daemon at login, for messages.

    Returns:
        str: The unit, the registry value or the LaunchAgent.
    """
    if sys.platform == "win32":
        return f"the value {RUN_VALUE} in HKEY_CURRENT_USER\\{RUN_KEY}"
    if sys.platform == "darwin":
        return f"the LaunchAgent {AGENT_LABEL}"
    return f"the systemd unit {UNIT}"


def enable(config: DaemonConfig) -> DaemonStatus:
    """
    Start the daemon at login, and now unless it runs.

    Args:
        config (DaemonConfig): Settings for a daemon started detached on
            Windows. The unit's daemon reads them from config.yaml itself.

    Returns:
        DaemonStatus: The daemon.

    Raises:
        Exception: When the OS refuses, as described by `_enable_unit`,
            `_enable_run_value` and `_enable_agent`, or on another OS.
    """
    if sys.platform == "win32":
        return _enable_run_value(config)
    if sys.platform == "darwin":
        return _enable_agent()
    if sys.platform.startswith("linux"):
        return _enable_unit()
    raise Exception(f"`pimp daemon enable` does not support {sys.platform}")


def disable() -> DaemonStatus:
    """
    Stop starting the daemon at login, and stop it if it runs.

    Returns:
        DaemonStatus: The daemon, stopped.

    Raises:
        Exception: When the OS refuses, as described by `_disable_unit` and
            `_disable_agent`, or on another OS.
    """
    if sys.platform == "win32":
        _set_run_value(None)
        if is_locked(SERVER_PID_FILE)[0]:
            stop()
        return status()
    if sys.platform == "darwin":
        return _disable_agent()
    if sys.platform.startswith("linux"):
        return _disable_unit()
    raise Exception(f"`pimp daemon disable` does not support {sys.platform}")


# Linux: a systemd user unit next to the user's own units


def pimp_command() -> list[str]:
    """
    The command that runs this pimp, for the unit's ExecStart and the
    LaunchAgent.

    Returns:
        list[str]: The running `pimp`, as an absolute path. A PyApp
            executable that passes its location gives it in `PYAPP`;
            otherwise, as from `python -m pimpmyrice`, this interpreter
            runs the package.
    """
    location = os.environ.get("PYAPP", "")
    if os.path.isabs(location) and os.path.isfile(location):
        return [location]
    script = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if Path(script).name == "pimp" and os.path.isfile(script):
        return [script]
    return [sys.executable, "-P", "-m", "pimpmyrice"]


def _systemd_quote(arg: str) -> str:
    # ExecStart splits on spaces and expands % specifiers
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def unit_text(command: list[str]) -> str:
    """
    The unit `pimp daemon enable` writes. Apart from ExecStart and comments,
    it matches packaging/systemd/pimpmyrice.service, which a test checks.

    Args:
        command (list[str]): The command that runs pimp.

    Returns:
        str: The unit file.
    """
    exec_start = " ".join(_systemd_quote(arg) for arg in command)
    return f"""{_UNIT_MARKER}
[Unit]
Description=PimpMyRice daemon
Documentation=https://pimpmyrice.vercel.app/docs
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart={exec_start} daemon start
Restart=on-failure
# Module commands start programs that outlive an apply, such as a bar, in
# this unit's control group. A stop ends only the daemon.
KillMode=process

[Install]
WantedBy=graphical-session.target
"""


def _is_own_unit(fragment: str) -> bool:
    try:
        return USER_UNIT_FILE.exists() and os.path.samefile(fragment, USER_UNIT_FILE)
    except OSError:
        return False


def _check_own_unit(properties: dict[str, str]) -> None:
    """
    Refuse a unit that `pimp daemon enable` did not write: one a package
    installed, a masked one, or the user's own file in its place.
    """
    load_state = properties.get("LoadState")
    fragment = properties.get("FragmentPath", "")
    if load_state == "masked":
        raise Exception(
            f"{UNIT} is masked: if a package installed it, run "
            f"`systemctl --user unmask {UNIT}` to start it at login again"
        )
    if load_state == "loaded" and fragment and not _is_own_unit(fragment):
        raise Exception(
            f'a package installed the unit "{fragment}": run '
            f"`systemctl --user unmask {UNIT}` if you masked it, and "
            f"`systemctl --user enable --now {UNIT}` if it is not enabled"
        )
    try:
        with open(USER_UNIT_FILE, encoding="utf-8") as f:
            first_line = f.readline().rstrip("\n")
    except FileNotFoundError:
        return
    except (OSError, UnicodeDecodeError):
        first_line = ""
    if first_line != _UNIT_MARKER:
        raise Exception(
            f'"{USER_UNIT_FILE}" was not written by `pimp daemon enable`: '
            "remove it, or manage it with systemctl"
        )


def _enable_unit() -> DaemonStatus:
    """
    Write the unit with this pimp's path, enable it and start it, after
    stopping a daemon started outside it.

    Raises:
        Exception: Without a user manager, for a unit `pimp daemon enable`
            did not write, or if systemctl fails or the daemon does not answer
            within 15 seconds.
    """
    from pimpmyrice.files import write_atomic

    properties = _unit_properties("LoadState", "FragmentPath")
    if properties is None:
        raise Exception(_NO_USER_MANAGER.format(action="enable"))
    _check_own_unit(properties)
    USER_UNIT_FILE.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(USER_UNIT_FILE, unit_text(pimp_command()))
    with restarting():
        _reload_units()
        state = unit_state()
        if state == "active":
            _systemctl("enable")
            return status()
        if is_locked(SERVER_PID_FILE)[0]:
            stop_process()
        _systemctl("enable", now=True)
        return _wait_for_unit(None)


def _disable_unit() -> DaemonStatus:
    """
    Disable and stop the unit, remove its file, and stop a daemon started
    outside it.

    Raises:
        Exception: Without a user manager, for a unit `pimp daemon enable`
            did not write, or if systemctl fails or the daemon does not stop
            within 10 seconds.
    """
    properties = _unit_properties("LoadState", "FragmentPath")
    if properties is None:
        raise Exception(_NO_USER_MANAGER.format(action="disable"))
    load_state = properties.get("LoadState")
    fragment = properties.get("FragmentPath", "")
    if load_state == "loaded" and fragment and not _is_own_unit(fragment):
        # a package's unit may be enabled for every user, which only a mask
        # turns off for one
        raise Exception(
            f'a package installed the unit "{fragment}": turn it off with '
            f"`systemctl --user mask {UNIT}`"
        )
    # a masked unit starts nothing, and its mask may be a link at our path
    masked = load_state == "masked"
    if not masked:
        _check_own_unit(properties)
    with restarting():
        # a unit that fails to load can still be enabled
        if not masked and (load_state == "loaded" or USER_UNIT_FILE.exists()):
            _systemctl("disable", now=True)
            if USER_UNIT_FILE.exists():
                USER_UNIT_FILE.unlink()
                _reload_units()
        if is_locked(SERVER_PID_FILE)[0]:
            stop_process()
    return status()


# Windows: a Run value


def run_command() -> str:
    """
    The command line the Run value holds: this environment's pythonw.exe,
    which has no console window, runs `pimp daemon start --detach`. A uv or
    pip install has pythonw.exe next to python.exe, and so has the PyApp
    executable's python-build-standalone.

    Returns:
        str: The command line.

    Raises:
        Exception: Without pythonw.exe, or for a line over the 260
            characters Windows runs.
    """
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    command = f'"{pythonw}" -P -m pimpmyrice daemon start --detach'
    if len(command) > _RUN_MAX:
        raise Exception(
            f"the command that would start the daemon at login has "
            f"{len(command)} characters, and Windows runs at most {_RUN_MAX}: "
            f"install pimp in a shorter path. The command: {command}"
        )
    if not pythonw.is_file():
        raise Exception(
            f'found no pythonw.exe next to "{sys.executable}", which would '
            "start the daemon without a console window"
        )
    return command


def _enable_run_value(config: DaemonConfig) -> DaemonStatus:
    """
    Write the Run value and start the daemon detached unless it runs. The
    value starts it once at login and supervises nothing, so `unit_state`
    stays None and start, stop and restart work by PID.
    """
    _set_run_value(run_command())
    if not is_locked(SERVER_PID_FILE)[0]:
        return start_detached(config.host, config.port, config.tray, verbose=False)
    return status()


def _approved_run_value() -> str | None:
    """
    The Run value, or None when it is missing or the user turned it off in
    the Startup settings, so Windows does not run it at login.
    """
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY) as key:
            approved, _ = winreg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        # no mark: the entry runs
        return str(value)
    # Task Manager writes 02 for on and 03 for off as the first byte; an odd
    # one means off
    if isinstance(approved, bytes) and approved and approved[0] & 1:
        return None
    return str(value)


def _set_run_value(command: str | None) -> None:
    """
    Write the Run value, or remove it for None. Either way the user's
    Startup setting for it goes, so the new value runs at login and a removed
    one leaves nothing behind.
    """
    if sys.platform != "win32":
        raise Exception("the Run key exists only on Windows")
    import winreg

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        if command is not None:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, RUN_VALUE)
    except FileNotFoundError:
        pass


# macOS: a LaunchAgent

_AGENT_MARKER = (
    "<!-- Written by `pimp daemon enable`; `pimp daemon disable` removes it. -->"
)
# what launchd gives an agent without a PATH of its own
_LAUNCHD_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
# $0 is pimp, or the interpreter of `python -P -m pimpmyrice` with the rest of
# that command in $@. Once it is gone, the job exits 0, which KeepAlive leaves
# down, instead of failing again every 10 seconds.
_AGENT_SCRIPT = 'test -x "$0" || exit 0; exec "$0" "$@" daemon start'


def _without_pyapp(path: str) -> str:
    """
    PATH without the Python folders the PyApp executable puts first. PyApp
    unpacks Python into `<data>/pimpmyrice/<distribution id>/<version>`, and
    the id changes with each build, so after an upgrade the new executable
    puts only its own `python/bin` before the saved older ones.
    `module_utils.command_env` (PR 2) strips the current one for module
    commands. Only these exact folders go. With
    `PYAPP_INSTALL_DIR_PIMPMYRICE` Python is in that folder instead, which
    goes too: the daemon launchd starts lacks the variable and unpacks into
    the default folder.
    """
    if "PYAPP" not in os.environ:
        return path
    # <project>/<id>/<version>/python/bin/python3
    python_bin = Path(sys.executable).parent
    override = bool(os.environ.get("PYAPP_INSTALL_DIR_PIMPMYRICE"))

    def is_bundled(entry: str) -> bool:
        folder = Path(os.path.normpath(entry))
        if override:
            return folder == python_bin
        try:
            parts = folder.relative_to(python_bin.parents[3]).parts
        except ValueError:
            return False
        return parts[2:] == python_bin.parts[-2:]

    return os.pathsep.join(e for e in path.split(os.pathsep) if not is_bundled(e))


def _agent_domain() -> str:
    # the user's GUI session, where launchd loads ~/Library/LaunchAgents
    return f"gui/{os.getuid()}"


def _agent_target() -> str:
    return f"{_agent_domain()}/{AGENT_LABEL}"


def agent_plist(command: list[str], path: str) -> str:
    """
    The LaunchAgent `pimp daemon enable` writes.

    Args:
        command (list[str]): The command that runs pimp.
        path (str): PATH for the daemon and its module commands.

    Returns:
        str: The plist, marked as written by `pimp daemon enable`.
    """
    import plistlib

    environment = {"PATH": path}
    agent: dict[str, Any] = {
        "Label": AGENT_LABEL,
        "ProgramArguments": ["/bin/sh", "-c", _AGENT_SCRIPT, *command],
        "EnvironmentVariables": environment,
        "RunAtLoad": True,
        # a crash restarts the daemon, and a clean exit leaves it down
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Interactive",
        "StandardOutPath": str(DAEMON_LOG_FILE),
        "StandardErrorPath": str(DAEMON_LOG_FILE),
    }
    if TESTING:
        # the test home is relative to the working directory, and launchd's is /
        environment["PIMP_TESTING"] = "1"
        agent["WorkingDirectory"] = str(HOME_DIR.parent.parent)
    text = plistlib.dumps(agent, sort_keys=False).decode()
    prolog, _, body = text.partition("<plist ")
    return f"{prolog}{_AGENT_MARKER}\n<plist {body}"


def _agent_info() -> dict[str, str] | None:
    """
    The top-level fields of `launchctl print` for the agent, such as
    `state`, `pid` and `path`. Apple says its output "is NOT API", so only
    these few are read.

    Returns:
        dict[str, str] | None: The fields, or None when the agent is not
            loaded or launchctl reaches no GUI session, as over ssh.
    """
    try:
        shown = subprocess.run(
            ["launchctl", "print", _agent_target()],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if shown.returncode != 0:
        return None
    fields: dict[str, str] = {}
    for line in shown.stdout.splitlines():
        # nested blocks, such as the environment, are indented further
        if line.startswith("\t") and not line.startswith("\t\t"):
            key, sep, value = line.strip().partition(" = ")
            if sep:
                fields.setdefault(key, value)
    return fields


def _agent_state() -> UnitState | None:
    info = _agent_info()
    # The agent's own `pimp daemon start` runs the daemon itself: launchd
    # starts it as the job's process, after sh execs it.
    if info is None or info.get("pid") == str(os.getpid()):
        return None
    return "active" if info.get("state") == "running" else "enabled"


def _stop_agent_daemon() -> int:
    """
    Stop the agent's daemon with SIGTERM, which leaves the agent down, and
    wait until launchd no longer shows its PID. The daemon releases its lock before
    its process exits, and `kickstart` does nothing for a job that still
    runs, so a start right after the lock went would not start it.

    Returns:
        int: The PID of the stopped daemon.

    Raises:
        Exception: If it does not stop, or the job does not end, within 10
            seconds each.
    """
    pid = stop_process()
    deadline = time.monotonic() + _STOP_TIMEOUT
    while time.monotonic() < deadline:
        info = _agent_info()
        # a job that runs another daemon was started again meanwhile
        if info is None or info.get("pid") != str(pid):
            return pid
        time.sleep(0.1)
    raise Exception(
        f"the daemon (pid {pid}) released its lock, but its process did not "
        f"exit in {_STOP_TIMEOUT:.0f} s"
    )


def _launchctl(*args: str) -> None:
    argv = ["launchctl", *args]
    done = subprocess.run(argv, capture_output=True, text=True)
    if done.returncode != 0:
        message = (done.stderr or done.stdout).strip()
        raise Exception(f"`{' '.join(argv)}` failed: {message}")


def _bootout() -> None:
    """
    Unload the agent, and wait until launchd no longer lists it: a
    `bootstrap` of the label fails while it does.

    Raises:
        Exception: If launchctl fails, or launchd still lists the agent
            after 10 seconds.
    """
    _launchctl("bootout", _agent_target())
    deadline = time.monotonic() + _STOP_TIMEOUT
    while _agent_info() is not None:
        if time.monotonic() > deadline:
            raise Exception(
                f"launchd still lists {AGENT_LABEL} {_STOP_TIMEOUT:.0f} s after "
                f"`launchctl bootout {_agent_target()}`"
            )
        time.sleep(0.1)


def _bootstrap() -> None:
    # launchd can refuse to load a label for a moment after unloading it
    deadline = time.monotonic() + 5
    while True:
        try:
            _launchctl("bootstrap", _agent_domain(), str(AGENT_FILE))
            return
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def _check_own_agent(info: dict[str, str] | None) -> None:
    """
    Refuse an agent that `pimp daemon enable` did not write: one launchd
    loaded from another plist, or the user's own file in its place.
    """
    loaded = (info or {}).get("path", "")
    try:
        # the plist may be gone while the agent stays loaded
        own = (
            not loaded
            or loaded == str(AGENT_FILE)
            or (AGENT_FILE.exists() and os.path.samefile(loaded, AGENT_FILE))
        )
    except OSError:
        own = False
    if not own:
        raise Exception(
            f'launchd loaded {AGENT_LABEL} from "{loaded}", which '
            "`pimp daemon enable` did not write: manage it with launchctl, or "
            "with whatever wrote it"
        )
    try:
        text = AGENT_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except (OSError, UnicodeDecodeError):
        text = ""
    if _AGENT_MARKER not in text.splitlines():
        raise Exception(
            f'"{AGENT_FILE}" was not written by `pimp daemon enable`: '
            "remove it, or manage it with launchctl"
        )


def _enable_agent() -> DaemonStatus:
    """
    Write the LaunchAgent with this pimp's path and PATH, load it and let it
    start the daemon, after stopping a daemon started outside it. An agent
    that runs the daemon already keeps running it, and launchd reads the
    new plist at the next login.

    Raises:
        Exception: For an agent `pimp daemon enable` did not write, or if
            launchctl fails or the daemon does not answer within 15 seconds.
    """
    from pimpmyrice.files import write_atomic

    command = pimp_command()
    if command[0].startswith("/nix/store/"):
        log.warning(
            f'"{command[0]}" is in the Nix store, and the LaunchAgent stops '
            "starting the daemon once a garbage collection removes it: with "
            "nix-darwin, declare the daemon in `launchd.user.agents` instead"
        )
    with restarting():
        info = _agent_info()
        _check_own_agent(info)
        AGENT_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        path = _without_pyapp(os.environ.get("PATH", "")) or _LAUNCHD_PATH
        write_atomic(AGENT_FILE, agent_plist(command, path))
        if info is not None and info.get("state") == "running":
            return status()
        if info is not None:
            # loaded from the previous plist
            _bootout()
        if is_locked(SERVER_PID_FILE)[0]:
            stop_process()
        # RunAtLoad starts the daemon
        _bootstrap()
        return _wait_for_unit(None)


def _disable_agent() -> DaemonStatus:
    """
    Unload the LaunchAgent, which stops its daemon, remove its plist, and
    stop a daemon started outside it.

    Raises:
        Exception: For an agent `pimp daemon enable` did not write, or if
            launchctl fails, launchd still lists the agent after 10 seconds,
            or the daemon does not stop within 10 seconds.
    """
    with restarting():
        info = _agent_info()
        _check_own_agent(info)
        if info is not None:
            # launchd sends the daemon SIGTERM
            _bootout()
            deadline = time.monotonic() + _STOP_TIMEOUT
            while is_locked(SERVER_PID_FILE)[0] and time.monotonic() < deadline:
                time.sleep(0.1)
        AGENT_FILE.unlink(missing_ok=True)
        if is_locked(SERVER_PID_FILE)[0]:
            stop_process()
    return status()


# --- pairing ---


def pairing_link(url: str | None = None) -> tuple[str, str]:
    """
    The link a device scans or pastes to pair with the daemon.

    Args:
        url (str | None): The daemon's URL as the device reaches it. Defaults
            to this machine's address on its default route and the daemon's
            port.

    Returns:
        tuple[str, str]: The URL and the link,
            `pimpmyrice://pair?url=<url>&token=<token>`.

    Raises:
        Exception: If `url` is not an http(s) URL, or without it, if the
            daemon does not run or listens only on this machine; or if the
            daemon never made a token.
    """
    if url is None:
        if not is_locked(SERVER_PID_FILE)[0]:
            raise Exception("the daemon is not running: start it, then pair")
        url = lan_url(*daemon_address())
    else:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Exception(f'"{url}" is not an http or https URL')
    query = urlencode({"url": url, "token": read_token()}, safe=":/")
    return url, f"pimpmyrice://pair?{query}"


def lan_url(host: str, port: int) -> str:
    """
    The URL other devices on the network reach a daemon at.

    Args:
        host (str): Host the daemon binds. A wildcard address means this
            machine's address on its default route.
        port (int): Port the daemon binds.

    Returns:
        str: Base URL, such as "http://192.168.1.20:5123".

    Raises:
        Exception: If the daemon listens only on this machine, or this
            machine has no default route.
    """
    if host in ("", "0.0.0.0", "::"):
        address = _default_route_address(
            socket.AF_INET6 if host == "::" else socket.AF_INET
        )
    elif host == "localhost" or _is_loopback(host):
        raise Exception(
            f"the daemon listens only on this machine ({host}): set "
            "`host: 0.0.0.0` under `daemon:` in config.yaml and "
            f"{RESTART_HINT}"
        )
    else:
        address = host
    return _http_url(address, port)


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _default_route_address(family: socket.AddressFamily) -> str:
    # documentation addresses: connecting a UDP socket sends nothing, it only
    # picks the route and so the source address
    probe = "2001:db8::1" if family == socket.AF_INET6 else "192.0.2.1"
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect((probe, 9))
            address = str(sock.getsockname()[0])
    except OSError:
        address = ""
    if not address or ipaddress.ip_address(address).is_unspecified:
        raise Exception("this machine has no network address: pass --url")
    return address

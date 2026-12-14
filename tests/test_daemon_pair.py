import socket
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import segno

from pimpmyrice import daemon_control
from pimpmyrice.cli.local import Pair, run_local
from pimpmyrice.cli.render import qr_code
from pimpmyrice.config_file import DaemonConfig
from pimpmyrice.config_paths import (
    DAEMON_RESTART_LOCK,
    DAEMON_TOKEN_FILE,
    SERVER_PID_FILE,
)
from pimpmyrice.files import create_config_dirs
from pimpmyrice.results import DaemonStatus
from pimpmyrice.utils import Lock, is_locked
from tests.helpers import PlatformSys


def test_the_link_holds_the_url_and_the_token() -> None:
    create_config_dirs()
    token = daemon_control.load_token()

    url, link = daemon_control.pairing_link("http://192.168.1.20:5000")
    parts = urlsplit(link)
    assert url == "http://192.168.1.20:5000"
    assert (parts.scheme, parts.netloc, parts.path) == ("pimpmyrice", "pair", "")
    assert parse_qs(parts.query) == {"url": [url], "token": [token]}

    with pytest.raises(Exception, match="not an http or https URL"):
        daemon_control.pairing_link("192.168.1.20:5000")
    # without --url it needs the daemon's address
    with pytest.raises(Exception, match="not running"):
        daemon_control.pairing_link()


def test_the_daemon_must_listen_on_the_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def default_route_address(family: socket.AddressFamily) -> str:
        return "fd00::20" if family == socket.AF_INET6 else "192.168.1.20"

    monkeypatch.setattr(daemon_control, "_default_route_address", default_route_address)
    assert daemon_control.lan_url("0.0.0.0", 5917) == "http://192.168.1.20:5917"
    assert daemon_control.lan_url("::", 5917) == "http://[fd00::20]:5917"
    assert daemon_control.lan_url("10.0.0.5", 5917) == "http://10.0.0.5:5917"
    for host in ("127.0.0.1", "localhost", "::1"):
        with pytest.raises(Exception, match="`host: 0.0.0.0` under `daemon:`"):
            daemon_control.lan_url(host, 5917)

    create_config_dirs()
    daemon_control.load_token()
    with Lock(SERVER_PID_FILE):
        daemon_control.write_address("0.0.0.0", 5917)
        try:
            assert daemon_control.pairing_link()[0] == "http://192.168.1.20:5917"
        finally:
            daemon_control.remove_address()


def test_a_reset_replaces_the_token_once_the_daemon_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    config = DaemonConfig(port=5917)
    events: list[str] = []
    # stands in for the daemon's lock
    daemon = Lock(SERVER_PID_FILE)

    def token() -> str:
        return "token" if DAEMON_TOKEN_FILE.exists() else "no token"

    def stop() -> int:
        events.append(f"stopped, {token()}")
        daemon.__exit__()
        return 7

    def start_detached(*args: Any, **_: Any) -> DaemonStatus:
        locked = is_locked(DAEMON_RESTART_LOCK)[0]
        events.append(f"started {args}, {token()}, locked: {locked}")
        return DaemonStatus(running=True, pid=8)

    monkeypatch.setattr(daemon_control, "unit_state", lambda: None)
    monkeypatch.setattr(daemon_control, "stop_process", stop)
    monkeypatch.setattr(daemon_control, "start_detached", start_detached)

    # without a daemon, the next start makes the token
    daemon_control.load_token()
    assert daemon_control.reset_token(config) is None
    assert not DAEMON_TOKEN_FILE.exists()
    assert events == []

    # commands wait until the new daemon answers
    daemon_control.load_token()
    daemon.__enter__()
    status = daemon_control.reset_token(config)
    assert status is not None and status.pid == 8
    assert events == [
        "stopped, token",
        "started ('127.0.0.1', 5917, True), no token, locked: True",
    ]

    def stuck() -> int:
        raise Exception("the daemon (pid 7) did not stop in 10 s")

    def systemctl(action: str) -> None:
        events.append(f"systemctl {action}, {token()}")
        if action == "stop" and stops_daemon:
            daemon.__exit__()

    def start_unit() -> DaemonStatus:
        events.append(f"unit started, {token()}")
        return DaemonStatus(running=True, pid=9)

    monkeypatch.setattr(daemon_control, "stop_process", stuck)
    # on macOS a reset signals the LaunchAgent's daemon itself
    monkeypatch.setattr(daemon_control, "sys", PlatformSys("linux"))
    monkeypatch.setattr(daemon_control, "_systemctl", systemctl)
    monkeypatch.setattr(daemon_control, "start_unit", start_unit)
    daemon_control.load_token()
    daemon.__enter__()
    try:
        # a daemon that does not stop keeps the token it reads
        with pytest.raises(Exception, match="did not stop"):
            daemon_control.reset_token(config)
        assert DAEMON_TOKEN_FILE.exists()

        # so does one started outside the unit while the unit starts
        events.clear()
        stops_daemon = False
        monkeypatch.setattr(daemon_control, "unit_state", lambda: "active")
        with pytest.raises(Exception, match="could not remove the token"):
            daemon_control.reset_token(config)
        assert DAEMON_TOKEN_FILE.exists()
        assert events == ["systemctl stop, token"]
    finally:
        daemon.__exit__()

    # the running unit stops and starts its own daemon
    events.clear()
    stops_daemon = True
    daemon.__enter__()
    status = daemon_control.reset_token(config)
    assert status is not None and status.pid == 9
    assert events == ["systemctl stop, token", "unit started, no token"]


def test_a_reset_without_a_daemon_prints_no_link() -> None:
    create_config_dirs()
    daemon_control.load_token()
    # the token is gone, and only the next daemon makes one
    reset = Pair(url="http://192.168.1.20:5000", reset=True)
    assert run_local(reset, verbose=False) is None
    assert not DAEMON_TOKEN_FILE.exists()


def test_the_qr_code_draws_every_module() -> None:
    link = "pimpmyrice://pair?url=http://192.168.1.20:5000&token=" + "x" * 43
    halves = {"█": (1, 1), "▀": (1, 0), "▄": (0, 1), " ": (0, 0)}

    drawn: list[list[int]] = []
    for line in qr_code(link).plain.split("\n"):
        cells = [halves[char] for char in line]
        drawn += [[top for top, _ in cells], [bottom for _, bottom in cells]]

    expected = [list(row) for row in segno.make_qr(link).matrix_iter(border=4)]
    assert drawn[: len(expected)] == expected
    # an odd row count leaves a light half row at the bottom
    assert not any(any(row) for row in drawn[len(expected) :])

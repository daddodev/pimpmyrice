import socket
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


def test_a_reset_restarts_a_running_daemon_with_a_new_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    config = DaemonConfig(port=5917)
    restarts: list[tuple[DaemonConfig, bool, bool]] = []

    def restart(given: DaemonConfig) -> DaemonStatus:
        token_left = DAEMON_TOKEN_FILE.exists()
        restarts.append((given, token_left, is_locked(DAEMON_RESTART_LOCK)[0]))
        return DaemonStatus(running=True, pid=8)

    monkeypatch.setattr(daemon_control, "restart_in_background", restart)

    # without a daemon, the next start makes the token
    daemon_control.load_token()
    assert daemon_control.reset_token(config) is None
    assert not DAEMON_TOKEN_FILE.exists()
    assert restarts == []

    # commands wait from the removal until the new daemon answers
    daemon_control.load_token()
    with Lock(SERVER_PID_FILE):
        status = daemon_control.reset_token(config)
    assert status is not None and status.pid == 8
    assert restarts == [(config, False, True)]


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

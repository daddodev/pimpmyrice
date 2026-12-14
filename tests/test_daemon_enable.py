import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pimpmyrice import daemon_control
from pimpmyrice.cli.render import _daemon_line
from pimpmyrice.config_file import DaemonConfig
from pimpmyrice.config_paths import CONFIG_FILE, HOME_DIR, SERVER_PID_FILE
from pimpmyrice.daemon import tray
from pimpmyrice.files import create_config_dirs, save_yaml
from pimpmyrice.results import DaemonStatus
from pimpmyrice.utils import Lock, is_locked

PACKAGED_UNIT = Path("packaging/systemd/pimpmyrice.service")


def _settings(text: str) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if line and not line.startswith("#") and not line.startswith("ExecStart=")
    ]


def test_the_unit_matches_the_packaged_one() -> None:
    text = daemon_control.unit_text(["/home/me/.local/bin/pimp"])
    assert _settings(text) == _settings(PACKAGED_UNIT.read_text(encoding="utf-8"))
    assert 'ExecStart="/home/me/.local/bin/pimp" daemon start\n' in text


def test_exec_start_survives_spaces_and_percent_signs() -> None:
    text = daemon_control.unit_text(["/opt/my tools/100%/python", "-P", "-m"])
    assert 'ExecStart="/opt/my tools/100%%/python" "-P" "-m" daemon start' in text


def test_the_unit_runs_the_pimp_that_wrote_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    pimp = HOME_DIR / "bin" / "pimp"
    pimp.parent.mkdir(parents=True)
    pimp.touch()
    monkeypatch.delenv("PYAPP", raising=False)
    monkeypatch.setattr(sys, "argv", [str(pimp), "daemon", "enable"])
    assert daemon_control.pimp_command() == [str(pimp)]

    # a PyApp executable that passes its location
    executable = HOME_DIR / "bin" / "pimp-pyapp"
    executable.touch()
    monkeypatch.setenv("PYAPP", str(executable))
    assert daemon_control.pimp_command() == [str(executable)]

    # PyApp without its location, or python -m pimpmyrice
    monkeypatch.setenv("PYAPP", "1")
    monkeypatch.setattr(sys, "argv", ["-c", "daemon", "enable"])
    assert daemon_control.pimp_command() == [sys.executable, "-P", "-m", "pimpmyrice"]


class FakeSystemctl:
    """A user manager that knows only the daemon's unit."""

    def __init__(self, **properties: str) -> None:
        self.properties = {
            "LoadState": "not-found",
            "ActiveState": "inactive",
            "UnitFileState": "",
            "FragmentPath": "",
            "MainPID": "0",
            **properties,
        }
        self.calls: list[str] = []

    def run(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert argv[:2] == ["systemctl", "--user"]
        command = argv[2:]
        if command[0] == "show":
            assert command[1] == daemon_control.UNIT
            names = command[2].removeprefix("--property=").split(",")
            stdout = "".join(f"{name}={self.properties[name]}\n" for name in names)
            return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

        self.calls.append(" ".join(command))
        own = str(daemon_control.USER_UNIT_FILE)
        match command:
            case ["daemon-reload"]:
                if daemon_control.USER_UNIT_FILE.exists():
                    self.properties.update(LoadState="loaded", FragmentPath=own)
                elif self.properties["FragmentPath"] == own:
                    self.properties.update(LoadState="not-found", FragmentPath="")
            case ["enable", *now, unit]:
                assert unit == daemon_control.UNIT
                self.properties["UnitFileState"] = "enabled"
                if now:
                    self.properties["ActiveState"] = "active"
            case ["disable", "--now", _]:
                self.properties.update(UnitFileState="disabled", ActiveState="inactive")
            case _:
                raise AssertionError(command)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


@pytest.fixture
def systemctl(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSystemctl]:
    if sys.platform == "win32":
        # sys.platform patched to linux would send the PID lock to fcntl
        pytest.skip("the systemd backend runs on Linux; ubuntu and macOS cover it")
    create_config_dirs()
    fake = FakeSystemctl()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(daemon_control, "pimp_command", lambda: ["/usr/local/bin/pimp"])
    started = DaemonStatus(running=True, pid=9)
    monkeypatch.setattr(
        daemon_control, "_wait_for_unit", lambda _: daemon_control._with_login(started)
    )
    yield fake
    daemon_control.USER_UNIT_FILE.unlink(missing_ok=True)


def test_enable_writes_and_starts_the_unit_and_disable_removes_it(
    systemctl: FakeSystemctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not daemon_control.starts_at_login()

    enabled = daemon_control.enable(DaemonConfig())
    assert enabled.login and enabled.pid == 9
    unit = daemon_control.USER_UNIT_FILE.read_text(encoding="utf-8")
    assert 'ExecStart="/usr/local/bin/pimp" daemon start' in unit
    assert systemctl.calls == [
        "daemon-reload",
        "enable --now pimpmyrice-testing.service",
    ]
    assert daemon_control.status().login

    # again while it runs: the file is rewritten, nothing restarts
    systemctl.calls.clear()
    daemon_control.enable(DaemonConfig())
    assert systemctl.calls == ["daemon-reload", "enable pimpmyrice-testing.service"]

    systemctl.calls.clear()
    stopped: list[int] = []

    def stop_process() -> int:
        stopped.append(1)
        return 1

    monkeypatch.setattr(daemon_control, "stop_process", stop_process)
    disabled = daemon_control.disable()
    assert not disabled.login
    assert not daemon_control.USER_UNIT_FILE.exists()
    assert systemctl.calls == [
        "disable --now pimpmyrice-testing.service",
        "daemon-reload",
    ]
    # the unit stopped its daemon; none ran outside it
    assert stopped == []

    # nothing left to disable
    systemctl.calls.clear()
    daemon_control.disable()
    assert systemctl.calls == []


def test_enable_moves_a_daemon_started_by_hand_under_the_unit(
    systemctl: FakeSystemctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    daemon = Lock(SERVER_PID_FILE)

    def stop_process() -> int:
        order.append("stopped")
        daemon.__exit__()
        return 7

    monkeypatch.setattr(daemon_control, "stop_process", stop_process)
    daemon.__enter__()
    try:
        daemon_control.enable(DaemonConfig())
    finally:
        if is_locked(SERVER_PID_FILE)[0]:
            daemon.__exit__()
    assert order == ["stopped"]
    assert systemctl.calls[-1] == "enable --now pimpmyrice-testing.service"


def test_enable_leaves_a_packaged_unit_to_systemctl(
    systemctl: FakeSystemctl,
) -> None:
    systemctl.properties.update(
        LoadState="loaded",
        FragmentPath="/usr/lib/systemd/user/pimpmyrice-testing.service",
        UnitFileState="enabled",
    )
    with pytest.raises(Exception, match="a package installed the unit") as refused:
        daemon_control.enable(DaemonConfig())
    assert "systemctl --user unmask pimpmyrice-testing.service" in str(refused.value)
    with pytest.raises(Exception, match="systemctl --user mask"):
        daemon_control.disable()

    systemctl.properties.update(LoadState="masked", FragmentPath="")
    with pytest.raises(Exception, match="is masked: .*systemctl --user unmask"):
        daemon_control.enable(DaemonConfig())
    # it starts nothing at login already, and its mask stays
    assert not daemon_control.disable().login
    assert systemctl.calls == []
    assert not daemon_control.USER_UNIT_FILE.exists()


def test_enable_keeps_a_unit_the_user_wrote(systemctl: FakeSystemctl) -> None:
    daemon_control.USER_UNIT_FILE.parent.mkdir(parents=True, exist_ok=True)
    daemon_control.USER_UNIT_FILE.write_text("[Service]\nExecStart=/opt/pimp\n")
    systemctl.properties.update(
        LoadState="loaded", FragmentPath=str(daemon_control.USER_UNIT_FILE)
    )
    with pytest.raises(Exception, match="not written by `pimp daemon enable`"):
        daemon_control.enable(DaemonConfig())
    with pytest.raises(Exception, match="not written by `pimp daemon enable`"):
        daemon_control.disable()
    assert (
        daemon_control.USER_UNIT_FILE.read_text() == "[Service]\nExecStart=/opt/pimp\n"
    )
    assert systemctl.calls == []


def test_enable_needs_a_user_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_manager(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="no bus")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", no_manager)
    with pytest.raises(Exception, match="reaches no user manager"):
        daemon_control.enable(DaemonConfig())
    assert not daemon_control.starts_at_login()


def test_macos_waits_for_its_own_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(Exception, match="does not support macOS yet"):
        daemon_control.enable(DaemonConfig())
    with pytest.raises(Exception, match="does not support macOS yet"):
        daemon_control.disable()
    assert not daemon_control.starts_at_login()


def test_the_run_command_line_fits_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    create_config_dirs()
    scripts = HOME_DIR / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    with pytest.raises(Exception, match="no pythonw.exe"):
        daemon_control.run_command()

    (scripts / "pythonw.exe").touch()
    command = daemon_control.run_command()
    assert command == (
        f'"{scripts / "pythonw.exe"}" -P -m pimpmyrice daemon start --detach'
    )

    # longer than Windows creates without long paths, so the files stay out
    deep = HOME_DIR / ("d" * 200) / "Scripts"
    monkeypatch.setattr(sys, "executable", str(deep / "python.exe"))
    with pytest.raises(Exception, match="Windows runs at most 260"):
        daemon_control.run_command()


def test_status_shows_the_login_entry() -> None:
    assert _daemon_line(DaemonStatus(running=False, login=True)) == (
        "not running, starts at login"
    )
    assert _daemon_line(DaemonStatus(running=True, pid=4, login=True)) == (
        "running, pid 4, starts at login"
    )


def test_open_gui_prefers_the_path_the_app_wrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    on_path = HOME_DIR / "path" / "pimp-tauri"
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: str(on_path) if name == "pimp-tauri" else None,
    )
    assert tray.find_gui() == str(on_path)

    app = HOME_DIR / "Programs" / "PimpMyRice" / "pimp-gui.exe"
    app.parent.mkdir(parents=True)
    app.touch()
    tray.GUI_PATH_FILE.parent.mkdir(parents=True, exist_ok=True)
    tray.GUI_PATH_FILE.write_text(f"{app}\n", encoding="utf-8")
    assert tray.find_gui() == str(app)

    # an app that moved, or a relative path, falls back to PATH
    for written in (str(app.with_name("gone.exe")), "pimp-gui.exe"):
        tray.GUI_PATH_FILE.write_text(written, encoding="utf-8")
        assert tray.find_gui() == str(on_path)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_daemon(port: int) -> DaemonStatus:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        current = daemon_control.status()
        if current.port == port and daemon_control._reachable("127.0.0.1", port):
            return current
        time.sleep(0.2)
    raise AssertionError("the daemon did not start in 30 s")


def _reg_query(key: str) -> str | None:
    """
    Our value under an HKEY_CURRENT_USER key, as `reg query` prints its data,
    or None when it is missing.
    """
    shown = subprocess.run(
        ["reg", "query", f"HKCU\\{key}", "/v", daemon_control.RUN_VALUE],
        capture_output=True,
        text=True,
    )
    if shown.returncode != 0:
        return None
    # "    PimpMyRice-testing    REG_SZ    <command line>"
    for line in shown.stdout.splitlines():
        name, _, rest = line.strip().partition("    ")
        if name == daemon_control.RUN_VALUE:
            return rest.strip().partition("    ")[2]
    raise AssertionError(shown.stdout)


def _query_run_value() -> str | None:
    return _reg_query(daemon_control.RUN_KEY)


def _mark_startup(state: str) -> None:
    """Turn the entry on or off as Task Manager's Startup tab does."""
    # a state byte, three zero bytes and the FILETIME of the change
    data = f"{state}000000" + "80f5e3c1a46ddb01"
    subprocess.run(
        ["reg", "add", f"HKCU\\{daemon_control.STARTUP_APPROVED_KEY}"]
        + ["/v", daemon_control.RUN_VALUE, "/t", "REG_BINARY", "/d", data, "/f"],
        check=True,
        capture_output=True,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="the Run key is Windows only")
def test_the_run_value_starts_the_daemon_at_login() -> None:
    create_config_dirs()
    port = _free_port()
    save_yaml(CONFIG_FILE, {"daemon": {"port": port, "tray": False}})
    config = DaemonConfig(port=port, tray=False)
    assert daemon_control.RUN_VALUE == "PimpMyRice-testing"
    try:
        enabled = daemon_control.enable(config)
        assert enabled.running and enabled.port == port and enabled.login
        command = _query_run_value()
        assert command is not None
        assert command == daemon_control.run_command()
        assert command.startswith('"') and "pythonw.exe" in command
        # the value starts the daemon once; pimp still controls it by PID
        assert daemon_control.unit_state() is None
        daemon_control.stop()

        # as Windows runs it at login, with this test's home
        login = subprocess.run(
            command,
            env={**os.environ, "PIMP_TESTING": "1"},
            cwd=os.getcwd(),
            timeout=60,
        )
        # pimp under pythonw has no stdout, and still exits cleanly
        assert login.returncode == 0
        started = _wait_for_daemon(port)
        assert started.login

        # the Startup settings keep the Run value and mark it off
        _mark_startup("02")
        assert daemon_control.status().login
        _mark_startup("03")
        assert _query_run_value() == command
        assert not daemon_control.status().login
        # enable turns it back on
        assert daemon_control.enable(config).login
        assert _reg_query(daemon_control.STARTUP_APPROVED_KEY) is None
        assert daemon_control.status().login

        _mark_startup("03")
        disabled = daemon_control.disable()
        assert not disabled.running and not disabled.login
        assert _query_run_value() is None
        assert _reg_query(daemon_control.STARTUP_APPROVED_KEY) is None
    finally:
        if is_locked(SERVER_PID_FILE)[0]:
            daemon_control.stop()
        daemon_control._set_run_value(None)

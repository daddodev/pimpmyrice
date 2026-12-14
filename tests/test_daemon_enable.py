import os
import plistlib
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
from pimpmyrice.config_paths import (
    CONFIG_FILE,
    HOME_DIR,
    SERVER_ADDRESS_FILE,
    SERVER_PID_FILE,
)
from pimpmyrice.daemon import tray
from pimpmyrice.files import create_config_dirs, save_yaml
from pimpmyrice.results import DaemonStatus
from pimpmyrice.utils import Lock, is_locked
from tests.helpers import PlatformSys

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


class FakeLaunchctl:
    """A GUI domain that knows only the daemon's agent."""

    def __init__(self) -> None:
        self.loaded: dict[str, Any] | None = None
        self.pid = 0
        self.path = str(daemon_control.AGENT_FILE)
        self.calls: list[str] = []
        # prints that still show a job running whose daemon released its lock
        self.exiting = 0
        # prints that still list a job after its bootout
        self.unloading = 0

    def run(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert argv[0] == "launchctl"
        target = f"gui/501/{daemon_control.AGENT_LABEL}"
        command = argv[1:]
        if command == ["print", target]:
            if self.unloading:
                self.unloading -= 1
                if not self.unloading:
                    self.loaded = None
                    self.pid = 0
            if self.loaded is None:
                return subprocess.CompletedProcess(
                    argv, 113, stdout="", stderr="Could not find service"
                )
            pid = f"\tpid = {self.pid}\n" if self.pid else ""
            state = "running" if self.pid else "not running"
            if self.exiting:
                self.exiting -= 1
                if not self.exiting:
                    self.pid = 0
            # nested blocks repeat keys, which must not count
            stdout = (
                f"{target} = {{\n\tactive count = 1\n\tpath = {self.path}\n"
                f"\ttype = LaunchAgent\n\tstate = {state}\n"
                "\tenvironment = {\n\t\tstate => nested\n\t}\n"
                f"{pid}\tlast exit code = 0\n}}\n"
            )
            return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

        self.calls.append(" ".join(command))
        match command:
            case ["bootstrap", "gui/501", path]:
                if self.loaded is not None:
                    return subprocess.CompletedProcess(
                        argv, 5, stdout="", stderr="Bootstrap failed: 5"
                    )
                self.loaded = plistlib.loads(Path(path).read_bytes())
                if self.loaded["RunAtLoad"]:
                    self.pid += 100
            case ["bootout", t] if t == target:
                assert self.loaded is not None and not self.unloading
                # launchd lists the job for a moment after it returns
                self.unloading = 3
            case ["kickstart", *kill, t] if t == target:
                assert self.loaded is not None
                if kill == ["-k"] or not self.pid:
                    self.pid += 100
            case _:
                raise AssertionError(command)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


@pytest.fixture
def launchctl(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLaunchctl]:
    create_config_dirs()
    fake = FakeLaunchctl()
    monkeypatch.setattr(daemon_control, "sys", PlatformSys("darwin"))
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(daemon_control, "pimp_command", lambda: ["/usr/local/bin/pimp"])

    def wait_for_agent(previous: int | None) -> DaemonStatus:
        assert fake.pid not in (0, previous)
        return daemon_control._with_login(DaemonStatus(running=True, pid=fake.pid))

    monkeypatch.setattr(daemon_control, "_wait_for_unit", wait_for_agent)
    yield fake
    daemon_control.AGENT_FILE.unlink(missing_ok=True)


def test_the_agent_runs_the_pimp_that_wrote_it() -> None:
    text = daemon_control.agent_plist(["/opt/homebrew/bin/pimp"], "/opt/homebrew/bin")
    assert (
        "<!-- Written by `pimp daemon enable`; `pimp daemon disable` removes it. -->"
        in text.splitlines()
    )
    agent = plistlib.loads(text.encode())
    assert agent["Label"] == "com.pimpmyrice.daemon-testing"
    assert agent["ProgramArguments"] == [
        "/bin/sh",
        "-c",
        'test -x "$0" || exit 0; exec "$0" "$@" daemon start',
        "/opt/homebrew/bin/pimp",
    ]
    assert agent["KeepAlive"] == {"SuccessfulExit": False}
    assert agent["RunAtLoad"] and agent["ProcessType"] == "Interactive"
    log = str(daemon_control.DAEMON_LOG_FILE)
    assert agent["StandardOutPath"] == agent["StandardErrorPath"] == log
    # the test home is relative, so the test agent runs where pytest runs
    assert agent["EnvironmentVariables"] == {
        "PATH": "/opt/homebrew/bin",
        "PIMP_TESTING": "1",
    }
    assert Path(agent["WorkingDirectory"]) / "tests" / "files" == HOME_DIR

    fallback = [sys.executable, "-P", "-m", "pimpmyrice"]
    agent = plistlib.loads(daemon_control.agent_plist(fallback, "/bin").encode())
    assert agent["ProgramArguments"][3:] == fallback


@pytest.mark.skipif(sys.platform == "win32", reason="the agent runs /bin/sh")
def test_the_agent_script_stays_down_once_pimp_is_gone() -> None:
    create_config_dirs()
    pimp = HOME_DIR / "homebrew" / "bin" / "pimp"
    pimp.parent.mkdir(parents=True)
    pimp.write_text('#!/bin/sh\necho "$@"\n')
    pimp.chmod(0o755)
    script = daemon_control._AGENT_SCRIPT

    def run(*command: str) -> subprocess.CompletedProcess[str]:
        argv = ["/bin/sh", "-c", script, *command]
        return subprocess.run(argv, capture_output=True, text=True, timeout=10)

    assert run(str(pimp)).stdout == "daemon start\n"
    # python -P -m pimpmyrice: the rest of the command comes before the args
    assert run(str(pimp), "-P", "-m", "pimpmyrice").stdout == (
        "-P -m pimpmyrice daemon start\n"
    )
    pimp.unlink()
    gone = run(str(pimp))
    assert gone.returncode == 0 and gone.stdout == ""


def test_enable_loads_the_agent_and_disable_unloads_it(
    launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/opt/homebrew/bin:/usr/bin:/bin")
    assert not daemon_control.starts_at_login()
    assert daemon_control.unit_state() is None

    enabled = daemon_control.enable(DaemonConfig())
    assert enabled.login and enabled.pid == 100
    assert launchctl.calls == [f"bootstrap gui/501 {daemon_control.AGENT_FILE}"]
    assert launchctl.loaded is not None
    assert launchctl.loaded["ProgramArguments"][3] == "/usr/local/bin/pimp"
    assert launchctl.loaded["EnvironmentVariables"]["PATH"] == (
        "/opt/homebrew/bin:/usr/bin:/bin"
    )
    assert daemon_control.login_entry() == (
        "the LaunchAgent com.pimpmyrice.daemon-testing"
    )

    # again while it runs: the plist is rewritten for the next login
    launchctl.calls.clear()
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    daemon_control.enable(DaemonConfig())
    assert launchctl.calls == []
    assert "/opt/homebrew/bin" not in daemon_control.AGENT_FILE.read_text()

    # loaded but stopped: it is loaded again from the new plist
    launchctl.pid = 0
    daemon_control.enable(DaemonConfig())
    assert launchctl.calls == [
        f"bootout gui/501/{daemon_control.AGENT_LABEL}",
        f"bootstrap gui/501 {daemon_control.AGENT_FILE}",
    ]

    launchctl.calls.clear()
    stopped: list[int] = []

    def stop_process() -> int:
        stopped.append(1)
        return 1

    monkeypatch.setattr(daemon_control, "stop_process", stop_process)
    disabled = daemon_control.disable()
    assert not disabled.login
    assert not daemon_control.AGENT_FILE.exists()
    assert launchctl.calls == [f"bootout gui/501/{daemon_control.AGENT_LABEL}"]
    # it waited until launchd no longer lists the agent
    assert launchctl.loaded is None
    # launchd stopped its daemon; none ran outside it
    assert stopped == []

    # nothing left to disable
    launchctl.calls.clear()
    daemon_control.disable()
    assert launchctl.calls == []


def test_the_agent_keeps_no_pyapp_python_on_path(
    launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PyApp unpacks Python into <project>/<distribution id>/<version>, with a
    # new id for each build, and puts the running one first on PATH
    project = HOME_DIR / "pyapp-data" / "pimpmyrice"
    current = project / "222" / "0.5.1" / "python" / "bin"
    older = project / "111" / "0.5.0" / "python" / "bin"
    user = [str(HOME_DIR / "bin"), "/opt/homebrew/bin", str(project / "notes")]
    monkeypatch.setenv("PYAPP", str(HOME_DIR / "pimp"))
    monkeypatch.delenv("PYAPP_INSTALL_DIR_PIMPMYRICE", raising=False)
    monkeypatch.setattr(sys, "executable", str(current / "python3"))
    path = [str(current), str(older), user[0], str(older), *user[1:]]
    monkeypatch.setenv("PATH", os.pathsep.join(path))
    daemon_control.enable(DaemonConfig())
    assert launchctl.loaded is not None
    assert launchctl.loaded["EnvironmentVariables"]["PATH"] == os.pathsep.join(user)

    # an install folder of its own: only that one goes
    own = HOME_DIR / "py" / "python" / "bin"
    monkeypatch.setenv("PYAPP_INSTALL_DIR_PIMPMYRICE", str(HOME_DIR / "py"))
    monkeypatch.setattr(sys, "executable", str(own / "python3"))
    path = [str(own), str(older), user[0]]
    assert daemon_control._without_pyapp(os.pathsep.join(path)) == (
        os.pathsep.join(path[1:])
    )

    # without PyApp, PATH stays as it is
    monkeypatch.delenv("PYAPP")
    assert daemon_control._without_pyapp(str(older)) == str(older)


def test_enable_moves_a_daemon_started_by_hand_under_the_agent(
    launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch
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
    assert launchctl.calls == [f"bootstrap gui/501 {daemon_control.AGENT_FILE}"]


def test_start_and_restart_go_through_launchd_and_stop_signals(
    launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon_control.enable(DaemonConfig())
    assert daemon_control.unit_state() == "active"
    # the agent's own `pimp daemon start` runs the daemon itself
    getpid = os.getpid
    monkeypatch.setattr(os, "getpid", lambda: launchctl.pid)
    assert daemon_control.unit_state() is None
    monkeypatch.setattr(os, "getpid", getpid)

    launchctl.calls.clear()
    assert daemon_control.restart_unit("active").pid == 200
    assert launchctl.calls == [f"kickstart -k gui/501/{daemon_control.AGENT_LABEL}"]

    # stop sends SIGTERM, and the clean exit keeps the agent down
    signaled: list[int] = []

    def stop_process() -> int:
        signaled.append(launchctl.pid)
        launchctl.exiting = 3
        return signaled[-1]

    monkeypatch.setattr(daemon_control, "stop_process", stop_process)
    launchctl.calls.clear()
    assert daemon_control.stop() == 200
    assert signaled == [200] and launchctl.calls == []
    # it waited for the job to end, so the next kickstart starts a daemon
    assert launchctl.pid == 0
    assert daemon_control.unit_state() == "enabled"

    assert daemon_control.start_unit().pid == 100
    assert launchctl.calls == [f"kickstart gui/501/{daemon_control.AGENT_LABEL}"]


def test_enable_leaves_an_agent_it_did_not_write(launchctl: FakeLaunchctl) -> None:
    # nix-darwin, or the user, loaded the label from elsewhere
    launchctl.loaded = {}
    launchctl.path = "/Library/LaunchAgents/com.pimpmyrice.daemon-testing.plist"
    with pytest.raises(Exception, match="`pimp daemon enable` did not write"):
        daemon_control.enable(DaemonConfig())
    with pytest.raises(Exception, match="`pimp daemon enable` did not write"):
        daemon_control.disable()
    assert not daemon_control.AGENT_FILE.exists()

    launchctl.loaded = None
    daemon_control.AGENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    daemon_control.AGENT_FILE.write_text("<plist/>\n")
    with pytest.raises(Exception, match="not written by `pimp daemon enable`"):
        daemon_control.enable(DaemonConfig())
    with pytest.raises(Exception, match="not written by `pimp daemon enable`"):
        daemon_control.disable()
    assert daemon_control.AGENT_FILE.read_text() == "<plist/>\n"
    assert launchctl.calls == []


def test_enable_warns_about_a_pimp_in_the_nix_store(
    launchctl: FakeLaunchctl,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = "/nix/store/abc-pimpmyrice-0.5.0/bin/pimp"
    monkeypatch.setattr(daemon_control, "pimp_command", lambda: [store])
    daemon_control.enable(DaemonConfig())
    assert "launchd.user.agents" in caplog.text
    assert launchctl.loaded is not None
    assert launchctl.loaded["ProgramArguments"][3] == store


def test_a_new_token_restarts_the_agent(
    launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon_control.enable(DaemonConfig())
    daemon = Lock(SERVER_PID_FILE)

    def stop_process() -> int:
        daemon.__exit__()
        launchctl.exiting = 3
        return 100

    monkeypatch.setattr(daemon_control, "stop_process", stop_process)
    daemon.__enter__()
    launchctl.calls.clear()
    try:
        restarted = daemon_control.reset_token(DaemonConfig())
    finally:
        if is_locked(SERVER_PID_FILE)[0]:
            daemon.__exit__()
    assert restarted is not None and restarted.pid == 100
    # the kickstart came once launchd saw the old job end
    assert launchctl.exiting == 0
    assert launchctl.calls == [f"kickstart gui/501/{daemon_control.AGENT_LABEL}"]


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


@pytest.mark.skipif(
    sys.platform == "win32", reason="SIGTERM is TerminateProcess on Windows"
)
def test_the_daemon_exits_0_on_sigterm() -> None:
    # launchd's KeepAlive restarts a daemon that SIGTERM ends by the signal
    create_config_dirs()
    port = _free_port()
    argv = daemon_control.daemon_argv("127.0.0.1", port, tray=False, verbose=False)
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL)
    try:
        _wait_for_daemon(port)
        process.terminate()
        assert process.wait(timeout=20) == 0
        # it shut down: the address file went with it
        assert not SERVER_ADDRESS_FILE.exists()
        assert not is_locked(SERVER_PID_FILE)[0]
    finally:
        if process.poll() is None:
            process.kill()


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS only")
def test_the_launch_agent_runs_the_daemon() -> None:
    create_config_dirs()
    port = _free_port()
    # the agent's `pimp daemon start` reads its settings here
    save_yaml(CONFIG_FILE, {"daemon": {"port": port, "tray": False}})
    assert daemon_control.AGENT_LABEL == "com.pimpmyrice.daemon-testing"
    try:
        enabled = daemon_control.enable(DaemonConfig(port=port, tray=False))
        assert enabled.running and enabled.port == port and enabled.login
        assert daemon_control.unit_state() == "active"
        # launchd's job is the daemon, since sh and pimp exec in turn
        info = daemon_control._agent_info()
        assert info is not None and info["pid"] == str(enabled.pid)

        restarted = daemon_control.restart_unit("active")
        assert restarted.pid != enabled.pid and restarted.port == port

        assert daemon_control.stop() == restarted.pid
        # KeepAlive would restart a crash within launchd's 10 s throttle
        time.sleep(12)
        assert not daemon_control.status().running
        assert daemon_control.unit_state() == "enabled"

        started = daemon_control.start_unit()
        assert started.running and started.port == port

        disabled = daemon_control.disable()
        assert not disabled.running and not disabled.login
        assert daemon_control._agent_info() is None
        assert not daemon_control.AGENT_FILE.exists()
    finally:
        target = f"gui/{os.getuid()}/{daemon_control.AGENT_LABEL}"
        subprocess.run(["launchctl", "bootout", target], capture_output=True)
        if is_locked(SERVER_PID_FILE)[0]:
            daemon_control.stop_process()
        if daemon_control.DAEMON_LOG_FILE.exists():
            # pytest shows it when the test fails
            print(daemon_control.DAEMON_LOG_FILE.read_text(errors="replace"))

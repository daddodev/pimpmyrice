"""
Commands that run in the `pimp` process and never in the daemon: editing a
file, controlling and pairing the daemon, and shell completion scripts.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from pimpmyrice import daemon_control
from pimpmyrice.config_paths import HOME_DIR, TESTING
from pimpmyrice.results import DaemonStatus

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Edit:
    kind: Literal["theme", "style", "palette", "module"]
    name: str | None


@dataclass(frozen=True)
class Daemon:
    action: Literal["start", "stop", "restart", "status", "enable", "disable"]
    # flags that override the `daemon:` section of config.yaml for one run
    host: str | None = None
    port: int | None = None
    no_tray: bool = False
    detach: bool = False


@dataclass(frozen=True)
class Pair:
    url: str | None = None
    reset: bool = False


@dataclass(frozen=True)
class Completions:
    action: Literal["print", "install"]
    shell: Literal["bash", "zsh", "fish"] | None


Local = Edit | Daemon | Pair | Completions


class DaemonPairing(BaseModel):
    """The link that pairs a device with the daemon."""

    kind: Literal["daemon_pairing"] = "daemon_pairing"
    # the daemon's URL as the device reaches it
    url: str
    # pimpmyrice://pair?url=<url>&token=<token>
    link: str


class CompletionsInstalled(BaseModel):
    """Where `completions install` wrote the script."""

    kind: Literal["completions_installed"] = "completions_installed"
    shell: str
    path: str
    # the line to add to the shell's rc file, when it needs one
    rc_line: str | None = None
    removed_old: bool = False


def run_local(
    action: Local, verbose: bool
) -> DaemonStatus | DaemonPairing | CompletionsInstalled | str | None:
    """
    Run a local command.

    Args:
        action (Local): The command.
        verbose (bool): Whether `-v` was given, for the daemon's log level.

    Returns:
        DaemonStatus | DaemonPairing | CompletionsInstalled | str | None: A
            result, text for stdout, or None.
    """
    match action:
        case Edit():
            from pimpmyrice.edit_args import edit

            edit(action.kind, action.name)
            return None
        case Daemon():
            return _daemon(action, verbose)
        case Pair():
            return _pair(action)
        case Completions(action="print", shell=shell) if shell:
            return completion_script(shell)
        case Completions():
            return install_completions(action.shell)


def _daemon(action: Daemon, verbose: bool) -> DaemonStatus | None:
    match action.action:
        case "status":
            return daemon_control.status()
        case "stop":
            pid = daemon_control.stop()
            log.info(f"daemon stopped (pid {pid})" if pid else "daemon stopped")
            return None
        case "enable":
            from pimpmyrice.config_file import read_daemon_config

            status = daemon_control.enable(read_daemon_config())
            log.info(f"{daemon_control.login_entry()} starts the daemon at login")
            return status
        case "disable":
            status = daemon_control.disable()
            log.info("the daemon no longer starts at login")
            return status

    unit = daemon_control.unit_state()
    if unit is not None:
        flags = [
            flag
            for flag, given in (
                ("--host", action.host is not None),
                ("--port", action.port is not None),
                ("--no-tray", action.no_tray),
            )
            if given
        ]
        if flags:
            raise Exception(
                f"{daemon_control.login_entry()} runs the daemon with "
                "the settings in config.yaml: set them under `daemon:` there "
                f"instead of {' and '.join(flags)}"
            )
        if action.action == "start":
            status = daemon_control.start_unit()
        else:
            with daemon_control.restarting():
                status = daemon_control.restart_unit(unit)
        log.info(
            f"daemon {action.action}ed by {daemon_control.login_entry()} "
            f"(pid {status.pid})"
        )
        return status

    from pimpmyrice.config_file import read_daemon_config

    config = read_daemon_config()
    host = config.host if action.host is None else action.host
    port = config.port if action.port is None else action.port
    tray = config.tray and not action.no_tray
    if action.action == "restart":
        if not action.detach:
            code = daemon_control.restart_foreground(host, port, tray, verbose)
            raise SystemExit(code)
        # commands sent meanwhile wait for the new daemon
        with daemon_control.restarting():
            status = daemon_control.restart_detached(host, port, tray, verbose)
    elif action.detach:
        status = daemon_control.start_detached(host, port, tray, verbose)
    else:
        daemon_control.run_foreground(host, port, tray, verbose)
    log.info(f"daemon started (pid {status.pid})")
    return status


def _pair(action: Pair) -> DaemonPairing | None:
    if action.reset:
        from pimpmyrice.config_file import read_daemon_config

        status = daemon_control.reset_token(read_daemon_config())
        if status is None:
            # no token to pair with until a daemon makes one
            log.info(
                "removed the token, so every device has to pair again: start "
                "the daemon, which makes a new one, then run `pimp daemon pair`"
            )
            return None
        log.info(
            f"restarted the daemon (pid {status.pid}) with a new token: "
            "every device has to pair again"
        )
    url, link = daemon_control.pairing_link(action.url)
    return DaemonPairing(url=url, link=link)


def completion_script(shell: Literal["bash", "zsh", "fish"]) -> str:
    """
    The completion script for a shell.

    Args:
        shell (str): "bash", "zsh" or "fish".

    Returns:
        str: The script.
    """
    from pimpmyrice.cli.app import app

    script = app.generate_completion(prog_name="pimp", shell=shell)
    if shell == "fish":
        # the cyclopts script leaves fish's file candidates on at the top level
        script += (
            "\n# only commands at the top level, no files\n"
            'complete -c pimp -n "__fish_pimp_using_command" -f\n'
        )
    return script


ShellName = Literal["bash", "zsh", "fish"]
SHELLS: dict[str, ShellName] = {"bash": "bash", "zsh": "zsh", "fish": "fish"}


def _xdg_dir(variable: str, default: Path) -> Path:
    # shells read XDG directories on every OS; tests stay in the test home
    value = None if TESTING else os.environ.get(variable)
    return Path(value) if value else default


def completion_path(shell: Literal["bash", "zsh", "fish"]) -> tuple[Path, str | None]:
    """
    Where a shell loads a user's completion script from.

    Args:
        shell (str): "bash", "zsh" or "fish".

    Returns:
        tuple[Path, str | None]: The script path, and the line to add to the
            rc file, or None when the shell loads the path by itself.
    """
    match shell:
        case "bash":
            # bash-completion loads it on demand
            data_dir = _xdg_dir("XDG_DATA_HOME", HOME_DIR / ".local" / "share")
            return data_dir / "bash-completion" / "completions" / "pimp", None
        case "zsh":
            directory = HOME_DIR / ".zsh" / "completions"
            # cyclopts names the function, and so the file, _cyclopts_pimp
            return (
                directory / "_cyclopts_pimp",
                f"fpath=({directory} $fpath)  # before compinit, in ~/.zshrc",
            )
        case "fish":
            config_dir = _xdg_dir("XDG_CONFIG_HOME", HOME_DIR / ".config")
            return config_dir / "fish" / "completions" / "pimp.fish", None


# what pimpmyrice before 0.5.0 wrote on every start
OLD_ZSH_SCRIPT = HOME_DIR / ".cache" / "oh-my-zsh" / "completions" / "_pimp"


def remove_old_zsh_script() -> bool:
    """
    Remove the zsh script older versions wrote, which shadows the new one.

    Returns:
        bool: Whether a script was removed. A file that does not start with
            "#compdef pimp" stays.
    """
    try:
        with open(OLD_ZSH_SCRIPT, encoding="utf-8") as f:
            first_line = f.readline().strip()
    except (OSError, UnicodeDecodeError):
        return False
    if first_line != "#compdef pimp":
        return False
    OLD_ZSH_SCRIPT.unlink()
    return True


def install_completions(
    shell: Literal["bash", "zsh", "fish"] | None,
) -> CompletionsInstalled:
    """
    Write the completion script where the shell loads it. Edits no rc file.

    Args:
        shell (str | None): "bash", "zsh" or "fish". Defaults to $SHELL.

    Returns:
        CompletionsInstalled: The path, and the rc line to add if any.
    """
    if shell is None:
        detected = SHELLS.get(Path(os.environ.get("SHELL", "")).name)
        if detected is None:
            raise Exception(
                f'cannot tell the shell from SHELL="{os.environ.get("SHELL", "")}": '
                "name it, as in `pimp completions install zsh`"
            )
        shell = detected

    from pimpmyrice.files import write_atomic

    path, rc_line = completion_path(shell)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, completion_script(shell))
    removed = remove_old_zsh_script() if shell == "zsh" else False
    return CompletionsInstalled(
        shell=shell, path=str(path), rc_line=rc_line, removed_old=removed
    )

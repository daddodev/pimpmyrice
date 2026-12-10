"""
config.yaml: the current theme and mode, the disabled modules and the
daemon's settings. Also gui_config.json, which the pimp-gui module writes and
pimp only reads.

Another pimp process or the daemon may save the file at any time, so
`ConfigFile` never writes its copy in memory over the file. Each change
reads the file, edits it and saves it, and the copy in memory then takes the
saved disabled modules. A failed read or save leaves memory as it was.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from pydantic import BaseModel, Field

from pimpmyrice.changes import ChangeSink, ConfigChanged, no_changes
from pimpmyrice.config_paths import CONFIG_FILE, GUI_CONFIG_FILE
from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.migrations import migrate_json_to_yaml

log = logging.getLogger(__name__)


class DaemonConfig(BaseModel):
    """How `pimp daemon start` runs the daemon. Its flags override these."""

    host: str = "127.0.0.1"
    port: int = Field(default=5000, ge=1, le=65535)
    tray: bool = True


class ThemeConfig(BaseModel):
    """User configuration: theme selection, mode, disabled modules, daemon."""

    theme: str | None = None
    mode: str = "dark"
    disabled_modules: list[str] = []
    daemon: DaemonConfig = DaemonConfig()


def _read() -> ThemeConfig:
    """The config on disk, or the defaults when there is no file."""
    migrate_json_to_yaml(CONFIG_FILE)
    if not CONFIG_FILE.exists():
        return ThemeConfig()
    return ThemeConfig(**load_yaml(CONFIG_FILE))


def _save(config: ThemeConfig) -> None:
    """Save the config. A `daemon:` section is written only once it is set."""
    data = config.model_dump(mode="json")
    if "daemon" not in config.model_fields_set:
        del data["daemon"]
    save_yaml(CONFIG_FILE, data)


def read_daemon_config() -> DaemonConfig:
    """
    The `daemon:` section of config.yaml.

    Returns:
        DaemonConfig: The section, or its defaults when it is missing.
    """
    return _read().daemon


def _edit(edit: Callable[[dict[str, Any]], None]) -> ThemeConfig:
    """Edit the file's content in place, validate it, save it and return it."""
    migrate_json_to_yaml(CONFIG_FILE)
    data = load_yaml(CONFIG_FILE) if CONFIG_FILE.exists() else {}
    edit(data)
    config = ThemeConfig(**data)
    _save(config)
    return config


class ConfigFile:
    """
    config.yaml and the copy of it this process uses.

    `config` is the copy. It is updated in place, so code holding it sees
    every change, and only after the file is saved. This process sets
    `theme` and `mode` with `save_theme_and_mode`; `disabled_modules` always
    follows the file. Each read or save that changes the copy reports
    `config_changed`.
    """

    def __init__(self, changes: ChangeSink = no_changes) -> None:
        """
        Args:
            changes (ChangeSink): Gets a change each time `config` changes.
        """
        self.config = _read()
        if not CONFIG_FILE.exists():
            _save(self.config)
        self._listeners: list[Callable[[list[str]], None]] = []
        self._report = changes

    def on_disabled_change(self, listener: Callable[[list[str]], None]) -> None:
        """
        Call `listener` with the disabled modules after each read or save.

        Args:
            listener (Callable[[list[str]], None]): Gets `disabled_modules`.

        Returns:
            None
        """
        self._listeners.append(listener)

    def reload(self) -> None:
        """
        Take the disabled modules from the file.

        A long-running daemon loads modules long after its config, when the
        file may say something else.

        Returns:
            None
        """
        before = self.config.model_copy(deep=True)
        self._take(_read(), before)

    def save_theme_and_mode(self, theme: str | None, mode: str) -> None:
        """
        Save the current theme and mode, then set them in `config`.

        The other settings keep their content on disk, which then replaces
        the copy in memory.

        Args:
            theme (str | None): Current theme, None for none.
            mode (str): Current mode.

        Returns:
            None
        """

        def set_theme_and_mode(data: dict[str, Any]) -> None:
            data["theme"] = theme
            data["mode"] = mode

        saved = _edit(set_theme_and_mode)
        before = self.config.model_copy(deep=True)
        self.config.theme = theme
        self.config.mode = mode
        self._take(saved, before)

    def set_disabled(self, module_name: str, disabled: bool) -> bool:
        """
        Add a module to the file's disabled modules, or remove it.

        Args:
            module_name (str): Module name.
            disabled (bool): Whether the module is disabled.

        Returns:
            bool: Whether the saved state changed.
        """
        changed = False

        def edit(data: dict[str, Any]) -> None:
            nonlocal changed
            names = data.get("disabled_modules") or []
            # anything but a list fails validation in _edit
            if isinstance(names, list):
                changed = (module_name in names) != disabled
                names = [n for n in names if n != module_name]
                if disabled:
                    names.append(module_name)
            data["disabled_modules"] = names

        before = self.config.model_copy(deep=True)
        self._take(_edit(edit), before)
        return changed

    def _take(self, saved: ThemeConfig, before: ThemeConfig) -> None:
        """
        Take the disabled modules from `saved`, tell the listeners, and
        report a change when `config` no longer equals `before`.
        """
        self.config.disabled_modules = saved.disabled_modules
        for listener in self._listeners:
            listener(saved.disabled_modules)
        if self.config != before:
            self._report(ConfigChanged())


def read_gui_config() -> dict[str, Any]:
    """
    The app's settings and colors, as the pimp-gui module last wrote them.

    Returns:
        dict[str, Any]: The content of `gui_config.json`.

    Raises:
        FileNotFoundError: If the file is missing.
        Exception: If it does not hold a JSON object.
    """
    try:
        text = GUI_CONFIG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FileNotFoundError(
            f'"{GUI_CONFIG_FILE}" not found: the pimp-gui module writes it'
        ) from None
    try:
        config = json.loads(text)
    except ValueError as e:
        raise Exception(f'invalid JSON in "{GUI_CONFIG_FILE}": {e}') from e
    if not isinstance(config, dict):
        raise Exception(f'"{GUI_CONFIG_FILE}" does not hold a JSON object')
    return config

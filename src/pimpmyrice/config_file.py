"""
config.yaml: the current theme and mode, and the disabled modules.

Another pimp process or the daemon may save the file at any time, so
`ConfigFile` never writes its copy in memory over the file. Each change
reads the file, edits it and saves it, and the copy in memory then takes the
saved disabled modules. A failed read or save leaves memory as it was.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from pydantic import BaseModel

from pimpmyrice.config_paths import CONFIG_FILE
from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.migrations import migrate_json_to_yaml

log = logging.getLogger(__name__)


class ThemeConfig(BaseModel):
    """User configuration: theme selection, mode and disabled modules."""

    theme: str | None = None
    mode: str = "dark"
    disabled_modules: list[str] = []


def _read() -> ThemeConfig:
    """The config on disk, or the defaults when there is no file."""
    migrate_json_to_yaml(CONFIG_FILE)
    if not CONFIG_FILE.exists():
        return ThemeConfig()
    return ThemeConfig(**load_yaml(CONFIG_FILE))


def _edit(edit: Callable[[dict[str, Any]], None]) -> ThemeConfig:
    """Edit the file's content in place, validate it, save it and return it."""
    migrate_json_to_yaml(CONFIG_FILE)
    data = load_yaml(CONFIG_FILE) if CONFIG_FILE.exists() else {}
    edit(data)
    config = ThemeConfig(**data)
    save_yaml(CONFIG_FILE, config.model_dump(mode="json"))
    return config


class ConfigFile:
    """
    config.yaml and the copy of it this process uses.

    `config` is the copy. It is updated in place, so code holding it sees
    every change. This process owns `theme` and `mode` there and saves them
    with `save_theme_and_mode`. `disabled_modules` always follows the file.
    """

    def __init__(self) -> None:
        self.config = _read()
        if not CONFIG_FILE.exists():
            save_yaml(CONFIG_FILE, self.config.model_dump(mode="json"))
        self._listeners: list[Callable[[list[str]], None]] = []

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
        self._take(_read())

    def save_theme_and_mode(self) -> None:
        """
        Save `config.theme` and `config.mode` to the file.

        The other settings keep their content on disk, which then replaces
        the copy in memory.

        Returns:
            None
        """

        def set_theme_and_mode(data: dict[str, Any]) -> None:
            data["theme"] = self.config.theme
            data["mode"] = self.config.mode

        self._take(_edit(set_theme_and_mode))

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

        self._take(_edit(edit))
        return changed

    def _take(self, saved: ThemeConfig) -> None:
        """Take the disabled modules from `saved` and tell the listeners."""
        self.config.disabled_modules = saved.disabled_modules
        for listener in self._listeners:
            listener(saved.disabled_modules)

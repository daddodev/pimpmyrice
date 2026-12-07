"""
Candidates for shell completion, read straight from the config directory.

The shell runs `pimp __complete` on each Tab that needs one of these, so this
module imports only the config paths and PyYAML, and never builds a
ThemeManager. Files that fail to read count as empty.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from pimpmyrice.config_paths import (
    CONFIG_FILE,
    MODULES_DIR,
    PALETTES_DIR,
    STYLES_DIR,
    THEMES_DIR,
)

_Loader: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _read(yaml_file: Path) -> dict[str, Any]:
    """A YAML file's mapping, or its JSON predecessor's before migration."""
    try:
        if yaml_file.exists():
            data = yaml.load(yaml_file.read_text(encoding="utf-8"), Loader=_Loader)
        else:
            json_file = yaml_file.with_suffix(".json")
            data = json.loads(json_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _child(root: Path, name: str) -> Path | None:
    """`root / name` for a name that is a single path component."""
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return None
    return root / name


def _stems(directory: Path) -> list[str]:
    try:
        files = list(directory.iterdir())
    except OSError:
        return []
    return sorted({f.stem for f in files if f.suffix in (".yaml", ".json")})


def themes() -> list[str]:
    """
    The theme names.

    Returns:
        list[str]: Every folder in the themes folder with a theme file, sorted.
    """
    try:
        folders = list(THEMES_DIR.iterdir())
    except OSError:
        return []
    return sorted(
        f.name
        for f in folders
        if (f / "theme.yaml").exists() or (f / "theme.json").exists()
    )


def config() -> dict[str, Any]:
    """
    The config file's data.

    Returns:
        dict[str, Any]: `theme`, `mode` and `disabled_modules`, when set.
    """
    return _read(CONFIG_FILE)


def current_theme() -> str | None:
    """
    The applied theme.

    Returns:
        str | None: The config's theme, or None.
    """
    theme = config().get("theme")
    return theme if isinstance(theme, str) else None


def modes(theme: str | None) -> list[str]:
    """
    The modes of a theme, in theme order.

    Args:
        theme (str | None): Theme name. Defaults to the applied theme.

    Returns:
        list[str]: The mode names, or [] for an unknown theme.
    """
    theme = theme or current_theme()
    folder = _child(THEMES_DIR, theme) if theme else None
    if folder is None:
        return []
    found = _read(folder / "theme.yaml").get("modes")
    return [str(name) for name in found] if isinstance(found, dict) else []


def modules() -> list[str]:
    """
    The module names.

    Returns:
        list[str]: Every folder in the modules folder with a module file.
    """
    try:
        folders = list(MODULES_DIR.iterdir())
    except OSError:
        return []
    return sorted(
        f.name
        for f in folders
        if (f / "module.yaml").exists() or (f / "module.json").exists()
    )


def disabled_modules() -> set[str]:
    """
    The modules the config disables.

    Returns:
        set[str]: The config's `disabled_modules`.
    """
    found = config().get("disabled_modules")
    return {str(name) for name in found} if isinstance(found, list) else set()


def scripts(module: str) -> list[str]:
    """
    The scripts of a module.

    Args:
        module (str): Module name.

    Returns:
        list[str]: The script names, including those under the pre-0.5.0
            `commands` key, or [] for an unknown module.
    """
    folder = _child(MODULES_DIR, module)
    if folder is None:
        return []
    data = _read(folder / "module.yaml")
    found = data.get("scripts") or data.get("commands")
    return sorted(str(name) for name in found) if isinstance(found, dict) else []


def styles() -> list[str]:
    """
    The global style names.

    Returns:
        list[str]: Every style file's name, sorted.
    """
    return _stems(STYLES_DIR)


def palettes() -> list[str]:
    """
    The global palette names.

    Returns:
        list[str]: Every palette file's name, sorted.
    """
    return _stems(PALETTES_DIR)


def tags() -> list[str]:
    """
    The tags the themes use. This reads every theme file.

    Returns:
        list[str]: The tags, sorted.
    """
    found: set[str] = set()
    for theme in themes():
        theme_tags = _read(THEMES_DIR / theme / "theme.yaml").get("tags")
        if isinstance(theme_tags, list):
            found.update(str(tag) for tag in theme_tags)
    return sorted(found)

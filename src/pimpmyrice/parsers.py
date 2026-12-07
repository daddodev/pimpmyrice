import logging
import os
from pathlib import Path
from typing import Any, Callable, Union

from pimpmyrice.config_paths import CLIENT_OS
from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.migrations import (
    legacy_enabled,
    migrate_json_to_yaml,
    migrate_module_dict,
    migrate_module_enabled,
    migrate_theme_dict,
)
from pimpmyrice.module_utils import Module
from pimpmyrice.theme_utils import Theme, Wallpaper, parse_colors_in_style

log = logging.getLogger(__name__)


def parse_wallpaper(
    wallpaper: Union[dict[str, Any], str], theme_path: Path
) -> Wallpaper:
    """Parse a wallpaper entry into a Wallpaper model."""
    match wallpaper:
        case str(wallpaper):
            return Wallpaper(path=theme_path / wallpaper)
        case dict(wallpaper):
            return Wallpaper(**{**wallpaper, "path": theme_path / wallpaper["path"]})
        case _:
            raise Exception("wallpaper must be a string or a dict")


def parse_theme_style(style: dict[str, Any]) -> dict[str, Any]:
    """Parse the colors in a theme or mode style, except its from_global."""
    parsed = parse_colors_in_style(style)
    # from_global names a global style and is looked up as a dict key, so a
    # name that looks like a color, such as "#abc", must stay a string
    if "from_global" in style:
        parsed["from_global"] = style["from_global"]
    return parsed


def parse_theme(path: Path) -> Theme:
    """
    Parse a theme directory (theme.yaml + assets) into a Theme model.

    Automatically migrates old syntax (pre-0.5.0) to new format if needed.

    Args:
        path: Theme directory path.

    Returns:
        Parsed Theme model.
    """
    name = path.name
    theme_file = path / "theme.yaml"

    migrate_json_to_yaml(theme_file)
    data = load_yaml(theme_file)

    migrated = migrate_theme_dict(data)
    if migrated is not None:
        log.info(f"migrating theme '{name}' to new syntax")
        save_yaml(theme_file, migrated)
        data = migrated

    data["last_modified"] = os.path.getmtime(theme_file) * 1000

    data["wallpaper"] = parse_wallpaper(data["wallpaper"], path)

    if isinstance(data.get("style"), dict):
        data["style"] = parse_theme_style(data["style"])

    modes = data.get("modes")
    if isinstance(modes, dict):
        for mode_name, mode in modes.items():
            mode["name"] = mode_name
            if isinstance(mode, dict):
                if isinstance(mode.get("style"), dict):
                    mode["style"] = parse_theme_style(mode["style"])
                if "wallpaper" not in mode:
                    mode["wallpaper"] = data.get("wallpaper")
                else:
                    mode["wallpaper"] = parse_wallpaper(mode["wallpaper"], path)

    return Theme(**data, name=name, path=path)


def _inject_module_name_into_actions(data: dict[str, Any], module_name: str) -> None:
    """Add module_name to all actions in the module data for context."""

    def add_name(actions: Any) -> None:
        if isinstance(actions, list):
            for action in actions:
                if isinstance(action, dict):
                    action["module_name"] = module_name
        elif isinstance(actions, dict):
            actions["module_name"] = module_name

    if "on_events" in data and isinstance(data["on_events"], dict):
        for actions in data["on_events"].values():
            add_name(actions)

    if "scripts" in data and isinstance(data["scripts"], dict):
        for actions in data["scripts"].values():
            add_name(actions)


def parse_module(
    module_path: Path,
    disable_module: Callable[[str], object],
) -> Module:
    """
    Parse a module directory from its module.yaml into a Module.

    Automatically migrates old syntax (pre-0.5.0) to new format if needed,
    including an `enabled` key, which moves to the config's
    `disabled_modules`. The returned module is enabled; the caller sets it
    from the config.

    Args:
        module_path: Module directory path.
        disable_module: Adds a module name to the config's disabled modules.

    Returns:
        Parsed Module model.
    """
    module_name = module_path.name
    module_yaml = module_path / "module.yaml"
    module_json = module_path / "module.json"

    # Migrations write the manifest, so a cloned symlink to a file elsewhere
    # would let a module rewrite that file. The folder itself may be a link,
    # for example into a dotfiles repository.
    folder = module_path.resolve()
    for manifest in (module_yaml, module_json):
        if os.path.lexists(manifest) and not manifest.resolve().is_relative_to(folder):
            raise Exception(f'"{manifest}" points outside its module folder')

    # an invalid `enabled` stops the load before any migration writes a file
    migrate_json_to_yaml(
        module_yaml, json_wins=False, check=lambda d: legacy_enabled(module_json, d)
    )
    if not module_yaml.exists():
        raise Exception("module.yaml not found")
    data = load_yaml(module_yaml)
    legacy_enabled(module_yaml, data)

    migrated = migrate_module_dict(data)
    if migrated is not None:
        log.info(f"migrating module '{module_name}' to new syntax")
        save_yaml(module_yaml, migrated)
        data = migrated

    migrate_module_enabled(module_yaml, data, disable_module)

    _inject_module_name_into_actions(data, module_name)

    module = Module(**data, name=module_name)

    if not module.compatible:
        log.warning(f'module "{module.name}" skipped: not compatible with {CLIENT_OS}')

    return module


def clean_module_dump(data: dict[str, Any]) -> dict[str, Any]:
    """
    Remove empty/default values from module dump for cleaner YAML output.

    Callers dump with `exclude_defaults=True`, which drops action defaults.
    This also removes:
    - enabled, which lives in the config file
    - os with all OS values (default)
    - Empty on_events sub-fields
    - Empty scripts dict
    - Empty lists and dicts, except an explicit `os` list

    Args:
        data: Module dump data.

    Returns:
        Cleaned data.
    """
    from pimpmyrice.config_paths import Os

    cleaned: dict[str, Any] = {}

    for key, value in data.items():
        if key == "name":
            continue

        if key == "enabled":
            continue

        if key == "os":
            # Keep an explicit `os: []`: dropping it would make the module
            # compatible with every OS on reload.
            if not (isinstance(value, list) and set(value) == set(Os)):
                cleaned[key] = value
            continue

        if key == "on_events" and isinstance(value, dict):
            cleaned_on_events: dict[str, Any] = {}
            for event_name, actions in value.items():
                if actions:
                    cleaned_on_events[event_name] = actions
            if cleaned_on_events:
                cleaned[key] = cleaned_on_events
            continue

        if key == "scripts" and not value:
            continue

        if value in ([], {}):
            continue

        cleaned[key] = value

    return cleaned

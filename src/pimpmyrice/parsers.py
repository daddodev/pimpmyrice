import logging
import os
from pathlib import Path
from typing import Any, Union

from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.migrations import migrate_json_to_yaml, migrate_theme_dict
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

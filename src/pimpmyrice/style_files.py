"""
base_style.yaml and the global styles and palettes folders, read into
memory and saved back.

Reading migrates old files in place: `base_style.json` and each JSON style
and palette to YAML, and old references in styles (`migrate_style_dict`).
"""

import logging
import shutil
from importlib import resources
from pathlib import Path
from typing import Any

from pimpmyrice import assets
from pimpmyrice.colors import GlobalPalette
from pimpmyrice.config_paths import BASE_STYLE_FILE, PALETTES_DIR, STYLES_DIR
from pimpmyrice.edit_args import child_path
from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.migrations import (
    migrate_json_files,
    migrate_json_to_yaml,
    migrate_style_dict,
)
from pimpmyrice.theme_utils import Style, parse_colors_in_style

log = logging.getLogger(__name__)


def load_base_style() -> Style:
    """
    Read `base_style.yaml`, migrating `base_style.json` and copying the
    default first when it is missing.

    Returns:
        Style: The base style, with its colors parsed.
    """
    try:
        migrate_json_to_yaml(BASE_STYLE_FILE)
        if not BASE_STYLE_FILE.exists():
            with resources.as_file(
                resources.files(assets) / "default_base_style.yaml"
            ) as source:
                shutil.copy(source, BASE_STYLE_FILE)
        return parse_colors_in_style(load_yaml(BASE_STYLE_FILE))
    except Exception:
        log.error(f'failed loading "{BASE_STYLE_FILE}"')
        raise


def read_base_style() -> Style | None:
    """
    Read `base_style.yaml` as it is now.

    Returns:
        Style | None: The base style, or None when the file is missing.
    """
    if not BASE_STYLE_FILE.is_file():
        return None
    return parse_colors_in_style(load_yaml(BASE_STYLE_FILE))


def save_base_style(base_style: dict[str, Any]) -> Style:
    """
    Write `base_style.yaml`.

    Args:
        base_style (dict[str, Any]): Base style content.

    Returns:
        Style: The saved style, with its colors parsed.
    """
    save_yaml(BASE_STYLE_FILE, base_style)
    return parse_colors_in_style(base_style)


def _read_style_file(file: Path) -> Style:
    """Read a global style file, migrating old references in place."""
    style_data = load_yaml(file)
    migrated = migrate_style_dict(style_data)
    if migrated is not None:
        log.info(f"migrating style '{file.stem}' to new syntax")
        save_yaml(file, migrated)
        style_data = migrated
    return parse_colors_in_style(style_data)


def read_styles() -> dict[str, Style]:
    """
    Read every global style, logging the ones that fail.

    Returns:
        dict[str, Style]: Each style by name, with its colors parsed.
    """
    styles: dict[str, Style] = {}
    migrate_json_files(STYLES_DIR)
    for file in STYLES_DIR.glob("*.yaml"):
        try:
            styles[file.stem] = _read_style_file(file)
        except Exception as e:
            log.error(f'Failed to load style "{file.stem}": {e}')
    return styles


def read_style(name: str) -> Style | None:
    """
    Read one global style.

    Args:
        name (str): Style name.

    Returns:
        Style | None: The style, or None when its file is missing.
    """
    file = child_path(STYLES_DIR, name, ".yaml")
    return _read_style_file(file) if file.is_file() else None


def _read_palette_file(file: Path) -> GlobalPalette:
    """Read a global palette file, named after the file."""
    return GlobalPalette(name=file.stem, path=file, **load_yaml(file))


def read_palettes() -> dict[str, GlobalPalette]:
    """
    Read every global palette, logging the ones that fail.

    Returns:
        dict[str, GlobalPalette]: Each palette by name.
    """
    palettes: dict[str, GlobalPalette] = {}
    migrate_json_files(PALETTES_DIR)
    for file in PALETTES_DIR.glob("*.yaml"):
        try:
            palettes[file.stem] = _read_palette_file(file)
        except Exception as e:
            log.exception(e)
            log.error(f'Failed to load palette "{file.stem}"')
    return palettes


def read_palette(name: str) -> GlobalPalette | None:
    """
    Read one global palette.

    Args:
        name (str): Palette name.

    Returns:
        GlobalPalette | None: The palette, or None when its file is missing.
    """
    file = child_path(PALETTES_DIR, name, ".yaml")
    return _read_palette_file(file) if file.is_file() else None

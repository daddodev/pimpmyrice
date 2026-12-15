"""
The folder `pimp theme export` writes, `<out_dir>/<theme>_<mode>/`: the
files the modules' `file` actions render there, then the wallpaper and a
README. Also the .zip files the app downloads: such a folder packed, and a
theme's share file.
"""

import logging
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any, BinaryIO, Mapping

from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.edit_args import child_path
from pimpmyrice.files import dump_yaml
from pimpmyrice.theme_store import dump_theme, path_in_dir
from pimpmyrice.theme_utils import Style, Theme
from pimpmyrice.utils import AttrDict

log = logging.getLogger(__name__)


def new_export_dir(out_dir: Path, theme_name: str, mode_name: str) -> Path:
    """
    The folder an export writes, which must not exist yet.

    Args:
        out_dir (Path): Output directory.
        theme_name (str): Theme name.
        mode_name (str): Mode name.

    Returns:
        Path: `<out_dir>/<theme>_<mode>`, not created yet.

    Raises:
        Exception: If the folder exists, or its name is not a single path
            component.
    """
    # a mode name is a key in theme.yaml, so it may hold a path separator
    dump_dir = child_path(out_dir, f"{theme_name}_{mode_name}")
    if dump_dir.exists():
        raise Exception(f'directory "{dump_dir}" already exists')
    return dump_dir


def _new_export_file(path: Path) -> BinaryIO:
    """
    Open a new file in an export, refusing one a file action already wrote.

    Args:
        path (Path): Output path.

    Returns:
        BinaryIO: The file, open for writing.
    """
    try:
        return open(path, "xb")
    except FileExistsError:
        raise Exception(f'another file action already exported "{path}"') from None


def finish_export(
    dump_dir: Path, theme_name: str, mode_name: str, wallpaper: Path
) -> None:
    """
    Copy the wallpaper and write `README.md` into an export, once the modules
    wrote their files.

    Args:
        dump_dir (Path): The export folder, from `new_export_dir`.
        theme_name (str): Theme name.
        mode_name (str): Mode name.
        wallpaper (Path): The mode's wallpaper image.

    Returns:
        None
    """
    dump_dir.mkdir(parents=True, exist_ok=True)
    with (
        open(wallpaper, "rb") as src,
        _new_export_file(dump_dir / wallpaper.name) as dst,
    ):
        shutil.copyfileobj(src, dst)

    readme = f"""# "{theme_name}" {mode_name} theme dotfiles

Dump generated with [pimp](https://github.com/daddodev/pimpmyrice) `theme export`

## Requirements:

"""

    with _new_export_file(dump_dir / "README.md") as f:
        f.write(readme.encode())


def zip_folder(folder: Path, dest: Path) -> None:
    """
    Pack a folder into a .zip that holds it under its own name.

    Args:
        folder (Path): The folder.
        dest (Path): The .zip to write.

    Returns:
        None
    """
    with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED) as archive:
        for root, _, files in os.walk(folder):
            for name in sorted(files):
                path = Path(root, name)
                archive.write(path, path.relative_to(folder.parent).as_posix())


def _resolved_style(style: Style, styles: Mapping[str, Style]) -> Style:
    """A theme or mode style with its `from_global` style merged under it."""
    name = style.get("from_global")
    if not isinstance(name, str):
        return style
    if name not in styles:
        log.warning(f'style "{name}" not found, the share file links it')
        return style
    own = {k: v for k, v in style.items() if k != "from_global"}
    # the order gen_theme_dict merges them in
    return dict(AttrDict(styles[name]) + AttrDict(own))


def self_contained(
    theme: Theme, styles: Mapping[str, Style], palettes: Mapping[str, Palette]
) -> Theme:
    """
    A copy of a theme with the global styles and palettes it links merged
    in, for someone who lacks them. A link to a missing global stays, with
    a warning.

    Args:
        theme (Theme): A loaded theme.
        styles (Mapping[str, Style]): Global styles, by name.
        palettes (Mapping[str, Palette]): Global palettes, by name.

    Returns:
        Theme: The copy.
    """
    theme = theme.model_copy(deep=True)
    theme.style = _resolved_style(theme.style, styles)
    for mode in theme.modes.values():
        mode.style = _resolved_style(mode.style, styles)
        link = mode.palette
        if not isinstance(link, LinkPalette):
            continue
        if link.from_global not in palettes:
            log.warning(
                f'palette "{link.from_global}" not found, the share file links it'
            )
            continue
        # a GlobalPalette carries its name, which a mode palette has not
        mode.palette = Palette.model_validate(
            palettes[link.from_global].model_dump(exclude={"name"})
        )
    return theme


def share_zip(
    theme: Theme,
    dest: Path,
    styles: Mapping[str, Style],
    palettes: Mapping[str, Palette],
) -> None:
    """
    Write a theme's share file: a .zip with a folder named after the theme
    that holds its theme.yaml and wallpapers, as in the themes folder. The
    global styles and palettes it links are merged into theme.yaml. An
    image from outside the theme's folder goes in by its file name, and
    theme.yaml names it so.

    Args:
        theme (Theme): A loaded theme.
        dest (Path): The .zip to write.
        styles (Mapping[str, Style]): Global styles, by name.
        palettes (Mapping[str, Palette]): Global palettes, by name.

    Returns:
        None
    """
    file = dump_theme(self_contained(theme, styles, palettes))
    entries: dict[str, Path] = {}
    wallpapers: list[dict[str, Any]] = [
        file["wallpaper"],
        *(m["wallpaper"] for m in file["modes"].values() if "wallpaper" in m),
    ]
    for wallpaper in wallpapers:
        # an absolute path, outside the folder, replaces the folder
        source = theme.path / wallpaper["path"]
        relative = path_in_dir(source, theme.path)
        name = relative.as_posix() if relative is not None else source.name
        n = 1
        while entries.get(name, source) != source:
            n += 1
            name = f"{source.stem}_{n}{source.suffix}"
        entries[name] = source
        wallpaper["path"] = name

    text = dump_yaml(theme.path / "theme.yaml", file)
    with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{theme.name}/theme.yaml", text)
        for name, source in entries.items():
            archive.write(source, f"{theme.name}/{name}")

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
from typing import Any, BinaryIO, Iterable, Mapping

from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.config_paths import PALETTES_DIR, STYLES_DIR
from pimpmyrice.edit_args import child_path
from pimpmyrice.files import dump_yaml
from pimpmyrice.theme_store import dump_theme, path_in_dir
from pimpmyrice.theme_utils import Style, Theme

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


def _clashes(name: str, taken: Iterable[str]) -> bool:
    """
    Whether a .zip member named `name` cannot sit next to the `taken` ones:
    it has the name of one, or one is a file where it needs a folder, or the
    other way round. Case does not count, as when unzipping on macOS or
    Windows.
    """
    name = name.casefold()
    return any(
        name == other or other.startswith(f"{name}/") or name.startswith(f"{other}/")
        for other in (t.casefold() for t in taken)
    )


def share_zip(
    theme: Theme,
    dest: Path,
    styles: Mapping[str, Style],
    palettes: Mapping[str, Palette],
) -> None:
    """
    Write a theme's share file, a .zip laid out as the config folder:
    `themes/<theme>/` holds its theme.yaml and wallpapers, and `styles/`
    and `palettes/` the global styles and palettes it links, whose files
    go in as they are. Merging them into theme.yaml would not be exact: a
    later style layer can reset a dict to null, which one layer cannot
    express. An image from outside the theme's folder goes in by its file
    name, and theme.yaml names it so. A link to a missing global stays,
    with a warning.

    Args:
        theme (Theme): A loaded theme.
        dest (Path): The .zip to write.
        styles (Mapping[str, Style]): Global styles, by name.
        palettes (Mapping[str, Palette]): Global palettes, by name.

    Returns:
        None
    """
    folder = f"themes/{theme.name}"
    file = dump_theme(theme)
    # the wallpapers, by their path in the theme's folder
    images: dict[str, Path] = {}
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
        while images.get(name) != source and _clashes(name, ("theme.yaml", *images)):
            n += 1
            name = f"{source.stem}_{n}{source.suffix}"
        images[name] = source
        wallpaper["path"] = name
    entries = {f"{folder}/{name}": source for name, source in images.items()}

    linked_styles = {
        name
        for style in (theme.style, *(m.style for m in theme.modes.values()))
        if isinstance(name := style.get("from_global"), str)
    }
    linked_palettes = {
        m.palette.from_global
        for m in theme.modes.values()
        if isinstance(m.palette, LinkPalette)
    }
    for kind, names, known, directory in (
        ("style", linked_styles, styles, STYLES_DIR),
        ("palette", linked_palettes, palettes, PALETTES_DIR),
    ):
        for name in sorted(names):
            # the loaded names are file stems, so a name from theme.yaml
            # cannot point outside the folder
            source = directory / f"{name}.yaml"
            if name not in known or not source.is_file():
                log.warning(f'{kind} "{name}" not found, the share file links it')
                continue
            entries[f"{directory.name}/{name}.yaml"] = source

    text = dump_yaml(theme.path / "theme.yaml", file)
    with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{folder}/theme.yaml", text)
        for name, source in entries.items():
            archive.write(source, name)

"""
The folder `pimp theme export` writes, `<out_dir>/<theme>_<mode>/`: the
files the modules' `file` actions render there, then the wallpaper and a
README. Also the .zip files the app downloads: such a folder packed, and a
theme's share file.
"""

import os
import shutil
import zipfile
from pathlib import Path
from typing import Any, BinaryIO

from pimpmyrice.edit_args import child_path
from pimpmyrice.files import dump_yaml
from pimpmyrice.theme_store import dump_theme, path_in_dir
from pimpmyrice.theme_utils import Theme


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


def share_zip(theme: Theme, dest: Path) -> None:
    """
    Write a theme's share file: a .zip with a folder named after the theme
    that holds its theme.yaml and wallpapers, as in the themes folder. An
    image from outside the theme's folder goes in by its file name, and
    theme.yaml names it so.

    Args:
        theme (Theme): A loaded theme.
        dest (Path): The .zip to write.

    Returns:
        None
    """
    file = dump_theme(theme)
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

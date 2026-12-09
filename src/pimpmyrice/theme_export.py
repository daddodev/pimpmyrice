"""
The folder `pimp theme export` writes, `<out_dir>/<theme>_<mode>/`: the
files the modules' `file` actions render there, then the wallpaper and a
README.
"""

import shutil
from pathlib import Path
from typing import BinaryIO

from pimpmyrice.edit_args import child_path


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

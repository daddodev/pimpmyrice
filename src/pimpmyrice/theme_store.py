"""
The themes folder: each theme's theme.yaml, its wallpapers and thumbnails,
and the themes loaded from it.

`read_theme` and `dump_theme` are inverses: saving what `read_theme`
returned writes the same theme.yaml again (tests/test_theme_store.py), and
only `last_modified`, taken from the file's mtime, changes. After a read, a mode
without its own wallpaper shares the theme's `Wallpaper` object, and
`dump_theme` leaves out a mode wallpaper equal to the theme's, so
`ThemeStore.save` moves each wallpaper once.
"""

import filecmp
import logging
import os
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Any, Union

from pydantic import ValidationError

from pimpmyrice.colors import Palette
from pimpmyrice.config_paths import THEMES_DIR, THUMBNAILS_DIR
from pimpmyrice.edit_args import child_path
from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.migrations import migrate_json_to_yaml, migrate_theme_dict
from pimpmyrice.theme_utils import (
    Theme,
    Wallpaper,
    parse_colors_in_style,
    valid_theme_name,
)
from pimpmyrice.utils import Timer, not_found, validation_message

log = logging.getLogger(__name__)


def _parse_wallpaper(
    wallpaper: Union[dict[str, Any], str], theme_path: Path, where: str
) -> Wallpaper:
    """Parse the wallpaper entry at key `where` into a Wallpaper model."""
    match wallpaper:
        case str(wallpaper):
            return Wallpaper(path=theme_path / wallpaper)
        case {"path": str(file), **fields}:
            try:
                return Wallpaper.model_validate({**fields, "path": theme_path / file})
            except ValidationError as e:
                raise Exception(f"{where}.{validation_message(e)}") from e
        case _:
            raise Exception(f"{where} must be a file name or a dict with a path")


def _parse_style(style: dict[str, Any]) -> dict[str, Any]:
    """Parse the colors in a theme or mode style, except its from_global."""
    parsed = parse_colors_in_style(style)
    # from_global names a global style and is looked up as a dict key, so a
    # name that looks like a color, such as "#abc", must stay a string
    if "from_global" in style:
        parsed["from_global"] = style["from_global"]
    return parsed


def _has_theme_file(theme_dir: Path) -> bool:
    """Whether a folder holds a theme.yaml, or a theme.json that reading migrates."""
    return any((theme_dir / f).is_file() for f in ("theme.yaml", "theme.json"))


def read_theme(path: Path) -> Theme:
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

    return theme_from_file(
        data, path, name, last_modified=os.path.getmtime(theme_file) * 1000
    )


def theme_from_file(
    file: dict[str, Any], path: Path, name: str, last_modified: float = 0
) -> Theme:
    """
    Build a theme from the content of a theme.yaml.

    Wallpaper paths resolve against `path`, and colors in the theme and mode
    styles become `Color`s. A mode without a wallpaper shares the theme's
    `Wallpaper` object. `name`, `path` and `last_modified` in the content are
    ignored: they come from the folder.

    Args:
        file (dict[str, Any]): The content, as `dump_theme` writes it. It is
            not changed.
        path (Path): The theme's folder.
        name (str): The theme's name.
        last_modified (float): The file's mtime in milliseconds.

    Returns:
        Theme: The theme.

    Raises:
        Exception: If the content is not a valid theme.
    """
    data = deepcopy(file)
    for key in ("name", "path", "last_modified"):
        data.pop(key, None)
    if "wallpaper" not in data:
        raise Exception("wallpaper: field required")
    data["last_modified"] = last_modified
    try:
        return _theme_from_data(data, path, name)
    except ValidationError as e:
        raise Exception(validation_message(e)) from e


def _theme_from_data(data: dict[str, Any], path: Path, name: str) -> Theme:
    """`theme_from_file` on a copy it may change."""
    data["wallpaper"] = _parse_wallpaper(data["wallpaper"], path, "wallpaper")

    if isinstance(data.get("style"), dict):
        data["style"] = _parse_style(data["style"])

    modes = data.get("modes")
    if isinstance(modes, dict):
        for mode_name, mode in modes.items():
            if isinstance(mode, dict):
                mode["name"] = mode_name
                palette = mode.get("palette")
                # a palette without `from_global` is a full one: validated
                # alone, its error names its own missing color, not the key
                # of a link
                if isinstance(palette, dict) and "from_global" not in palette:
                    try:
                        mode["palette"] = Palette.model_validate(palette)
                    except ValidationError as e:
                        where = f"modes.{mode_name}.palette"
                        raise Exception(f"{where}.{validation_message(e)}") from e
                if isinstance(mode.get("style"), dict):
                    mode["style"] = _parse_style(mode["style"])
                if mode.get("wallpaper") is None:
                    mode["wallpaper"] = data.get("wallpaper")
                else:
                    mode["wallpaper"] = _parse_wallpaper(
                        mode["wallpaper"], path, f"modes.{mode_name}.wallpaper"
                    )

    return Theme(**data, name=name, path=path)


def dump_theme(theme: Theme) -> dict[str, Any]:
    """
    Serialize a theme for theme.yaml, leaving out defaults and derived fields.

    Paths are written relative to the theme folder. A mode wallpaper equal
    to the theme's is left out, since `read_theme` shares the theme's there.

    Args:
        theme (Theme): Theme to serialize.

    Returns:
        dict[str, Any]: Cleaned theme representation suitable for file output.
    """
    dump = theme.model_dump(mode="json", exclude={"name", "path"})

    # `ThemeStore.save` copies outside images in first, so only a theme read
    # for the app (`theme file`) keeps an absolute path, which a save of that
    # content copies in
    def file_path(path: str) -> str:
        relative = path_in_dir(Path(path), theme.path)
        return relative.as_posix() if relative is not None else path

    for mode in dump["modes"].values():
        if not mode["style"]:
            mode.pop("style")

        # a mode without a wallpaper inherits the theme's
        if mode["wallpaper"] is None or mode["wallpaper"] == dump["wallpaper"]:
            mode.pop("wallpaper")
        else:
            mode["wallpaper"]["path"] = file_path(mode["wallpaper"]["path"])
            if mode["wallpaper"]["mode"] == "fill":
                mode["wallpaper"].pop("mode")
            if mode["wallpaper"].get("focus") == {"x": "50%", "y": "50%"}:
                mode["wallpaper"].pop("focus")

    if not dump["style"]:
        dump.pop("style")

    dump["wallpaper"]["path"] = file_path(dump["wallpaper"]["path"])

    if dump["wallpaper"]["mode"] == "fill":
        dump["wallpaper"].pop("mode")
    if dump["wallpaper"].get("focus") == {"x": "50%", "y": "50%"}:
        dump["wallpaper"].pop("focus")

    # tags are a set, so sort them to write the same file on every save
    if dump["tags"]:
        dump["tags"] = sorted(dump["tags"])
    else:
        dump.pop("tags")

    dump.pop("last_modified")

    return dump


def path_in_dir(path: Path, directory: Path) -> Path | None:
    """
    Return `path` relative to `directory` when it lies inside it.

    The paths are read as written, made absolute but not resolved, so a
    symlinked themes folder or wallpaper counts where the theme points. A
    path with `..` counts as outside: after a symlink, `..` can lead anywhere.

    Args:
        path (Path): Path to check.
        directory (Path): Directory it may be in.

    Returns:
        Path | None: The relative path, or None when `path` is outside.
    """
    path, directory = path.absolute(), directory.absolute()
    if not path.is_relative_to(directory):
        return None
    relative = path.relative_to(directory)
    return None if ".." in relative.parts else relative


def import_image(wallpaper: Path, theme_dir: Path) -> Path:
    """
    Ensure a wallpaper image resides in the theme directory.

    An image already inside `theme_dir`, subdirectories included, stays where
    it is. A file with the same name, or the same name with a `_N` suffix,
    and the same content is reused. Otherwise the image is copied under a
    free name.

    "Inside" is decided by `path_in_dir`: symlinks are not followed, and a
    path with `..` counts as outside, so it is copied in or reused.

    Args:
        wallpaper (Path): Path to the wallpaper image.
        theme_dir (Path): Theme directory where the image should live.

    Returns:
        Path: Path to the wallpaper inside `theme_dir`.
    """
    if not wallpaper.is_file():
        raise FileNotFoundError(f'file not found at "{wallpaper}"')

    if path_in_dir(wallpaper, theme_dir) is not None:
        return wallpaper

    dest = theme_dir / wallpaper.name
    n = 1
    # a dangling symlink does not exist, but copying to it would write its
    # target
    while dest.exists() or dest.is_symlink():
        # a symlink is not reused: it may point into a directory that moves
        if dest.is_file() and not dest.is_symlink():
            # cmp caches results by size and mtime, which a rewritten file
            # can keep
            filecmp.clear_cache()
            if filecmp.cmp(wallpaper, dest, shallow=False):
                return dest
        n += 1
        dest = theme_dir / f"{wallpaper.stem}_{n}{wallpaper.suffix}"

    shutil.copy(wallpaper, dest)
    log.debug(f'image "{wallpaper}" copied to "{dest}"')
    return dest


def _move_thumbnails(old_theme_name: str, new_theme_name: str) -> None:
    """
    Move a theme's cached thumbnails after a rename.

    Thumbnails are a cache: a stale target is removed, and on failure the old
    thumbnails are dropped and regenerate on demand.

    Args:
        old_theme_name (str): Previous theme name.
        new_theme_name (str): New theme name.

    Returns:
        None
    """
    old_dir = THUMBNAILS_DIR / old_theme_name
    new_dir = THUMBNAILS_DIR / new_theme_name
    try:
        if new_dir.exists():
            shutil.rmtree(new_dir)
        if old_dir.exists():
            old_dir.rename(new_dir)
    except OSError as e:
        log.debug(f"failed to move thumbnails to {new_dir}: {e!r}")
        shutil.rmtree(old_dir, ignore_errors=True)


class ThemeStore:
    """
    The themes folder and the themes loaded from it.

    `themes` maps each name to its loaded theme. Until its rewrite the daemon
    pops and assigns entries in it directly, through `ThemeManager.themes`,
    so it stays a plain dict.
    """

    def __init__(self) -> None:
        self.themes: dict[str, Theme] = {}

    def load_all(self) -> None:
        """
        Load every theme in the themes folder, logging the ones that fail.

        Returns:
            None
        """
        timer = Timer()

        themes: dict[str, Theme] = {}

        for directory in THEMES_DIR.iterdir():
            if not _has_theme_file(directory):
                continue

            try:
                theme = read_theme(directory)
            except Exception as e:
                log.exception(e)
                log.error(f'Error parsing theme "{directory.name}": {str(e)}')
                continue

            themes[directory.name] = theme

        log.debug(f"{len(themes)} themes loaded in {timer.elapsed:.4f} sec")

        self.themes = themes

    def reload(self, name: str) -> bool:
        """
        Read a theme's folder again into `themes`, or drop the theme when the
        folder holds none.

        Args:
            name (str): Theme name, its folder's name.

        Returns:
            bool: Whether `themes` changed. A theme that differs only in
                `last_modified`, the file's mtime, which every save changes,
                stays as loaded.
        """
        theme_dir = child_path(THEMES_DIR, name)
        if not _has_theme_file(theme_dir):
            return self.themes.pop(name, None) is not None

        theme = read_theme(theme_dir)
        loaded = self.themes.get(name)
        if (
            loaded is not None
            and loaded.model_copy(update={"last_modified": theme.last_modified})
            == theme
        ):
            return False
        self.themes[name] = theme
        return True

    def save(self, theme: Theme, old_name: str | None = None) -> str:
        """
        Save a theme, renaming its folder and importing its wallpapers.

        A theme without `old_name` gets a new folder. With an `old_name` that
        differs from `theme.name`, the folder and thumbnails move. Images
        from outside the folder are copied in. The theme is read back from
        disk into `themes`.

        Args:
            theme (Theme): Theme to save.
            old_name (str | None): Name it has on disk, None for a new theme.

        Returns:
            str: Name the theme was saved under.
        """
        # a mode without its own wallpaper shares the theme's object, so each
        # object is handled once
        wallpapers = list(
            {
                id(wp): wp
                for wp in (
                    theme.wallpaper,
                    *(m.wallpaper for m in theme.modes.values()),
                )
                if wp
            }.values()
        )
        # check what can fail before changing anything on disk: every
        # wallpaper must exist, and images from outside the theme directory
        # get copied into it
        for wp in wallpapers:
            if not wp.path.is_file():
                raise FileNotFoundError(f'wallpaper not found at "{wp.path}"')

        # the theme takes the new name only once the checks pass, so a failed
        # save leaves the passed object unchanged
        renamed = False
        if not old_name:
            new_name = valid_theme_name(name=theme.name, themes=self.themes)
            theme_dir = THEMES_DIR / new_name
            theme_dir.mkdir()
            theme.name = new_name

        elif old_name != theme.name:
            new_name = valid_theme_name(name=theme.name, themes=self.themes)
            theme_dir = THEMES_DIR / new_name
            old_dir = THEMES_DIR / old_name
            if not old_dir.is_dir():
                raise FileNotFoundError(f'theme directory "{old_dir}" not found')
            if theme_dir.exists():
                raise FileExistsError(f'"{theme_dir}" already exists')

            # copy outside images in before the move: nothing about the images
            # can fail once the directory has moved, and every wallpaper is a
            # plain path inside it
            for wp in wallpapers:
                wp.path = import_image(wp.path, old_dir)
            old_dir.rename(theme_dir)
            theme.name = new_name
            renamed = True

            for wp in wallpapers:
                wp.path = theme_dir / wp.path.absolute().relative_to(old_dir.absolute())

            _move_thumbnails(old_name, theme.name)
        else:
            theme_dir = THEMES_DIR / theme.name

        theme.path = theme_dir
        if not renamed:
            for wp in wallpapers:
                wp.path = import_image(wp.path, theme_dir)

        save_yaml(theme_dir / "theme.yaml", dump_theme(theme))

        self.themes[theme.name] = read_theme(theme_dir)
        if old_name and old_name != theme.name:
            self.themes.pop(old_name)

        return theme.name

    def delete(self, theme_name: str) -> None:
        """
        Delete a theme's folder and thumbnails, and drop it from `themes`.

        Args:
            theme_name (str): Theme to delete.

        Returns:
            None
        """
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)

        theme = self.themes[theme_name]

        if not str(theme.path).startswith(str(THEMES_DIR)) or theme.path == THEMES_DIR:
            raise Exception(f'"{theme.path}" not in "{THEMES_DIR}"')

        shutil.rmtree(theme.path)
        self.themes.pop(theme_name)

        thumb_dir = THUMBNAILS_DIR / theme_name
        # thumbnails are a cache, so a failure must not stop the delete
        try:
            if thumb_dir.is_dir() and thumb_dir != THUMBNAILS_DIR:
                shutil.rmtree(thumb_dir)
        except OSError as e:
            log.warning(f'failed to delete thumbnails at "{thumb_dir}": {e}')

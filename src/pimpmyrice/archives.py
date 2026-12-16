"""
.zip files the app downloads from the daemon: a theme to share, or a
theme's module export. Each lives alone in `ARCHIVES_DIR/<id>/`, under the
name to save it as, until it is an hour old. `GET /v1/archives/{id}` serves
it. Uploads (`daemon/uploads.py`) use the same helpers, and each use of
an upload touches its folder, so it goes an hour after its last use.
"""

from __future__ import annotations

import logging
import re
import secrets
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pimpmyrice.config_paths import ARCHIVES_DIR

log = logging.getLogger(__name__)

_MAX_AGE = 3600
_ID = re.compile(r"[0-9a-f]{32}")


@contextmanager
def new_folder(directory: Path = ARCHIVES_DIR) -> Iterator[tuple[str, Path]]:
    """
    Make a folder with a new id in `directory`, after removing the folders
    there older than an hour. The folder goes again when the block fails.

    Args:
        directory (Path): Where to make it, the archives by default.

    Yields:
        tuple[str, Path]: The folder's id and the empty folder.
    """
    remove_old_folders(directory)
    folder_id = secrets.token_hex(16)
    folder = directory / folder_id
    folder.mkdir(parents=True)
    try:
        yield folder_id, folder
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def archive_file(archive_id: str) -> Path | None:
    """
    The .zip of an archive.

    Args:
        archive_id (str): The id `new_archive` gave.

    Returns:
        Path | None: The file, or None when the id is malformed or the
            archive is gone, unfinished or an hour old.
    """
    if not _ID.fullmatch(archive_id):
        return None
    folder = ARCHIVES_DIR / archive_id
    try:
        # the next archive removes it, which may come much later
        if time.time() - folder.stat().st_mtime > _MAX_AGE:
            return None
        entries = list(folder.iterdir())
    except OSError:
        return None
    if len(entries) != 1 or entries[0].suffix != ".zip" or not entries[0].is_file():
        return None
    return entries[0]


def remove_old_folders(directory: Path = ARCHIVES_DIR) -> None:
    """
    Delete what `directory` holds that is older than an hour.

    Args:
        directory (Path): The folder, the archives by default.

    Returns:
        None
    """
    if not directory.is_dir():
        return
    now = time.time()
    for folder in directory.iterdir():
        try:
            if now - folder.lstat().st_mtime <= _MAX_AGE:
                continue
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
            else:
                folder.unlink()
        except OSError as e:
            log.debug(f'failed to delete "{folder}": {e!r}')

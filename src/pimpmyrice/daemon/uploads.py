"""
Files the app sends to the daemon: images, each as
`UPLOADS_DIR/<id>/wallpaper.<ext>` so a theme that copies one in gets a
readable file name, and share files, as `UPLOADS_DIR/<id>/share.zip`.

An image is decoded and encoded again without its metadata, so a phone
photo keeps no location or camera data. Commands name an upload as
`upload:<id>`: `gen`'s images, the wallpapers of `theme update`,
`theme preview` and a draft in `theme dict`, `palette generate`'s image and `theme import`'s archive.
The command route replaces that with the file before the command is queued,
so the managers only see paths. An upload unused for an hour is deleted.
"""

from __future__ import annotations

import logging
import os
import re
import zipfile
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from typing import Any

from pimpmyrice.archives import new_folder
from pimpmyrice.commands import (
    Command,
    Gen,
    PaletteGenerate,
    ThemeDict,
    ThemeImport,
    ThemePreview,
    ThemeUpdate,
)
from pimpmyrice.config_paths import UPLOADS_DIR
from pimpmyrice.protocol import UPLOAD_PREFIX

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
# the Content-Type of a share file; any other upload is an image/* one
ZIP_TYPE = "application/zip"
_ID = re.compile(r"[0-9a-f]{32}")
# formats kept as they are; any other image is stored as PNG
_SUFFIXES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


def save_share_upload(data: bytes) -> str:
    """
    Store a share file as it is, for `theme import`.

    Args:
        data (bytes): The .zip.

    Returns:
        str: The upload's id.

    Raises:
        Exception: If it is not a .zip.
    """
    if not zipfile.is_zipfile(BytesIO(data)):
        raise Exception("not a .zip")
    with new_folder(UPLOADS_DIR) as (upload_id, folder):
        (folder / "share.zip").write_bytes(data)
    return upload_id


def save_upload(data: bytes) -> str:
    """
    Store an image without its metadata.

    The EXIF orientation is applied to the pixels first, so the image keeps
    the way it looks.

    Args:
        data (bytes): The image file.

    Returns:
        str: The upload's id.

    Raises:
        Exception: If Pillow cannot decode the image.
    """
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(BytesIO(data)) as img:
            image_format = img.format or ""
            image = ImageOps.exif_transpose(img)
    except UnidentifiedImageError as e:
        raise Exception("not an image Pillow can read") from e
    except Exception as e:
        # Pillow raises several types for a file it cannot decode
        raise Exception(f"not an image: {e}") from e

    # Pillow writes some metadata from `info` on save, EXIF and XMP included.
    # Only the color profile stays, since the colors depend on it, and a
    # transparent color moves into an alpha channel.
    if "transparency" in image.info:
        image = image.convert("RGBA")
    icc_profile = image.info.get("icc_profile")
    image.info = {}
    options: dict[str, object] = {}
    if icc_profile:
        options["icc_profile"] = icc_profile
    if image_format in ("JPEG", "WEBP"):
        options["quality"] = 95
    if image_format not in _SUFFIXES:
        image_format = "PNG"
        if image.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
            image = image.convert("RGBA")

    with new_folder(UPLOADS_DIR) as (upload_id, folder):
        path = folder / f"wallpaper{_SUFFIXES[image_format]}"
        image.save(path, format=image_format, **options)
    log.debug(f'upload "{upload_id}" saved')
    return upload_id


def upload_path(image: str) -> Path:
    """
    The file of an upload.

    Args:
        image (str): `upload:<id>`.

    Returns:
        Path: The stored image.

    Raises:
        Exception: If the id is malformed, or the upload is gone.
    """
    upload_id = image.removeprefix(UPLOAD_PREFIX)
    if not _ID.fullmatch(upload_id):
        raise Exception(f'"{image}" is not an upload id')
    folder = UPLOADS_DIR / upload_id
    if folder.is_dir():
        # an upload in use, such as an editor draft's wallpaper, stays
        os.utime(folder)
        for path in folder.iterdir():
            return path
    raise Exception(f'upload "{upload_id}" not found: uploads go after an hour unused')


def _resolve(image: str) -> str:
    return str(upload_path(image)) if image.startswith(UPLOAD_PREFIX) else image


def _with_upload_wallpapers(file: dict[str, Any]) -> dict[str, Any]:
    """theme.yaml content with the file of each `upload:<id>` wallpaper."""
    file = deepcopy(file)
    modes = file.get("modes")
    for holder in [file, *(modes.values() if isinstance(modes, dict) else [])]:
        if not isinstance(holder, dict):
            continue
        key = "wallpaper"
        if isinstance(holder.get(key), dict):
            holder, key = holder[key], "path"
        if isinstance(holder.get(key), str):
            holder[key] = _resolve(holder[key])
    return file


def with_upload_files(command: Command) -> Command:
    """
    Replace the `upload:<id>` images of a command with their files.

    Args:
        command (Command): The command.

    Returns:
        Command: The command, with a path for each upload.

    Raises:
        Exception: If an id is malformed, or its upload is gone.
    """
    match command:
        case Gen():
            images = [_resolve(image) for image in command.images]
            return command.model_copy(update={"images": images})
        case ThemeUpdate() | ThemePreview():
            file = _with_upload_wallpapers(command.file)
            return command.model_copy(update={"file": file})
        case ThemeDict(file=dict(draft)):
            file = _with_upload_wallpapers(draft)
            return command.model_copy(update={"file": file})
        case PaletteGenerate(image=str(image)):
            return command.model_copy(update={"image": _resolve(image)})
        case ThemeImport():
            return command.model_copy(update={"archive": _resolve(command.archive)})
    return command

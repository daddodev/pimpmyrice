"""
Images the app sends to the daemon for `gen`, in `UPLOADS_DIR`.

An upload is decoded and encoded again without its metadata, so a phone
photo keeps no location or camera data. `gen` names it as `upload:<id>`,
and the command route replaces that with the file before the command is
queued, so the managers only see paths. Uploads older than an hour are
deleted.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from io import BytesIO
from pathlib import Path

from pimpmyrice.commands import Command, Gen
from pimpmyrice.config_paths import UPLOADS_DIR
from pimpmyrice.protocol import UPLOAD_PREFIX

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_MAX_AGE = 3600
_ID = re.compile(r"[0-9a-f]{32}")
# formats kept as they are; any other image is stored as PNG
_SUFFIXES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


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

    remove_old_uploads()
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    upload_id = secrets.token_hex(16)
    path = UPLOADS_DIR / f"{upload_id}{_SUFFIXES[image_format]}"
    try:
        with open(path, "xb") as f:
            image.save(f, format=image_format, **options)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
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
    for path in UPLOADS_DIR.glob(f"{upload_id}.*"):
        return path
    raise Exception(f'upload "{upload_id}" not found: uploads are kept for an hour')


def with_upload_files(command: Command) -> Command:
    """
    Replace the `upload:<id>` images of a `gen` with their files.

    Args:
        command (Command): The command.

    Returns:
        Command: The command, with a path for each upload.

    Raises:
        Exception: If an id is malformed, or its upload is gone.
    """
    if not isinstance(command, Gen):
        return command
    images = [
        str(upload_path(image)) if image.startswith(UPLOAD_PREFIX) else image
        for image in command.images
    ]
    return command.model_copy(update={"images": images})


def remove_old_uploads() -> None:
    """
    Delete the uploads older than an hour.

    Returns:
        None
    """
    if not UPLOADS_DIR.is_dir():
        return
    cutoff = time.time() - _MAX_AGE
    for path in UPLOADS_DIR.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError as e:
            log.debug(f'failed to remove upload "{path}": {e!r}')

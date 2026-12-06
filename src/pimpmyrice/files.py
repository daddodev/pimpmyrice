import io
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

from pimpmyrice.config_paths import (
    JSON_SCHEMA_DIR,
    LOGS_DIR,
    MODULES_DIR,
    PALETTE_GENERATORS_DIR,
    PALETTES_DIR,
    PIMP_CACHE_DIR,
    PIMP_RUNTIME_DIR,
    STYLES_DIR,
    TEMP_DOWNLOADS_DIR,
    THEMES_DIR,
    THUMBNAILS_DIR,
)

log = logging.getLogger(__name__)

YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
SCHEMA_FILE_NAMES = {"theme.yaml", "module.yaml"}
SCHEMA_COMMENT = "# yaml-language-server: $schema="
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def resolve_link(file: Path) -> Path:
    """
    Follow a symlink to the file it points to.

    A dangling link resolves to the path it would create.

    Args:
        file (Path): Path that may be a symlink.

    Returns:
        Path: The final target, or `file` itself when it is not a link.

    Raises:
        Exception: If the link is part of a loop.
    """
    if not file.is_symlink():
        return file
    try:
        return Path(os.path.realpath(file, strict=True))
    except FileNotFoundError:
        target = Path(os.path.realpath(file))
    except OSError as e:
        raise Exception(f'cannot follow symlink "{file}": {e}') from None
    # Non-strict resolution can lead back to a link, for example through a
    # missing directory as in "missing/../file"; writing there would replace
    # the link with a regular file.
    if target.is_symlink() or target == file.absolute():
        raise Exception(
            f'cannot save through symlink "{file}": its target leads back to a link'
        )
    return target


def write_atomic(file: Path, content: str) -> None:
    """
    Write text to a file through a temporary file and a rename.

    An interrupted write leaves the old file in place instead of a cut one.
    A symlink keeps pointing at its target, which gets the new content, so
    files managed by a dotfiles repository stay linked.

    Args:
        file (Path): Output path.
        content (str): Text to write.

    Returns:
        None
    """
    target = resolve_link(file)
    exists = target.exists()
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    # A new file gets 0o666 minus the umask, as open(file, "w") would. When
    # replacing a file, the temporary file stays private until it has the
    # old file's mode, so a stricter mode never exposes the new content.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 if exists else 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        # On Windows the mode is only the read-only flag, which would make
        # the temporary file impossible to clean up if the replace fails.
        if exists and os.name != "nt":
            shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            log.warning(f'could not remove temporary file "{tmp}"')
        raise


def load_yaml(file: Path) -> dict[str, Any]:
    """
    Load a YAML file into a dict.

    Args:
        file (Path): Path to YAML file.

    Returns:
        dict[str, Any]: Parsed data.
    """
    with open(file, encoding="utf-8") as f:
        data = yaml.load(f, Loader=YAML_LOADER)
        if data is None:
            data = {}

        if not isinstance(data, dict):
            raise Exception(f"expected type dict, found {type(data).__name__}")

        return data


def _kind(value: Any) -> type:
    # bool before int: True == 1, but a saved bool must not become an int
    for kind in (bool, int, float, str, dict, list):
        if isinstance(value, kind):
            return kind
    return type(value)


def _same_data(a: Any, b: Any) -> bool:
    if _kind(a) is not _kind(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same_data(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(_same_data, a, b))
    return bool(a == b)


def _drop_key(node: Any, key: Any) -> None:
    """Delete a key from a ruamel mapping, keeping the comment lines below it."""
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken

    keys = list(node)
    index = keys.index(key)
    slot = node.ca.items.get(key)
    del node[key]

    # ruamel stores the full-line comments that follow an entry with that
    # entry, so deleting it would delete them too. They move in front of the
    # next key, or to the end of the mapping.
    token = slot[2] if slot and len(slot) > 2 else None
    if token is None or "\n" not in token.value:
        return
    rest = token.value.split("\n", 1)[1]
    if not rest.strip():
        return
    comment = CommentToken(rest, CommentMark(0), None)
    if index + 1 < len(keys):
        next_slot = node.ca.items.setdefault(keys[index + 1], [None] * 4)
        next_slot[1] = [comment, *(next_slot[1] or [])]
    else:
        node.ca.end = [comment, *(node.ca.end or [])]


def _update_node(old: Any, new: Any) -> Any:
    """
    Make a ruamel round-trip node match new data, reusing matching nodes.

    Kept keys keep their order and comments, removed keys go, and new keys
    are appended.
    """
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    if isinstance(old, CommentedMap) and isinstance(new, dict):
        for key in [k for k in old if k not in new]:
            _drop_key(old, key)
        for key, value in new.items():
            old[key] = _update_node(old[key], value) if key in old else value
        return old
    if isinstance(old, CommentedSeq) and isinstance(new, list):
        del old[len(new) :]
        for i, value in enumerate(new):
            if i < len(old):
                old[i] = _update_node(old[i], value)
            else:
                old.append(value)
        return old
    return old if _same_data(old, new) else new


def _schema_ref(file: Path) -> str | None:
    schema_file = JSON_SCHEMA_DIR / f"{file.stem}.json"
    if (
        file.name not in SCHEMA_FILE_NAMES
        or file.parent.resolve() == JSON_SCHEMA_DIR.resolve()
        or not schema_file.exists()
    ):
        return None
    try:
        return os.path.relpath(schema_file, file.parent)
    except ValueError:
        # on Windows, a schema on another drive has no relative path
        return schema_file.as_uri()


def save_yaml(file: Path, data: dict[str, Any], schema_ref: str | None = None) -> None:
    """
    Save a dict to YAML, keeping the comments of the file it replaces.

    An existing file is updated in place: kept keys keep their order and
    comments, removed keys go and new keys are appended. theme.yaml and
    module.yaml get a yaml-language-server schema comment on the first line
    when they have none.

    Args:
        file (Path): Output path.
        data (dict[str, Any]): Data to serialize.
        schema_ref (str | None): Schema target for a new schema comment.
            Defaults to the relative path to the file's schema.

    Returns:
        None

    Raises:
        Exception: If the YAML would not load back to the same data.
    """
    # ruamel is slower to import than PyYAML and only saves need it
    from ruamel.yaml import YAML

    rt = YAML(typ="rt")
    # PyYAML reads YAML 1.1, so ruamel must quote strings such as "yes" or
    # "1:30" the way 1.1 needs. Version 1.1 also makes it emit a "%YAML 1.1"
    # directive, removed below.
    rt.version = (1, 1)
    rt.allow_duplicate_keys = True
    rt.indent(mapping=4, sequence=4, offset=0)
    # wrapped lines would split long commands
    rt.width = 1 << 16

    document: Any = data
    target = resolve_link(file)
    if target.exists():
        try:
            with open(target, encoding="utf-8") as f:
                document = _update_node(rt.load(f), data)
        except Exception as e:
            log.warning(f'could not keep the comments of "{file}": {e}')
            document = data

    stream = io.StringIO()
    rt.dump(document, stream)
    dump = stream.getvalue().removeprefix("%YAML 1.1\n---\n")

    if not dump.startswith(SCHEMA_COMMENT):
        schema_ref = schema_ref or _schema_ref(file)
        if schema_ref:
            dump = f"{SCHEMA_COMMENT}{schema_ref}\n\n{dump}"

    loaded = yaml.load(dump, Loader=YAML_LOADER)
    if not _same_data({} if loaded is None else loaded, data):
        raise Exception(f'cannot save "{file}": the YAML does not load back the same')

    write_atomic(file, dump)


def load_json(file: Path) -> dict[str, Any]:
    """
    Load a JSON file into a dict and strip $schema.

    Args:
        file (Path): Path to JSON file.

    Returns:
        dict[str, Any]: Parsed data.
    """
    with open(file, encoding="utf-8") as f:
        data = json.load(f)

        if data is None:
            data = {}

        data.pop("$schema", None)

        return data  # type: ignore


def save_json(file: Path, data: dict[str, Any]) -> None:
    """
    Save a dict to JSON.

    Args:
        file (Path): Output path.
        data (dict[str, Any]): Data to serialize.

    Returns:
        None
    """
    write_atomic(file, json.dumps(data, indent=4))


def import_image(image_path: Path, theme_dir: Path) -> Path:
    """
    Copy an image into a theme directory.

    Args:
        image_path (Path): Source image path.
        theme_dir (Path): Destination theme directory.

    Returns:
        Path: Destination file path.
    """
    if (
        not image_path.exists() or not image_path.is_file()
    ):  # to do: process files/folders
        raise FileNotFoundError(f'file not found at "{image_path}"')

    dest = theme_dir / image_path.name
    if (dest).exists():
        raise Exception(f'file already exists at "{dest}"')

    shutil.copy(image_path, theme_dir)
    log.debug(f'image "{image_path}" copied to {dest}')
    return dest


def create_config_dirs() -> None:
    """
    Ensure config directories exist.

    Returns:
        None
    """
    for dir in [
        THEMES_DIR,
        STYLES_DIR,
        PALETTES_DIR,
        MODULES_DIR,
        PALETTE_GENERATORS_DIR,
        PIMP_RUNTIME_DIR,
        PIMP_CACHE_DIR,
        JSON_SCHEMA_DIR,
        TEMP_DOWNLOADS_DIR,
        THUMBNAILS_DIR,
        LOGS_DIR,
    ]:
        dir.mkdir(exist_ok=True, parents=True)


def download_file(url: str, destination: Path = TEMP_DOWNLOADS_DIR) -> Path:
    """
    Download a file to a destination directory, guessing extension.

    The file name comes from the URL, reduced to letters, digits, ".", "_"
    and "-", so it is safe to use in shell commands. An existing file is not
    overwritten: the name gets a "_2", "_3", ... suffix.

    This blocks; call it with asyncio.to_thread from async code.

    Args:
        url (str): HTTP(S) URL.
        destination (Path): Destination dir. Defaults to TEMP_DOWNLOADS_DIR.

    Returns:
        Path: Path to downloaded file.
    """
    import requests

    with requests.get(url, stream=True, timeout=30) as response:
        if response.status_code != 200:
            raise Exception(
                f"failed to download image, status code {response.status_code}"
            )

        content_type = response.headers.get("content-type")
        file_extension = (
            mimetypes.guess_extension(content_type.split(";")[0].strip())
            if content_type
            else None
        )
        if not file_extension:
            file_extension = ".jpg"

        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).lstrip("._-")
        if not filename:
            filename = "download"
        if not filename.endswith(file_extension):
            filename = filename + file_extension

        stem = filename.removesuffix(file_extension)
        # Windows reserves these names before the first dot, whatever follows
        if stem.split(".")[0].upper() in WINDOWS_RESERVED_NAMES:
            stem = f"_{stem}"

        # "xb" claims a free name atomically; a concurrent download that took
        # it first moves this one on to the next suffix
        n = 1
        while True:
            save_path = destination / (
                f"{stem}{file_extension}" if n == 1 else f"{stem}_{n}{file_extension}"
            )
            try:
                file = open(save_path, "xb")
                break
            except FileExistsError:
                n += 1

        try:
            with file:
                for chunk in response.iter_content(chunk_size=8192):
                    file.write(chunk)
        except BaseException:
            save_path.unlink(missing_ok=True)
            raise

    return save_path

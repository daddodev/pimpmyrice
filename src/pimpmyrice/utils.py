from __future__ import annotations

import logging
import os
import time
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil
from typing_extensions import TypeVar

from pimpmyrice.config_paths import THUMBNAILS_DIR

log = logging.getLogger(__name__)


class Timer:
    """Monotonic wall-clock timer utility."""

    def __init__(self) -> None:
        self.start = time.perf_counter()

    @property
    def elapsed(self) -> float:
        """Seconds elapsed since construction."""
        return time.perf_counter() - self.start


class AttrDict(dict[str, Any]):
    """
    Dict allowing attribute accessing values using keys as attributes.

    Dict methods win over keys with the same name: use `d["items"]` for those.
    Allows deep-merging with `+` operator.
    Values in `other` take precedence over values in `self`.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        for k in self:
            if isinstance(self[k], dict):
                self[k] = AttrDict(self[k])

    def __setitem__(self, key: Any, value: Any) -> None:
        if isinstance(value, dict):
            value = AttrDict(value)
        super().__setitem__(key, value)

    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key) from None

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def __delattr__(self, key: str) -> None:
        try:
            del self[key]
        except KeyError:
            raise AttributeError(key) from None

    def __add__(self, other: DictOrAttrDict) -> AttrDict:
        """
        Deep-merge another mapping into a new `AttrDict`.
        Values in `other` take precedence over values in `self`.

        Args:
            other (DictOrAttrDict): Mapping to merge in.

        Returns:
            AttrDict: Merged copy.
        """

        def merged(base: AttrDict, to_add: AttrDict) -> AttrDict:
            base = deepcopy(base)
            to_add = deepcopy(to_add)
            for k, v in to_add.items():
                if isinstance(v, (dict, AttrDict)):
                    if k in base and isinstance(base[k], (dict, AttrDict)):
                        base[k] = merged(base[k], to_add[k])
                    else:
                        base[k] = to_add[k]
                else:
                    base[k] = v
            return base

        return merged(self, AttrDict(other))


DictOrAttrDict = TypeVar("DictOrAttrDict", dict[str, Any], AttrDict)


def is_process_running(name: str | None = None, pid: int | None = None) -> bool:
    """
    Check if a process is running by name or PID (mutually exclusive).

    A name matches the process name, the basename of its executable or of its
    first argument, and the `.{name}-wrapped` name of Nix wrappers.

    Args:
        name (str | None): Process name to look for.
        pid (int | None): Process ID to look for.

    Returns:
        bool: True if a matching process is found.

    Raises:
        Exception: If both or neither of `name` and `pid` are provided.
    """
    if (not name and not pid) or (name and pid):
        raise Exception("provide either process pid or name")

    if pid:
        return pid > 0 and psutil.pid_exists(pid)

    wrapped = f".{name}-wrapped"
    for proc in psutil.process_iter(["name", "exe", "cmdline"]):
        try:
            info = proc.info
            candidates = {info["name"]}
            if info["exe"]:
                candidates.add(os.path.basename(info["exe"]))
            if info["cmdline"]:
                candidates.add(os.path.basename(info["cmdline"][0]))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if name in candidates or wrapped in candidates:
            return True
    return False


def is_locked(lockfile: Path) -> tuple[bool, int]:
    """
    Determine whether a lockfile is held by a live process.

    Deletes a stale lockfile: a dead PID, or an empty or garbled file.

    Args:
        lockfile (Path): Path to lockfile containing the holder PID.

    Returns:
        tuple[bool, int]: (locked, pid). If unlocked, pid is 0.
    """
    try:
        content = lockfile.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, 0

    try:
        file_pid = int(content.strip())
    except ValueError:
        file_pid = 0

    if file_pid > 0 and is_process_running(pid=file_pid):
        return True, file_pid

    lockfile.unlink(missing_ok=True)
    return False, 0


class Lock:
    """PID file lock context manager. Raises if a live process holds it."""

    def __init__(self, lockfile: Path) -> None:
        self.lockfile = lockfile

    def __enter__(self) -> None:
        """Create the lockfile atomically, recovering a stale one once."""
        # Write the PID to a temporary file and hard-link it into place: the
        # link fails if the lockfile exists, and the lockfile is never seen
        # empty, which `is_locked` would treat as stale.
        tmp = self.lockfile.with_name(f".{self.lockfile.name}.{uuid4().hex}")
        tmp.write_text(str(os.getpid()), encoding="utf-8")
        try:
            for _ in range(2):
                try:
                    os.link(tmp, self.lockfile)
                    return
                except FileExistsError:
                    locked, pid = is_locked(self.lockfile)
                    if locked:
                        raise Exception(
                            f'"{self.lockfile.name}" is held by process {pid}'
                        ) from None
        finally:
            tmp.unlink(missing_ok=True)
        raise Exception(f'could not acquire "{self.lockfile.name}"')

    def __exit__(self, *_: Any) -> None:
        """Release the lock by removing the lockfile."""
        self.lockfile.unlink(missing_ok=True)


def get_thumbnail(image_path: Path, max_px: int = 512) -> Path:
    """
    Create (or reuse) a square-bounded thumbnail next to the image.

    Args:
        image_path (Path): Source image path.
        max_px (int): Max width/height of the thumbnail. Defaults to 512.

    Returns:
        Path: Path to the generated thumbnail file.
    """
    from PIL import Image

    thumb_path = (
        THUMBNAILS_DIR
        / image_path.parent.name
        / f".{image_path.stem}_{max_px}{image_path.suffix}"
    )

    if thumb_path.is_file():
        return thumb_path

    thumb_path.parent.mkdir(parents=True, exist_ok=True)

    log.debug(f"generating thumbnail for {image_path}")

    with Image.open(image_path) as img:
        img.thumbnail((max_px, max_px))
        img.save(thumb_path)

    log.debug(f'thumbnail generated for "{image_path}"')

    return thumb_path

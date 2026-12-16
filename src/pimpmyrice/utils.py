from __future__ import annotations

import asyncio
import contextvars
import difflib
import hashlib
import logging
import os
import secrets
import sys
import time
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

import psutil
from typing_extensions import TypeVar

from pimpmyrice.config_paths import THEMES_DIR, THUMBNAILS_DIR

if TYPE_CHECKING:
    from pydantic import ValidationError

log = logging.getLogger(__name__)


class Timer:
    """Monotonic wall-clock timer utility."""

    def __init__(self) -> None:
        self.start = time.perf_counter()

    @property
    def elapsed(self) -> float:
        """Seconds elapsed since construction."""
        return time.perf_counter() - self.start


T = TypeVar("T")


def closest_name(name: str, names: Iterable[str]) -> str | None:
    """
    The name in `names` closest to `name`, if one is close enough.

    Args:
        name (str): A name that is not in `names`.
        names (Iterable[str]): The existing names.

    Returns:
        str | None: The closest name, or None.
    """
    close = difflib.get_close_matches(name, list(names), n=1, cutoff=0.6)
    return close[0] if close else None


def validation_message(error: ValidationError) -> str:
    """
    The first error of a pydantic validation, without pydantic's framing,
    for a short error line.

    Args:
        error (ValidationError): The error.

    Returns:
        str: Its first message, after the dotted location of the value.
    """
    first = error.errors()[0]
    # a validator's own message, without pydantic's "Value error, " prefix
    cause = first.get("ctx", {}).get("error")
    message = str(cause) if cause else first["msg"]
    location = ".".join(str(part) for part in first["loc"])
    return f"{location}: {message}" if location else message


def not_found(
    kind: str, name: str, names: Iterable[str], where: str | None = None
) -> Exception:
    """
    The error for a missing name, suggesting the closest existing one.

    Args:
        kind (str): What the name names, such as "theme".
        name (str): The missing name.
        names (Iterable[str]): The existing names.
        where (str | None): What holds the names, such as 'theme "nord"'.

    Returns:
        Exception: The error to raise.
    """
    message = f'{kind} "{name}" not found'
    if where:
        message += f" in {where}"
    if suggestion := closest_name(name, names):
        message += f', did you mean "{suggestion}"?'
    return Exception(message)


async def run_in_thread(fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """
    Run a blocking function in a thread and return its result.

    A thread cannot be stopped. On cancellation `asyncio.to_thread` raises at
    once and leaves the function running, so a caller could release a lock
    while the function still writes files. Here a cancelled caller first
    waits for the function to return, then gets the CancelledError.

    Args:
        fn (Callable[..., T]): Blocking function.
        *args (Any): Positional arguments for `fn`.
        **kwargs (Any): Keyword arguments for `fn`.

    Returns:
        T: What `fn` returns.
    """

    def call() -> T:
        try:
            return fn(*args, **kwargs)
        except StopIteration as e:
            # futures refuse StopIteration; before Python 3.12 the await hangs
            raise RuntimeError(f"function raised {e!r}") from e

    # A future, not a task: asyncio.run cancels the tasks left when it ends.
    future = asyncio.get_running_loop().run_in_executor(
        None, partial(contextvars.copy_context().run, call)
    )
    # asyncio.wait never cancels the future and, unlike asyncio.shield on
    # Python 3.14, never reports an exception the function raises late
    try:
        await asyncio.wait([future])
    except asyncio.CancelledError:
        while not future.done():
            try:
                await asyncio.wait([future])
            except asyncio.CancelledError:
                pass
        # nobody reads the result now; an exception would be logged as
        # never retrieved
        if not future.cancelled():
            future.exception()
        raise
    return future.result()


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


# fds of the locks this process holds. A forked child closes its copies, so it
# does not keep a lock alive after the holder dies.
_held_lock_fds: set[int] = set()
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _close_held_locks_in_child() -> None:
    # Closing only drops the child's reference. Unlocking would release the
    # parent's lock, because both fds share one open file description.
    for fd in _held_lock_fds:
        try:
            os.close(fd)
        except OSError:
            pass
    _held_lock_fds.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_close_held_locks_in_child)


# Windows locks a byte far past the PID, because its byte-range locks are
# mandatory and would otherwise block readers of the PID at offset 0.
_WIN_LOCK_OFFSET = 1 << 30
_MAX_PID = (1 << 31) - 1


def _try_lock(fd: int, exclusive: bool) -> bool:
    """Take a non-blocking lock on `fd`. Returns False if another holds it."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    import fcntl

    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


def _read_pid(fd: int) -> int:
    """Read the holder PID from `fd`, or 0 if it cannot be read or parsed."""
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        pid = int(os.read(fd, 32).decode("ascii").strip())
    except (OSError, ValueError):
        return 0
    return pid if 0 < pid <= _MAX_PID else 0


def is_locked(lockfile: Path) -> tuple[bool, int]:
    """
    Determine whether a process holds the lock on `lockfile`.

    Probes the OS advisory lock that `Lock` takes, so a stale file or a PID
    reused by another process never counts as locked.

    Args:
        lockfile (Path): Path to the lockfile.

    Returns:
        tuple[bool, int]: (locked, pid). pid is 0 if unlocked or unreadable.
    """
    try:
        fd = os.open(lockfile, os.O_RDONLY | _O_NOFOLLOW)
    except OSError:
        return False, 0
    try:
        try:
            free = _try_lock(fd, exclusive=False)
        except OSError as e:
            log.debug(f'could not probe "{lockfile}": {e}')
            return False, 0
        if not free and sys.platform == "win32":
            # msvcrt has no shared lock, so an overlapping probe from another
            # process looks like a holder. Probes are brief; retry past them.
            for _ in range(2):
                time.sleep(0.01)
                try:
                    free = _try_lock(fd, exclusive=False)
                except OSError:
                    break
                if free:
                    break
        if free:
            _unlock(fd)
            return False, 0
        return True, _read_pid(fd)
    finally:
        os.close(fd)


class Lock:
    """
    Exclusive lock on a file holding the holder's PID.

    Uses an OS advisory lock, which the OS releases when the holder exits,
    however it exits. The file is never deleted: deleting it would let a new
    process lock a fresh file while another still holds the old one.
    """

    def __init__(self, lockfile: Path, wait: float = 0.2) -> None:
        """
        Args:
            lockfile (Path): The lock file.
            wait (float): Seconds to wait for another holder to let go.
        """
        self.lockfile = lockfile
        self._wait = wait
        self._fd: int | None = None
        self._pid = 0

    def __enter__(self) -> None:
        """Take the lock, retrying for `wait` seconds, then write the PID."""
        try:
            # no symlinks: locking truncates the file
            fd = os.open(self.lockfile, os.O_RDWR | os.O_CREAT | _O_NOFOLLOW, 0o644)
        except PermissionError as e:
            # usually left behind by `sudo pimp`
            culprit = self.lockfile if self.lockfile.exists() else self.lockfile.parent
            raise PermissionError(
                f'cannot open lock file "{self.lockfile}": {e.strerror}. '
                f'Another user, for example root, probably owns "{culprit}".'
            ) from e
        try:
            # Retry at least briefly so a concurrent `is_locked` probe, which
            # holds the lock for microseconds, does not fail acquisition.
            deadline = time.monotonic() + self._wait
            while not _try_lock(fd, exclusive=True):
                if time.monotonic() >= deadline:
                    raise Exception(
                        f'"{self.lockfile.name}" is held by process {_read_pid(fd)}'
                    )
                time.sleep(0.02)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        self._pid = os.getpid()
        _held_lock_fds.add(fd)

    def __exit__(self, *_: Any) -> None:
        """Clear the PID and release the lock."""
        fd, self._fd = self._fd, None
        # A forked child closed its copy at fork; the number may now belong
        # to another file, and unlocking would release the parent's lock.
        if fd is None or os.getpid() != self._pid:
            return
        _held_lock_fds.discard(fd)
        try:
            os.ftruncate(fd, 0)
            _unlock(fd)
        finally:
            os.close(fd)


def thumbnail_path(image_path: Path, max_px: int = 512) -> Path:
    """
    Return where the thumbnail of an image is cached.

    Thumbnails of theme images live in `thumbnails/<theme>/`, keeping the
    image's subdirectory inside the theme. Images outside THEMES_DIR live in
    `thumbnails/_external/`, named by a hash of their resolved path so that
    different files with the same name do not share a thumbnail, and so a
    long file name cannot exceed the file system's limit. Paths are resolved
    first, so `..` in a wallpaper path cannot place a thumbnail outside
    THUMBNAILS_DIR.

    Args:
        image_path (Path): Source image path.
        max_px (int): Max width/height of the thumbnail. Defaults to 512.

    Returns:
        Path: Thumbnail path, which may not exist yet.
    """
    resolved = image_path.resolve()
    themes_dir = THEMES_DIR.resolve()
    thumbs_dir = THUMBNAILS_DIR.resolve()
    if resolved.is_relative_to(themes_dir):
        thumb_path = (
            thumbs_dir
            / resolved.parent.relative_to(themes_dir)
            / f".{resolved.stem}_{max_px}{resolved.suffix}"
        )
    else:
        digest = hashlib.sha1(os.fsencode(resolved)).hexdigest()
        thumb_path = thumbs_dir / "_external" / f".{digest}_{max_px}{resolved.suffix}"

    if not thumb_path.resolve().is_relative_to(thumbs_dir):
        raise ValueError(f'thumbnail path "{thumb_path}" is outside "{thumbs_dir}"')
    return thumb_path


def get_thumbnail(image_path: Path, max_px: int = 512) -> Path:
    """
    Create a square-bounded thumbnail, or reuse a cached one.

    The thumbnail lives at `thumbnail_path(image_path, max_px)`. It carries
    its image's mtime and is regenerated when the two differ. If the image
    is gone, the cached thumbnail is returned.

    Args:
        image_path (Path): Source image path.
        max_px (int): Max width/height of the thumbnail. Defaults to 512.

    Returns:
        Path: Path to the generated thumbnail file.
    """
    from PIL import Image

    thumb_path = thumbnail_path(image_path, max_px)

    try:
        image_stat = image_path.stat()
    except FileNotFoundError:
        if thumb_path.is_file():
            return thumb_path
        raise

    if thumb_path.is_file() and thumb_path.stat().st_mtime_ns == image_stat.st_mtime_ns:
        return thumb_path

    thumb_path.parent.mkdir(parents=True, exist_ok=True)

    log.debug(f"generating thumbnail for {image_path}")

    # A temporary file renamed into place: the daemon may serve this
    # thumbnail while an apply makes it. The suffix keeps the image format,
    # and the short name fits wherever the thumbnail's own name fits.
    tmp = thumb_path.with_name(f".{secrets.token_hex(8)}{thumb_path.suffix}")
    try:
        with Image.open(image_path) as img:
            img.thumbnail((max_px, max_px))
            img.save(tmp)
        os.utime(tmp, ns=(image_stat.st_atime_ns, image_stat.st_mtime_ns))
        os.replace(tmp, thumb_path)
    finally:
        tmp.unlink(missing_ok=True)

    log.debug(f'thumbnail generated for "{image_path}"')

    return thumb_path

"""
Install the Python packages that modules list in `python_dependencies`.

Each set of requirements gets its own directory under PYTHON_PACKAGES_DIR,
named after the interpreter and a hash of the requirements, the interpreter
and the packages pimp runs with. uv installs into a temporary directory that
is then renamed, so a directory that exists is complete. The one in use goes
on sys.path after pimp's own packages and before the directories used earlier
in the process.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.metadata
import logging
import os
import platform
import re
import shutil
import sys
import time
from functools import cache
from pathlib import Path
from uuid import uuid4

from pimpmyrice.config_paths import PYTHON_PACKAGES_DIR
from pimpmyrice.module_utils import _kill_process_tree, redact_url

log = logging.getLogger(__name__)

# PEP 440 public versions; anything else would break the constraints file
_VERSION = re.compile(r"[0-9][0-9A-Za-z.!]*")

# Another pimp, such as a development checkout next to an installed one,
# keeps its own directory. Each lives until it goes this long unused.
_KEEP_UNUSED_SECONDS = 30 * 24 * 3600


def _ours(path: str) -> bool:
    """Whether a sys.path entry is one of the package directories."""
    return Path(path).parent == PYTHON_PACKAGES_DIR


@cache
def pimp_constraints() -> str:
    """
    Pin every distribution pimp can import, one `name==version` per line.

    The resolver then keeps the versions pimp has loaded, so a module that
    needs another version fails at install instead of at import.

    Returns:
        str: The constraints file.
    """
    paths = [path for path in sys.path if not _ours(path)]
    pins: dict[str, str] = {}
    for dist in importlib.metadata.distributions(path=paths):
        name = dist.name
        # a distro build such as 2.31.0+dfsg pins its upstream release
        version = (dist.version or "").split("+")[0]
        if not name or not _VERSION.fullmatch(version):
            continue
        # the first one on sys.path is the one Python imports
        pins.setdefault(re.sub(r"[-_.]+", "-", name).lower(), f"{name}=={version}")
    return "".join(f"{pin}\n" for _, pin in sorted(pins.items()))


def packages_dir(requirements: list[str]) -> Path:
    """
    The directory for a set of requirements.

    Args:
        requirements (list[str]): Sorted, unique requirements.

    Returns:
        Path: Its directory under PYTHON_PACKAGES_DIR, which may not exist.
    """
    # The values of the environment markers a requirement can test, besides
    # the cache tag. Not platform_release and platform_version, which change
    # with every kernel update and which packages almost never test. Not the
    # interpreter's path either: Nix gives each rebuild of the same Python a
    # new one.
    interpreter = [
        platform.python_version(),
        getattr(sys, "abiflags", ""),
        sys.platform,
        platform.machine(),
    ]
    key = "\n".join([*interpreter, "", *requirements, "", pimp_constraints()])
    digest = hashlib.sha256(key.encode()).hexdigest()[:16]
    return PYTHON_PACKAGES_DIR / f"{sys.implementation.cache_tag}-{digest}"


async def install_packages(requirements: list[str]) -> None:
    """
    Make `requirements` importable, installing them the first time.

    Args:
        requirements (list[str]): Sorted, unique requirements.

    Returns:
        None

    Raises:
        Exception: If uv is missing or fails. The packages in use stay.
    """
    if not requirements:
        return
    target = packages_dir(requirements)
    if not target.is_dir():
        await _build(requirements, target)
        _remove_unused(target)
    _activate(target)


def _uv() -> str:
    """The uv program, from its Python package or from PATH."""
    if getattr(sys, "frozen", False):
        raise Exception(
            "this pimp build cannot install python packages: install "
            "pimpmyrice from PyPI to use modules with python_dependencies"
        )
    try:
        from uv import find_uv_bin

        return find_uv_bin()
    except (ImportError, FileNotFoundError):
        # distro packages ship uv as a program, without its Python package
        if path := shutil.which("uv"):
            return path
    raise Exception("installing python packages needs uv, which is not installed")


async def _build(requirements: list[str], target: Path) -> None:
    """Install `requirements` into a new directory and rename it to `target`."""
    # a requirement can be a URL with credentials
    listed = redact_url(", ".join(requirements))
    log.info(f"installing python packages: {listed}")
    PYTHON_PACKAGES_DIR.mkdir(parents=True, exist_ok=True)
    build = target.with_name(f".{target.name}.{uuid4().hex[:8]}.tmp")
    build.mkdir()
    try:
        requirements_file = build / "requirements.txt"
        requirements_file.write_text(
            "".join(f"{r}\n" for r in requirements), encoding="utf-8"
        )
        constraints_file = build / "constraints.txt"
        constraints_file.write_text(pimp_constraints(), encoding="utf-8")

        proc = await asyncio.create_subprocess_exec(
            _uv(),
            "pip",
            "install",
            "--python",
            sys.executable,
            "--target",
            str(build),
            "--constraints",
            str(constraints_file),
            "--requirements",
            str(requirements_file),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, err = await proc.communicate()
        except asyncio.CancelledError:
            await _kill_process_tree(proc)
            raise
        if proc.returncode != 0:
            raise Exception(
                f"uv could not install {listed}:\n"
                + redact_url(err.decode(errors="replace").strip())
            )
        log.debug(redact_url(err.decode(errors="replace").strip()))

        try:
            build.rename(target)
        except OSError:
            # another pimp process installed the same set first
            if not target.is_dir():
                raise
    finally:
        shutil.rmtree(build, ignore_errors=True)


def _remove_unused(keep: Path) -> None:
    """
    Delete package directories unused for a month.

    Keeps `keep` and the directories on this process's sys.path. When the
    daemon runs, every command runs in it, so it never deletes what one of
    its scripts can still import.
    """
    cutoff = time.time() - _KEEP_UNUSED_SECONDS
    for path in PYTHON_PACKAGES_DIR.iterdir():
        try:
            if (
                path != keep
                and str(path) not in sys.path
                and path.stat().st_mtime < cutoff
            ):
                shutil.rmtree(path)
                log.debug(f'removed unused python packages "{path}"')
        except OSError as e:
            log.debug(f'could not remove "{path}": {e}')


def _activate(target: Path) -> None:
    """
    Put `target` on sys.path ahead of the other package directories.

    Those stay, behind it: in the daemon, a script of a disabled module can
    still be running with a set that includes that module, and _remove_unused
    keeps a directory for a month after its last use.
    """
    entry = str(target)
    # marks it used, for _remove_unused
    os.utime(target)
    ours = [path for path in sys.path if _ours(path)]
    if ours and ours[0] == entry:
        return
    if entry in sys.path:
        sys.path.remove(entry)
    others = [path for path in ours if path != entry]
    sys.path.insert(sys.path.index(others[0]) if others else len(sys.path), entry)
    importlib.invalidate_caches()

"""
Bundle the libraries that the COPR and PPA targets lack.

cyclopts 5 and rich-rst 2 are missing or too old on every release those
packages build for, and textual-image and traykit are missing. All four are
pure Python. This writes the wheels that uv.lock pins, checked against its
hashes and unpacked, into a tarball whose one top-level directory is
`vendor/`. The packages install that directory as /usr/share/pimpmyrice/vendor,
and their `pimp` launcher puts it first on sys.path.

traykit needs dbus-fast, which Debian and Ubuntu lack. dbus-fast has no
pure-Python wheel, but its modules run without their compiled versions, so
this copies the `.py` files from the sdist that uv.lock pins, with the sdist's
PKG-INFO as METADATA and its license.

Usage: python3 packaging/vendor.py OUT.tar.gz
"""

from __future__ import annotations

import gzip
import hashlib
import io
import sys
import tarfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

BUNDLED = ("cyclopts", "rich-rst", "textual-image", "traykit")
# name in uv.lock, import package
BUNDLED_FROM_SDIST = (("dbus-fast", "dbus_fast"),)
LOCK_FILE = Path(__file__).resolve().parent.parent / "uv.lock"


def locked_package(lock: dict[str, Any], name: str) -> dict[str, Any]:
    """The entry of `name` in uv.lock."""
    for package in lock["package"]:
        if package["name"] == name:
            return dict(package)
    raise SystemExit(f"{name} is not in uv.lock")


def locked_wheel(lock: dict[str, Any], name: str) -> dict[str, str]:
    """The pure-Python wheel that uv.lock pins for `name`."""
    wheels = [
        wheel
        for wheel in locked_package(lock, name).get("wheels", [])
        if wheel["url"].endswith("-none-any.whl")
    ]
    if len(wheels) != 1:
        raise SystemExit(f"{name}: uv.lock has no single pure-Python wheel")
    return dict(wheels[0])


def download(artifact: dict[str, str]) -> bytes:
    """Download a wheel or sdist and check it against its hash in uv.lock."""
    with urllib.request.urlopen(artifact["url"], timeout=60) as response:
        data: bytes = response.read()
    algorithm, _, digest = artifact["hash"].partition(":")
    if hashlib.new(algorithm, data).hexdigest() != digest:
        raise SystemExit(f"{artifact['url']}: the hash differs from uv.lock")
    return data


def add_file(tar: tarfile.TarFile, path: str, content: bytes) -> None:
    info = tarfile.TarInfo(f"vendor/{path}")
    info.size = len(content)
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(content))


def bundle_wheel(tar: tarfile.TarFile, lock: dict[str, Any], name: str) -> None:
    wheel = locked_wheel(lock, name)
    with zipfile.ZipFile(io.BytesIO(download(wheel))) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            path = PurePosixPath(member.filename)
            # a .data directory holds scripts or headers, which a
            # plain copy would not install
            unsafe = path.is_absolute() or ".." in path.parts
            if unsafe or path.parts[0].endswith(".data"):
                raise SystemExit(f"{name}: cannot bundle {member.filename}")
            add_file(tar, str(path), archive.read(member))
    print(f"bundled {wheel['url'].rsplit('/', 1)[1]}")


def bundle_sdist(
    tar: tarfile.TarFile, lock: dict[str, Any], name: str, module: str
) -> None:
    package = locked_package(lock, name)
    sdist = package["sdist"]
    dist_info = f"{module}-{package['version']}.dist-info"
    with tarfile.open(fileobj=io.BytesIO(download(sdist)), mode="r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            # <name>-<version>/<path inside the sdist>
            path = PurePosixPath(*PurePosixPath(member.name).parts[1:])
            if ".." in path.parts:
                raise SystemExit(f"{name}: cannot bundle {member.name}")
            if path == PurePosixPath("PKG-INFO"):
                target = f"{dist_info}/METADATA"
            elif path == PurePosixPath("LICENSE"):
                target = f"{dist_info}/licenses/LICENSE"
            elif path.parts[:2] == ("src", module) and path.suffix in (".py", ".typed"):
                target = str(PurePosixPath(*path.parts[1:]))
            else:
                continue
            extracted = archive.extractfile(member)
            assert extracted is not None
            add_file(tar, target, extracted.read())
    print(f"bundled the Python modules of {sdist['url'].rsplit('/', 1)[1]}")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} OUT.tar.gz")

    lock = tomllib.loads(LOCK_FILE.read_text(encoding="utf-8"))
    # Same lock, same bytes: Launchpad refuses a second upload of an orig
    # tarball under the same name with other contents. Members keep mtime 0.
    with (
        gzip.GzipFile(sys.argv[1], "wb", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as tar,
    ):
        for name in BUNDLED:
            bundle_wheel(tar, lock, name)
        for name, module in BUNDLED_FROM_SDIST:
            bundle_sdist(tar, lock, name, module)


if __name__ == "__main__":
    main()

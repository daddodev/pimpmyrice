"""
Bundle the libraries that the COPR and PPA targets lack.

cyclopts 5 and rich-rst 2 are missing or too old on every release those
packages build for, and textual-image is missing. All three are pure Python.
This writes the wheels that uv.lock pins, checked against its hashes and
unpacked, into a tarball whose one top-level directory is `vendor/`. The
packages install that directory as /usr/share/pimpmyrice/vendor, and their
`pimp` launcher puts it first on sys.path.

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

BUNDLED = ("cyclopts", "rich-rst", "textual-image")
LOCK_FILE = Path(__file__).resolve().parent.parent / "uv.lock"


def locked_wheel(lock: dict[str, Any], name: str) -> dict[str, str]:
    """The pure-Python wheel that uv.lock pins for `name`."""
    for package in lock["package"]:
        if package["name"] == name:
            wheels = [
                wheel
                for wheel in package.get("wheels", [])
                if wheel["url"].endswith("-none-any.whl")
            ]
            if len(wheels) != 1:
                raise SystemExit(f"{name}: uv.lock has no single pure-Python wheel")
            return dict(wheels[0])
    raise SystemExit(f"{name} is not in uv.lock")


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
            wheel = locked_wheel(lock, name)
            with urllib.request.urlopen(wheel["url"], timeout=60) as response:
                data = response.read()
            algorithm, _, digest = wheel["hash"].partition(":")
            if hashlib.new(algorithm, data).hexdigest() != digest:
                raise SystemExit(f"{wheel['url']}: the hash differs from uv.lock")

            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for member in archive.infolist():
                    if member.is_dir():
                        continue
                    path = PurePosixPath(member.filename)
                    # a .data directory holds scripts or headers, which a
                    # plain copy would not install
                    unsafe = path.is_absolute() or ".." in path.parts
                    if unsafe or path.parts[0].endswith(".data"):
                        raise SystemExit(f"{name}: cannot bundle {member.filename}")
                    content = archive.read(member)
                    info = tarfile.TarInfo(f"vendor/{path}")
                    info.size = len(content)
                    info.mode = 0o644
                    tar.addfile(info, io.BytesIO(content))
            print(f"bundled {wheel['url'].rsplit('/', 1)[1]}")


if __name__ == "__main__":
    main()

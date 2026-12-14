"""Build the Python archive that the PyApp executable embeds.

Downloads python-build-standalone's install-only archive for one target,
installs the locked requirements and pimpmyrice's wheel into it, and packs it
again as `<out>`, a zstd tarball with `python/` as its only top-level folder.

Usage: build_distribution.py <target> <requirements.txt> <wheel> <out.tar.zst>

Needs Python 3.14 for zstd in tarfile, and uv and curl on PATH.
"""

import hashlib
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

RELEASE = "20261124"
PYTHON = "3.12.16"
# The stripped install-only archives. The x86_64 Linux one is the baseline
# build, which runs on CPUs without AVX2.
SHA256 = {
    "x86_64-unknown-linux-gnu": "7e1adaea26c959d13aa1120be1ae62a1ea1bb52adcb382679fffe9217e22adff",
    "aarch64-unknown-linux-gnu": "518e24b37e356775d82d5609cd9d48e27e211381a39ae416381ba696bf76c25c",
    "x86_64-pc-windows-msvc": "96694b50dcfde13d56e40346ddaa552a9cd650290e9b933cecf83c1d82226960",
    "aarch64-apple-darwin": "9d6d9d0d85feda3f9cb4eb3e048f0fed21ed280feda087927eaa4fbc7124826f",
}


def download(target: str, dest: Path) -> None:
    name = f"cpython-{PYTHON}+{RELEASE}-{target}-install_only_stripped.tar.gz"
    url = (
        "https://github.com/astral-sh/python-build-standalone/releases/download/"
        f"{RELEASE}/{name}"
    )
    # curl, since a uv-managed Python may not find the system's certificates
    subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(dest), url], check=True)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    if digest != SHA256[target]:
        sys.exit(f"{name}: sha256 {digest}, expected {SHA256[target]}")


def main() -> None:
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    target, requirements, wheel, out = sys.argv[1:]
    if target not in SHA256:
        sys.exit(f"unknown target {target}, expected one of {', '.join(SHA256)}")

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        archive = work / "python.tar.gz"
        download(target, archive)
        with tarfile.open(archive) as tar:
            tar.extractall(work, filter="tar")

        python = (
            work / "python" / ("python.exe" if "windows" in target else "bin/python3")
        )
        install = ["uv", "pip", "install", "--python", str(python), "--no-deps"]
        # uv.lock's versions, checked against its hashes
        subprocess.run(
            [*install, "--require-hashes", "--requirements", requirements],
            check=True,
        )
        subprocess.run([*install, wheel], check=True)

        with tarfile.open(out, "w:zst", level=19) as tar:
            tar.add(work / "python", arcname="python")
    print(f"wrote {out}: {Path(out).stat().st_size / 2**20:.1f} MiB")


if __name__ == "__main__":
    main()

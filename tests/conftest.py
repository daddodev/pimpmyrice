import os
import shutil
from pathlib import Path

import pytest

# pimpmyrice computes its paths once, on first import, and test collection
# imports test files in any order. This file loads first, so every path lands
# in tests/files and no test reaches the real config. PIMP_TESTING makes
# pimpmyrice ignore the XDG variables, so they stay set for git and other
# programs; XDG_RUNTIME_DIR still moves, away from the running session.
FILES_DIR = Path(__file__).parent.resolve() / "files"
os.environ["PIMP_TESTING"] = "1"
os.environ["XDG_RUNTIME_DIR"] = str(FILES_DIR / ".run")


def empty_dir(directory: Path) -> None:
    """Remove a directory and its content, without following any symlink."""
    if directory.is_symlink():
        directory.unlink()
    elif directory.exists():
        shutil.rmtree(directory)


def pytest_sessionstart() -> None:
    # A symlink left in tests/files would let a test write a real file.
    empty_dir(FILES_DIR)

    from pimpmyrice import config_paths

    for name in ("PIMP_CONFIG_DIR", "PIMP_CACHE_DIR", "PIMP_RUNTIME_DIR"):
        path = getattr(config_paths, name).resolve()
        if not path.is_relative_to(FILES_DIR):
            pytest.exit(
                f"{name} is {path}, outside {FILES_DIR}: run pytest from the "
                "repository root",
                returncode=1,
            )

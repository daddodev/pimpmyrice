import os
import shutil
from pathlib import Path
from typing import Any

import pytest

# TODO

# Keep every pimpmyrice path in tests/files: XDG variables take precedence
# over PIMP_TESTING, and XDG_RUNTIME_DIR would reach a running daemon.
os.environ["PIMP_TESTING"] = "True"
os.environ.pop("XDG_CONFIG_HOME", None)
os.environ.pop("XDG_CACHE_HOME", None)
os.environ["XDG_RUNTIME_DIR"] = str(Path("./tests/files/.run").resolve())
from pimpmyrice.theme import ThemeManager


@pytest.fixture(scope="session", autouse=True)
def setup_environment() -> Any:
    files_dir = Path("./tests/files")
    yield
    if files_dir.exists():
        shutil.rmtree(files_dir)


@pytest.fixture
def tm() -> ThemeManager:
    return ThemeManager()


@pytest.mark.asyncio(scope="session")
async def test_install_module(tm: ThemeManager) -> None:
    await tm.mm.install_module("alacritty")


@pytest.mark.asyncio(scope="session")
async def test_gen_theme(tm: ThemeManager) -> None:
    await tm.generate_theme("./tests/example.jpg")


@pytest.mark.asyncio(scope="session")
async def test_set_random_theme(tm: ThemeManager) -> None:
    await tm.set_random_theme()

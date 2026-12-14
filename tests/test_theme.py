from pathlib import Path
from typing import Any

import pytest

from pimpmyrice.module_utils import remove_tree
from pimpmyrice.theme import ThemeManager

# TODO


@pytest.fixture(scope="session", autouse=True)
def setup_environment() -> Any:
    files_dir = Path("./tests/files")
    yield
    if files_dir.exists():
        remove_tree(files_dir)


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

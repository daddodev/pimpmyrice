import os
import runpy
import sys
from pathlib import Path

import pytest

import pimpmyrice.config_paths


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_testing_paths_stay_in_home(
    platform: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outside = tmp_path / "real"
    monkeypatch.setenv("PIMP_TESTING", "1")
    for variable in (
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
    ):
        monkeypatch.setenv(variable, str(outside / variable))
    monkeypatch.setattr(sys, "platform", platform)

    # a fresh copy of the module, so the imported one keeps its paths
    paths = runpy.run_path(pimpmyrice.config_paths.__file__)

    home = Path("./tests/files").resolve()
    assert paths["HOME_DIR"] == home
    for name in ("PIMP_CONFIG_DIR", "PIMP_CACHE_DIR", "PIMP_RUNTIME_DIR"):
        assert paths[name].is_relative_to(home), (name, paths[name])
    assert os.environ["APPDATA"] == str(outside / "APPDATA")


def test_imported_paths_are_in_test_home() -> None:
    # conftest.py sets PIMP_TESTING before this module imported config_paths
    files = Path(__file__).parent.resolve() / "files"
    for path in (
        pimpmyrice.config_paths.CONFIG_FILE,
        pimpmyrice.config_paths.PIMP_CACHE_DIR,
        pimpmyrice.config_paths.PIMP_RUNTIME_DIR,
    ):
        assert path.resolve().is_relative_to(files)


def test_empty_dir_never_follows_links(tmp_path: Path) -> None:
    from tests.conftest import empty_dir

    real = tmp_path / "real"
    real.mkdir()
    (real / "config.yaml").write_text("mine")
    files = tmp_path / "files"
    (files / ".config").mkdir(parents=True)
    (files / ".config" / "pimpmyrice").symlink_to(real)

    empty_dir(files)
    assert not files.exists()
    assert (real / "config.yaml").read_text() == "mine"

    # tests/files itself as a link
    files.symlink_to(real)
    empty_dir(files)
    assert not os.path.lexists(files)
    assert (real / "config.yaml").read_text() == "mine"

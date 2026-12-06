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

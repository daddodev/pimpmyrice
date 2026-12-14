import json
import logging
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import pimpmyrice.config_paths
from pimpmyrice import files
from pimpmyrice.config_paths import HOME_DIR, PIMP_CONFIG_DIR
from tests.helpers import EXAMPLE

LEGACY_CONFIG = Path(__file__).parent / "legacy_0_4_3"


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


@pytest.mark.parametrize(
    ("platform", "config_dir", "os_config_dir", "cache_dir"),
    [
        (
            "win32",
            "pimpmyrice",
            "AppData/Roaming",
            "AppData/Local/pimpmyrice",
        ),
        (
            "darwin",
            "pimpmyrice",
            "Library/Application Support",
            "Library/Caches/pimpmyrice",
        ),
        ("linux", ".config/pimpmyrice", ".config", ".cache/pimpmyrice"),
    ],
)
def test_config_dir_per_os(
    platform: str,
    config_dir: str,
    os_config_dir: str,
    cache_dir: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIMP_TESTING", "1")
    monkeypatch.setattr(sys, "platform", platform)

    paths = runpy.run_path(pimpmyrice.config_paths.__file__)

    # the config where 0.4.3 kept it, the rest where the OS keeps it
    assert paths["PIMP_CONFIG_DIR"] == HOME_DIR / config_dir
    assert paths["OS_CONFIG_DIR"] == HOME_DIR / os_config_dir
    assert paths["PIMP_CACHE_DIR"] == HOME_DIR / cache_dir


@pytest.mark.parametrize(
    ("platform", "variable"), [("win32", "APPDATA"), ("darwin", None)]
)
def test_config_dir_ignores_os_config_dir(
    platform: str,
    variable: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # outside PIMP_TESTING the home comes from Path.home(), here the test home
    monkeypatch.delenv("PIMP_TESTING")
    monkeypatch.setattr(Path, "home", lambda: HOME_DIR)
    if variable:
        monkeypatch.setenv(variable, str(HOME_DIR / "roaming"))
    monkeypatch.setattr(sys, "platform", platform)

    paths = runpy.run_path(pimpmyrice.config_paths.__file__)

    assert paths["PIMP_CONFIG_DIR"] == HOME_DIR / "pimpmyrice"
    assert paths["OLD_CONFIG_DIR"] is None
    if variable:
        assert paths["OS_CONFIG_DIR"] == HOME_DIR / "roaming"


def test_linux_config_dir_follows_xdg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIMP_TESTING")
    monkeypatch.setattr(Path, "home", lambda: HOME_DIR)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(HOME_DIR / "dotfiles"))
    monkeypatch.setattr(sys, "platform", "linux")

    paths = runpy.run_path(pimpmyrice.config_paths.__file__)

    assert paths["PIMP_CONFIG_DIR"] == HOME_DIR / "dotfiles" / "pimpmyrice"
    assert paths["OLD_CONFIG_DIR"] == HOME_DIR / ".config" / "pimpmyrice"


def test_warns_about_the_old_linux_config(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    old = HOME_DIR / "old_xdg" / ".config" / "pimpmyrice"
    new = HOME_DIR / "old_xdg" / "xdg" / "pimpmyrice"
    (old / "themes").mkdir(parents=True, exist_ok=True)
    (old / "config.json").write_text('{"theme": null}')
    monkeypatch.setattr(files, "OLD_CONFIG_DIR", old)
    monkeypatch.setattr(files, "PIMP_CONFIG_DIR", new)

    with caplog.at_level(logging.WARNING):
        files.create_config_dirs()
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 1
    assert str(old) in warnings[0] and str(new) in warnings[0]
    # nothing moved
    assert (old / "config.json").read_text() == '{"theme": null}'
    assert not new.exists()

    # once the new folder exists, the old one is left alone
    caplog.clear()
    new.mkdir(parents=True)
    files.create_config_dirs()
    assert not caplog.records


def test_reads_a_0_4_3_config_in_place() -> None:
    # A fresh test home, so this session's config stays as it is: under
    # PIMP_TESTING the home is ./tests/files of the working directory.
    work = HOME_DIR / "legacy_0_4_3"
    if work.exists():
        shutil.rmtree(work)
    home = work / "tests" / "files"
    config = home / PIMP_CONFIG_DIR.relative_to(HOME_DIR)
    if sys.platform != "linux":
        assert config == home / "pimpmyrice"
    shutil.copytree(LEGACY_CONFIG, config)
    shutil.copy(EXAMPLE, config / "themes" / "old_theme" / "example.jpg")
    # what 0.4.3 left next to the config
    leftovers = {
        "venv/bin/pip": "pip",
        ".tmp/core.pid": "123",
        "pimpmyrice.log": "a log line",
        "remote_repos/list.txt": "https://github.com/pimpmyrice-modules/kitty",
    }
    for name, text in leftovers.items():
        (config / name).parent.mkdir(parents=True, exist_ok=True)
        (config / name).write_text(text)

    env = {**os.environ, "PIMP_TESTING": "1"}
    done = subprocess.run(
        [sys.executable, "-m", "pimpmyrice", "info", "--json"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr

    info = json.loads(done.stdout)
    assert Path(info["config_dir"]) == config.resolve()
    assert (info["theme"], info["mode"], info["themes"]) == ("old_theme", "light", 1)
    assert {c["name"]: c["hex"] for c in info["palette"]}["normal.bg"] == "#daf2f2"
    for name in ("config", "base_style", "themes/old_theme/theme"):
        assert (config / f"{name}.yaml").is_file(), name
        assert (config / f"{name}.json.bak").is_file(), name
        assert not (config / f"{name}.json").exists(), name
    for name, text in leftovers.items():
        assert (config / name).read_text() == text, name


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

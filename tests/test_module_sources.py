import errno
import logging
import os
import shutil
from pathlib import Path
from typing import Any, Iterator

import pytest

from pimpmyrice import module_utils
from pimpmyrice.config_paths import (
    CONFIG_FILE,
    MODULES_DIR,
    PIMP_RUNTIME_DIR,
    REPOS_BASE_ADDR,
)
from pimpmyrice.files import load_yaml
from pimpmyrice.module_utils import GitCloneError, Module
from pimpmyrice.theme import ThemeManager
from tests.helpers import example_theme


def disabled_on_disk() -> list[str]:
    return list(load_yaml(CONFIG_FILE).get("disabled_modules") or [])


class Calls:
    def __init__(self) -> None:
        self.clones: list[tuple[str, list[str]]] = []
        self.inits: list[str] = []
        self.applies: list[list[str]] = []


@pytest.fixture
def tm(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[ThemeManager, Calls]]:
    calls = Calls()

    async def fake_clone(url: str, out_dir: Path) -> str:
        name = module_utils.module_name_from_url(url)
        # what the config file says while the module directory appears
        calls.clones.append((url, disabled_on_disk()))
        (out_dir / name).mkdir()
        (out_dir / name / "module.yaml").write_text(
            "on_events:\n    theme_apply:\n    -   action: shell\n"
            "        command: echo applied\n"
        )
        return name

    async def fake_init(self: Module) -> None:
        calls.inits.append(self.name)

    tm = ThemeManager()

    async def fake_run_modules(
        _: Any, include_modules: list[str] | None = None, **__: Any
    ) -> dict[str, Any]:
        calls.applies.append(include_modules or [])
        return {}

    monkeypatch.setattr(module_utils, "clone_from_git", fake_clone)
    monkeypatch.setattr(Module, "execute_init", fake_init)
    monkeypatch.setattr(tm.mm, "run_modules", fake_run_modules)
    tm.themes["any"] = example_theme("any")
    tm.config.theme = "any"

    before = set(os.listdir(MODULES_DIR))
    yield tm, calls

    for name in set(os.listdir(MODULES_DIR)) - before:
        if name in tm.mm.modules:
            tm.config_file.set_disabled(name, False)
        shutil.rmtree(MODULES_DIR / name)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("official_short", "official_short"),
        ("https://GitHub.com/PimpMyRice-Modules/official_https.git", "official_https"),
        ("git@github.com:pimpmyrice-modules/official_ssh", "official_ssh"),
    ],
)
async def test_official_install_unchanged(
    tm: tuple[ThemeManager, Calls], source: str, name: str
) -> None:
    manager, calls = tm

    await manager.install_module(source)

    url = source if "/" in source else f"{REPOS_BASE_ADDR}/{source}"
    assert calls.clones[0][0] == url
    assert name not in disabled_on_disk()
    assert manager.mm.modules[name].enabled
    assert calls.inits == [name]
    assert calls.applies == [[name]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("https://github.com/someone/outside_https", "outside_https"),
        ("git@gitlab.com:someone/outside_ssh.git", "outside_ssh"),
        ("https://evil.example/pimpmyrice-modules/outside_host", "outside_host"),
        ("https://github.com/pimpmyrice-modules/x/outside_deep", "outside_deep"),
    ],
)
async def test_outside_install_is_disabled(
    tm: tuple[ThemeManager, Calls],
    source: str,
    name: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager, calls = tm

    await manager.install_module(source)

    # disabled on disk before the clone created the module directory
    assert name in calls.clones[0][1]
    assert name in disabled_on_disk()
    assert not manager.mm.modules[name].enabled
    assert calls.inits == []
    assert calls.applies == []
    assert f'module "{name}" comes from {source}' in caplog.text
    assert f"pimp module init {name}" in caplog.text

    # init works on the disabled module
    await manager.mm.init_module(name)
    assert calls.inits == [name]


@pytest.mark.asyncio
async def test_outside_clone_is_disabled(tm: tuple[ThemeManager, Calls]) -> None:
    manager, calls = tm

    await manager.mm.clone_module("https://github.com/someone/outside_clone")

    assert "outside_clone" in calls.clones[0][1]
    assert not manager.mm.modules["outside_clone"].enabled
    assert calls.inits == []


@pytest.mark.asyncio
async def test_failed_outside_clone_keeps_config(
    tm: tuple[ThemeManager, Calls], monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, _ = tm

    async def failing_clone(*_: Any) -> str:
        raise GitCloneError("repository not found")

    monkeypatch.setattr(module_utils, "clone_from_git", failing_clone)
    before = disabled_on_disk()

    with pytest.raises(GitCloneError):
        await manager.install_module("https://github.com/someone/outside_failed")

    assert disabled_on_disk() == before
    assert manager.config_file.config.disabled_modules == before
    assert not (MODULES_DIR / "outside_failed").exists()


@pytest.fixture
def fake_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git that clones a module and creates FAKE_GIT_DEST meanwhile."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    # called as: git clone -- URL CHECKOUT
    git.write_text(
        "#!/bin/sh\n"
        'mkdir -p "$4" && echo "{}" > "$4/module.yaml"\n'
        'if [ -n "$FAKE_GIT_DEST" ]; then\n'
        '    mkdir -p "$FAKE_GIT_DEST" && echo mine > "$FAKE_GIT_DEST/user_file"\n'
        "fi\n"
    )
    git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return bin_dir


@pytest.mark.skipif(os.name == "nt", reason="shell script git")
@pytest.mark.usefixtures("fake_git")
@pytest.mark.asyncio
async def test_clone_never_nests_into_a_new_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "modules"
    out_dir.mkdir()
    monkeypatch.setenv("FAKE_GIT_DEST", str(out_dir / "raced"))
    runtime_before = set(os.listdir(PIMP_RUNTIME_DIR))

    with pytest.raises(Exception, match='"raced" already present'):
        await module_utils.clone_from_git("https://example.invalid/x/raced", out_dir)

    assert os.listdir(out_dir / "raced") == ["user_file"]
    assert set(os.listdir(PIMP_RUNTIME_DIR)) == runtime_before


@pytest.mark.skipif(os.name == "nt", reason="shell script git")
@pytest.mark.usefixtures("fake_git")
@pytest.mark.asyncio
async def test_clone_copies_across_devices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cross_device(*_: Any) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(os, "rename", cross_device)
    runtime_before = set(os.listdir(PIMP_RUNTIME_DIR))

    await module_utils.clone_from_git("https://example.invalid/x/copied", tmp_path)

    assert (tmp_path / "copied" / "module.yaml").read_text() == "{}\n"
    # the checkout in the runtime dir is gone after the copy
    assert set(os.listdir(PIMP_RUNTIME_DIR)) == runtime_before


@pytest.mark.skipif(os.name == "nt", reason="shell script git")
@pytest.mark.usefixtures("fake_git")
@pytest.mark.asyncio
async def test_raced_outside_clone_rolls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = ThemeManager()
    monkeypatch.setenv("FAKE_GIT_DEST", str(MODULES_DIR / "raced_outside"))
    before = disabled_on_disk()

    try:
        with pytest.raises(Exception, match="already present"):
            await manager.mm.clone_module("https://example.invalid/x/raced_outside")
        assert disabled_on_disk() == before
        assert os.listdir(MODULES_DIR / "raced_outside") == ["user_file"]
    finally:
        shutil.rmtree(MODULES_DIR / "raced_outside", ignore_errors=True)


@pytest.mark.skipif(os.name == "nt", reason="shell script git")
@pytest.mark.asyncio
async def test_credentials_never_shown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").write_text(
        '#!/bin/sh\necho "fatal: cannot read $3" >&2\necho "from $3"\nexit 128\n'
    )
    (bin_dir / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    manager = ThemeManager()

    with caplog.at_level(logging.DEBUG), pytest.raises(Exception) as failed:
        await manager.mm.clone_module("https://me:hunter2@example.invalid/x/creds")
    assert "hunter2" not in str(failed.value)
    assert "***@example.invalid" in str(failed.value)

    with pytest.raises(Exception) as no_path:
        await manager.mm.clone_module("https://me:hunter2@example.invalid")
    assert "hunter2" not in str(no_path.value)

    # a successful outside clone names its source in the warning
    (bin_dir / "git").write_text(
        '#!/bin/sh\nmkdir -p "$4" && echo "{}" > "$4/module.yaml"\n'
    )
    try:
        with caplog.at_level(logging.DEBUG):
            await manager.mm.clone_module("https://me:hunter2@example.invalid/x/creds")
        assert "https://***@example.invalid/x/creds" in caplog.text
    finally:
        if "creds" in manager.mm.modules:
            await manager.mm.delete_module("creds")
    assert "hunter2" not in caplog.text


@pytest.mark.skipif(os.name == "nt", reason="shell script git")
@pytest.mark.usefixtures("fake_git")
@pytest.mark.asyncio
async def test_cross_device_publish_reserves_the_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cross_device_while_another_writer_creates(_: Any, target: Any) -> None:
        os.mkdir(target)
        (Path(target) / "user_file").write_text("mine")
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(os, "rename", cross_device_while_another_writer_creates)
    with pytest.raises(Exception, match="already present"):
        await module_utils.clone_from_git("https://example.invalid/x/other", tmp_path)
    assert os.listdir(tmp_path / "other") == ["user_file"]

    # a failed copy removes only the directory pimp reserved
    def cross_device(*_: Any) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    def failing_copy(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "rename", cross_device)
    monkeypatch.setattr(shutil, "copytree", failing_copy)
    with pytest.raises(OSError, match="disk full"):
        await module_utils.clone_from_git("https://example.invalid/x/mine", tmp_path)
    assert not (tmp_path / "mine").exists()
    assert os.listdir(tmp_path / "other") == ["user_file"]

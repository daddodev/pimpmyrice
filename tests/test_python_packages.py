import importlib.metadata
import os
import platform
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pimpmyrice import python_packages
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import PYTHON_PACKAGES_DIR
from pimpmyrice.files import create_config_dirs
from pimpmyrice.module import ModuleManager
from pimpmyrice.module_utils import Module, ModuleState
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.python_packages import install_packages, packages_dir
from pimpmyrice.utils import AttrDict


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Real uv, offline, with its own cache; sys.path restored afterwards."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("UV_NO_CONFIG", "1")
    python_packages.pimp_constraints.cache_clear()
    yield
    python_packages.pimp_constraints.cache_clear()
    shutil.rmtree(PYTHON_PACKAGES_DIR, ignore_errors=True)


def wheel(directory: Path, body: str = "VALUE = 1\n") -> tuple[str, str]:
    """
    Build a pure-Python wheel by hand, so uv installs it without network.

    Returns:
        tuple[str, str]: The package name and a requirement for the wheel.
    """
    name = f"pimp_demo_{uuid4().hex[:8]}"
    path = directory / f"{name}-1.0-py3-none-any.whl"
    dist_info = f"{name}-1.0.dist-info"
    files = {
        f"{name}/__init__.py": body,
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n"
        ),
    }
    with zipfile.ZipFile(path, "w") as z:
        for file, text in files.items():
            z.writestr(file, text)
        record = "".join(f"{file},,\n" for file in [*files, f"{dist_info}/RECORD"])
        z.writestr(f"{dist_info}/RECORD", record)
    return name, f"{name} @ {path.as_uri()}"


def ours() -> list[str]:
    return [p for p in sys.path if Path(p).parent == PYTHON_PACKAGES_DIR]


@pytest.mark.asyncio
async def test_installed_packages_import_after_pimp_s_own(tmp_path: Path) -> None:
    name, requirement = wheel(tmp_path)

    await install_packages([requirement])

    target = packages_dir([requirement])
    module = __import__(name)
    assert module.__file__ and Path(module.__file__).is_relative_to(target)
    assert sys.path[-1] == str(target)
    assert (target / "requirements.txt").read_text() == f"{requirement}\n"
    assert not [p for p in PYTHON_PACKAGES_DIR.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.asyncio
async def test_an_installed_set_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, requirement = wheel(tmp_path)
    await install_packages([requirement])
    sys.path.remove(str(packages_dir([requirement])))

    def no_uv() -> str:
        raise AssertionError("uv ran again")

    monkeypatch.setattr(python_packages, "_uv", no_uv)
    await install_packages([requirement])

    assert ours() == [str(packages_dir([requirement]))]


@pytest.mark.asyncio
async def test_a_new_set_goes_ahead_of_the_old_one(tmp_path: Path) -> None:
    _, first = wheel(tmp_path)
    _, second = wheel(tmp_path)
    await install_packages([first])

    await install_packages(sorted([first, second]))

    assert ours() == [
        str(packages_dir(sorted([first, second]))),
        str(packages_dir([first])),
    ]


@pytest.mark.asyncio
async def test_a_running_script_keeps_the_packages_of_its_set(
    tmp_path: Path,
) -> None:
    # In the daemon, a disabled module's script runs with a set that
    # includes it while an apply activates the set without it.
    script_package, script_requirement = wheel(tmp_path)
    _, other = wheel(tmp_path)
    await install_packages([script_requirement])

    await install_packages([other])

    assert __import__(script_package).VALUE == 1


def test_another_python_version_gets_its_own_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, requirement = wheel(tmp_path)
    before = packages_dir([requirement])

    monkeypatch.setattr(platform, "python_version", lambda: "3.99.1")

    assert packages_dir([requirement]) != before


@pytest.mark.asyncio
async def test_a_failed_install_keeps_the_packages_in_use(tmp_path: Path) -> None:
    _, requirement = wheel(tmp_path)
    await install_packages([requirement])
    before = sorted(PYTHON_PACKAGES_DIR.iterdir())

    with pytest.raises(Exception, match="uv could not install"):
        await install_packages(sorted([requirement, "pimp-no-such-package"]))

    assert ours() == [str(packages_dir([requirement]))]
    assert sorted(PYTHON_PACKAGES_DIR.iterdir()) == before


@pytest.mark.asyncio
async def test_unused_directories_go_after_a_month(tmp_path: Path) -> None:
    PYTHON_PACKAGES_DIR.mkdir(parents=True, exist_ok=True)
    old = PYTHON_PACKAGES_DIR / "cpython-312-0000"
    recent = PYTHON_PACKAGES_DIR / "cpython-312-1111"
    old.mkdir()
    recent.mkdir()
    month_ago = time.time() - 31 * 24 * 3600
    os.utime(old, (month_ago, month_ago))

    _, requirement = wheel(tmp_path)
    await install_packages([requirement])

    assert not old.exists()
    assert recent.exists()


@pytest.mark.asyncio
async def test_cleanup_keeps_what_this_process_can_import(tmp_path: Path) -> None:
    # a daemon script can still import from a set it activated long ago
    PYTHON_PACKAGES_DIR.mkdir(parents=True, exist_ok=True)
    in_use = PYTHON_PACKAGES_DIR / "cpython-312-0000"
    in_use.mkdir()
    month_ago = time.time() - 31 * 24 * 3600
    os.utime(in_use, (month_ago, month_ago))
    sys.path.append(str(in_use))

    _, requirement = wheel(tmp_path)
    await install_packages([requirement])

    assert in_use.exists()


@pytest.mark.asyncio
async def test_credentials_in_a_requirement_stay_out_of_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    requirement = (
        "pimp-demo @ https://user:hunter2@127.0.0.1:9/pimp_demo-1.0-py3-none-any.whl"
    )

    with pytest.raises(Exception) as failure:
        await install_packages([requirement])

    assert "hunter2" not in str(failure.value)
    assert "hunter2" not in caplog.text
    assert "***@127.0.0.1" in str(failure.value)


def test_constraints_pin_the_packages_pimp_runs_with() -> None:
    pydantic = importlib.metadata.version("pydantic")

    assert f"pydantic=={pydantic}\n" in python_packages.pimp_constraints()


def test_a_frozen_build_says_it_cannot_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    with pytest.raises(Exception, match="install pimpmyrice from PyPI"):
        python_packages._uv()


@pytest.mark.parametrize(
    "requirement", ["-r other.txt", "--index-url=https://x", "# a", "a\nb", ""]
)
def test_requirements_that_are_not_one_package_fail_to_load(
    requirement: str,
) -> None:
    with pytest.raises(ValidationError, match="is not a requirement"):
        Module.model_validate({"name": "m", "python_dependencies": [requirement]})


IMPORTER = """
def main(*args, **kwargs):
    import {name}
    with open({out!r}, "w") as f:
        f.write(str({name}.VALUE))
"""


def module(
    tmp_path: Path, name: str, requirements: list[str], package: str | None = None
) -> Module:
    """A module whose apply and `go` script import `package`, when given."""
    out = tmp_path / f"{name}.out"
    script = tmp_path / f"{name}.py"
    script.write_text(
        IMPORTER.format(name=package, out=str(out)) if package else "def main(d): ..."
    )
    action = {"action": "python", "py_file_path": str(script), "function_name": "main"}
    return Module.model_validate(
        {
            "name": name,
            "python_dependencies": requirements,
            "on_events": {"theme_apply": [action]},
            "scripts": {"go": [action]},
        }
    )


@pytest.fixture
def mm() -> ModuleManager:
    create_config_dirs()
    manager = ModuleManager(ConfigFile())
    manager.modules = {}
    return manager


@pytest.mark.asyncio
async def test_an_apply_installs_what_its_modules_import(
    tmp_path: Path, mm: ModuleManager
) -> None:
    package, requirement = wheel(tmp_path, "VALUE = 42\n")
    mm.modules["needs"] = module(tmp_path, "needs", [requirement], package)

    states = await mm.run_modules(AttrDict())

    assert states == {"needs": ModuleState.COMPLETED}
    assert (tmp_path / "needs.out").read_text() == "42"


@pytest.mark.asyncio
async def test_a_failed_install_fails_only_the_modules_that_need_it(
    tmp_path: Path, mm: ModuleManager
) -> None:
    mm.modules["needs"] = module(tmp_path, "needs", ["pimp-no-such-package"])
    mm.modules["plain"] = module(tmp_path, "plain", [])
    events: list[ModuleProgress] = []

    states = await mm.run_modules(AttrDict(), progress=events.append)

    assert states == {"needs": ModuleState.FAILED, "plain": ModuleState.COMPLETED}
    failed = [e for e in events if e.module == "needs"]
    assert [e.status for e in failed] == ["started", "failed"]
    assert failed[1].error and "pimp-no-such-package" in failed[1].error


@pytest.mark.asyncio
async def test_an_export_installs_nothing(tmp_path: Path, mm: ModuleManager) -> None:
    mm.modules["needs"] = module(tmp_path, "needs", ["pimp-no-such-package"])

    states = await mm.run_modules(AttrDict(), out_dir=tmp_path / "export")

    assert states == {"needs": ModuleState.COMPLETED}
    assert not PYTHON_PACKAGES_DIR.exists()


@pytest.mark.asyncio
async def test_a_disabled_module_s_script_gets_its_packages(
    tmp_path: Path, mm: ModuleManager
) -> None:
    package, requirement = wheel(tmp_path, "VALUE = 7\n")
    disabled = module(tmp_path, "needs", [requirement], package)
    disabled.enabled = False
    mm.modules["needs"] = disabled
    tm: Any = None

    await mm.run_module_script(tm, "needs", "go")

    assert (tmp_path / "needs.out").read_text() == "7"
    # later sets keep it, so an apply never drops a running script's packages
    assert mm.python_requirements() == [requirement]

    disabled.python_dependencies = ["pimp-other"]
    assert mm.python_requirements() == []


@pytest.mark.asyncio
async def test_a_cycle_fails_even_when_a_module_in_it_fails_to_install(
    tmp_path: Path, mm: ModuleManager
) -> None:
    a = module(tmp_path, "a", ["pimp-no-such-package"])
    a.after = ["b"]
    b = module(tmp_path, "b", [], "os")
    b.after = ["a"]
    mm.modules = {"a": a, "b": b}

    with pytest.raises(Exception, match="cycle"):
        await mm.run_modules(AttrDict())

    assert not (tmp_path / "b.out").exists()
    assert not PYTHON_PACKAGES_DIR.exists()

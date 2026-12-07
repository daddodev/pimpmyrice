import logging
import shutil
from pathlib import Path
from typing import Any, Iterator

import pytest

from pimpmyrice.config_paths import HOME_DIR, MODULES_DIR
from pimpmyrice.files import create_config_dirs, save_yaml
from pimpmyrice.module import ModuleManager
from pimpmyrice.module_utils import Module, ModuleState
from pimpmyrice.theme_utils import ThemeConfig
from pimpmyrice.utils import AttrDict

PATH_KEYS = (
    "home_dir",
    "config_dir",
    "pimp_config_dir",
    "module_dir",
    "templates_dir",
    "files_dir",
)

RECORDER = f"""
from pathlib import Path

from pimpmyrice.logger import current_module


def record(theme_dict):
    keys = [k for k in {PATH_KEYS!r} if k in theme_dict]
    out = Path(theme_dict["out"]) / f"{{current_module.get()}}.keys"
    out.write_text(",".join(keys))


def script(*args, **kwargs):
    Path(kwargs.pop("out"), "script").write_text(repr((args, kwargs)))
"""


@pytest.fixture
def mm() -> Iterator[ModuleManager]:
    create_config_dirs()
    manager = ModuleManager(ThemeConfig())
    manager.modules = {}
    yield manager
    for name in manager.modules:
        shutil.rmtree(MODULES_DIR / name, ignore_errors=True)


def add(mm: ModuleManager, name: str, data: dict[str, Any]) -> Module:
    """Write a module and load it."""
    module_dir = MODULES_DIR / name
    (module_dir / "templates").mkdir(parents=True)
    (module_dir / "templates" / "out.txt.j2").write_text("{{ module_dir }}")
    (module_dir / "recorder.py").write_text(RECORDER)
    save_yaml(module_dir / "module.yaml", data)
    mm.load_module(module_dir)
    return mm.modules[name]


FILE = {"action": "file", "target": "{{ out }}/{{ module_dir.name }}/out.txt"}
RECORD = {"action": "python", "py_file_path": "recorder.py", "function_name": "record"}


@pytest.mark.asyncio
async def test_path_variables_stay_out_of_the_theme_dict(
    mm: ModuleManager, tmp_path: Path
) -> None:
    add(mm, "act_first", {"on_events": {"before_theme_apply": [FILE]}})
    add(mm, "act_second", {"on_events": {"theme_apply": [RECORD]}})
    add(mm, "act_third", {"on_events": {"theme_apply": [FILE, RECORD]}})

    states = await mm.run_modules(AttrDict(out=str(tmp_path)))

    assert set(states.values()) == {ModuleState.COMPLETED}
    # templates render with their own module's path variables
    for name in ("act_first", "act_third"):
        assert (tmp_path / name / "out.txt").read_text() == str(MODULES_DIR / name)
    # a python action gets the theme_dict alone, whatever ran before it
    assert (tmp_path / "act_second.keys").read_text() == ""
    assert (tmp_path / "act_third.keys").read_text() == ""


@pytest.mark.asyncio
async def test_template_name_renders_inside_templates(
    mm: ModuleManager, tmp_path: Path
) -> None:
    file = {**FILE, "template": "{{ variant | default('') }}/out.txt.j2"}
    add(mm, "act_template", {"on_events": {"theme_apply": [file]}})

    states = await mm.run_modules(AttrDict(out=str(tmp_path)))

    assert states["act_template"] == ModuleState.COMPLETED
    out = tmp_path / "act_template" / "out.txt"
    assert out.read_text() == str(MODULES_DIR / "act_template")


@pytest.mark.asyncio
async def test_export_runs_only_file_actions(
    mm: ModuleManager, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    out = HOME_DIR / "act_export"
    add(mm, "act_export", {"on_events": {"theme_apply": [FILE, RECORD]}})

    with caplog.at_level(logging.WARNING):
        states = await mm.run_modules(AttrDict(out=str(out)), out_dir=tmp_path)

    assert states["act_export"] == ModuleState.COMPLETED
    exported = tmp_path / "act_export" / "act_export" / "out.txt"
    assert exported.read_text() == str(MODULES_DIR / "act_export")
    assert not out.exists()
    assert 'export: skipping "python" action' in caplog.text


@pytest.mark.asyncio
async def test_script_gets_the_theme_manager_and_its_arguments(
    mm: ModuleManager, tmp_path: Path
) -> None:
    script = {
        "action": "python",
        "py_file_path": "recorder.py",
        "function_name": "script",
    }
    module = add(mm, "act_script", {"scripts": {"go": [script]}})

    await module.execute_script("go", "tm", 1, out=str(tmp_path), x=2)  # type: ignore[arg-type]

    assert (tmp_path / "script").read_text() == repr((("tm", 1), {"x": 2}))

import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterator

import pytest

from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import HOME_DIR, MODULES_DIR, OS_CONFIG_DIR
from pimpmyrice.files import create_config_dirs, load_yaml, save_yaml
from pimpmyrice.migrations.module_migrations import migrate_module_dict
from pimpmyrice.module import ModuleManager
from pimpmyrice.module_utils import (
    ActionContext,
    Module,
    ModuleState,
    run_shell_command_detached,
)
from pimpmyrice.utils import AttrDict

PATH_VARIABLES = (
    "HOME_DIR",
    "CONFIG_DIR",
    "PIMP_CONFIG_DIR",
    "MODULE_DIR",
    "TEMPLATES_DIR",
    "FILES_DIR",
)

RECORDER = f"""
from pathlib import Path

from pimpmyrice.logger import current_module
from pimpmyrice.utils import AttrDict


def record(theme_dict):
    keys = [k for k in {PATH_VARIABLES!r} if k in theme_dict]
    seen = f"{{','.join(keys)}} {{theme_dict.get('MODULE_DIR')}}"
    Path(theme_dict["out"], f"{{current_module.get()}}.seen").write_text(seen)


def record_and_copy(theme_dict):
    record(theme_dict)
    return AttrDict(theme_dict)


def script(*args, **kwargs):
    Path(kwargs.pop("out"), "script").write_text(repr((args, kwargs)))
"""


@pytest.fixture
def mm() -> Iterator[ModuleManager]:
    create_config_dirs()
    manager = ModuleManager(ConfigFile())
    manager.modules = {}
    yield manager
    for name in manager.modules:
        shutil.rmtree(MODULES_DIR / name, ignore_errors=True)


def add(mm: ModuleManager, name: str, data: dict[str, Any]) -> Module:
    """Write a module and load it."""
    module_dir = MODULES_DIR / name
    (module_dir / "templates").mkdir(parents=True)
    (module_dir / "templates" / "out.txt.j2").write_text("{{ MODULE_DIR }}")
    (module_dir / "recorder.py").write_text(RECORDER)
    save_yaml(module_dir / "module.yaml", data)
    mm.load_module(module_dir)
    return mm.modules[name]


def python(function_name: str) -> dict[str, str]:
    return {
        "action": "python",
        "py_file_path": "recorder.py",
        "function_name": function_name,
    }


FILE = {"action": "file", "target": "{{ out }}/{{ MODULE_DIR.name }}/out.txt"}


def seen(tmp_path: Path, name: str) -> str:
    return (tmp_path / f"{name}.seen").read_text()


@pytest.mark.asyncio
async def test_actions_see_their_own_module_paths(
    mm: ModuleManager, tmp_path: Path
) -> None:
    stage_1 = [FILE, python("record_and_copy")]
    add(mm, "act_first", {"on_events": {"before_theme_apply": stage_1}})
    add(mm, "act_second", {"on_events": {"theme_apply": [python("record")]}})
    add(mm, "act_third", {"on_events": {"after_theme_apply": [python("record")]}})

    states = await mm.run_modules(AttrDict(out=str(tmp_path)))

    assert set(states.values()) == {ModuleState.COMPLETED}
    assert (tmp_path / "act_first" / "out.txt").read_text() == str(
        MODULES_DIR / "act_first"
    )
    for name in ("act_first", "act_second", "act_third"):
        assert (
            seen(tmp_path, name) == f"{','.join(PATH_VARIABLES)} {MODULES_DIR / name}"
        )


@pytest.mark.asyncio
async def test_path_variables_leave_the_theme_dict_after_a_python_action() -> None:
    theme_dict = AttrDict(HOME_DIR="from the theme")
    seen: dict[str, Any] = {}

    def fn(arg: AttrDict) -> AttrDict:
        seen.update(arg)
        arg["added"] = 1
        return AttrDict(arg)

    res = await ActionContext.apply("act_unit", theme_dict).call(fn)

    assert seen["HOME_DIR"] == HOME_DIR
    assert seen["CONFIG_DIR"] == OS_CONFIG_DIR
    assert seen["MODULE_DIR"] == MODULES_DIR / "act_unit"
    # the theme's own HOME_DIR comes back, in place and in the returned copy
    assert theme_dict == {"HOME_DIR": "from the theme", "added": 1}
    assert res == theme_dict


@pytest.mark.asyncio
async def test_path_variables_leave_the_theme_dict_when_a_python_action_fails() -> None:
    theme_dict = AttrDict(out="x")

    def fn(_arg: AttrDict) -> None:
        raise Exception("boom")

    with pytest.raises(Exception, match="boom"):
        await ActionContext.apply("act_unit", theme_dict).call(fn)
    assert theme_dict == {"out": "x"}


@pytest.mark.asyncio
async def test_a_theme_key_comes_back_when_a_python_action_deletes_it() -> None:
    theme_dict = AttrDict(HOME_DIR="from the theme")

    def fn(arg: AttrDict) -> AttrDict:
        del arg["HOME_DIR"]
        return AttrDict(out="replacement")

    res = await ActionContext.apply("act_unit", theme_dict).call(fn)

    assert theme_dict == {"HOME_DIR": "from the theme"}
    # a dict the function built keeps only the keys it holds
    assert res == {"out": "replacement"}


@pytest.mark.asyncio
async def test_an_empty_python_action_result_stays_empty() -> None:
    theme_dict = AttrDict(HOME_DIR="from the theme")

    res = await ActionContext.apply("act_unit", theme_dict).call(lambda _: AttrDict())

    # stage 1 ignores an empty result; a restored HOME_DIR would replace the theme
    assert res == {}
    assert theme_dict == {"HOME_DIR": "from the theme"}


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
    add(mm, "act_export", {"on_events": {"theme_apply": [FILE, python("record")]}})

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
    module = add(mm, "act_script", {"scripts": {"go": [python("script")]}})

    await module.execute_script("go", "tm", 1, out=str(tmp_path), fn=2)  # type: ignore[arg-type]

    assert (tmp_path / "script").read_text() == repr((("tm", 1), {"fn": 2}))


def no_symlink(*_args: Any, **_kwargs: Any) -> None:
    """os.symlink as an unprivileged Windows account sees it."""
    raise OSError(1314, "A required privilege is not held by the client")


DEVELOPER_MODE = "symlinks on Windows need Developer Mode or administrator rights"


@pytest.mark.asyncio
async def test_init_goes_on_when_the_template_link_fails(
    mm: ModuleManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = tmp_path / "out.txt"
    target.write_text("before")
    file = {"action": "file", "target": target.as_posix()}
    module = add(mm, "act_init", {"on_events": {"theme_apply": [file]}})
    monkeypatch.setattr(os, "symlink", no_symlink)

    with caplog.at_level(logging.WARNING):
        await module.execute_init()

    assert f'cannot link "{tmp_path / "out.txt.j2"}"' in caplog.text
    assert (DEVELOPER_MODE in caplog.text) == (sys.platform == "win32")
    assert not (tmp_path / "out.txt.j2").exists()
    assert (tmp_path / "out.txt.bkp").read_text() == "before"


@pytest.mark.asyncio
async def test_a_failed_link_action_fails_init(
    mm: ModuleManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = {
        "action": "link",
        "origin": "recorder.py",
        "destination": (tmp_path / "linked.py").as_posix(),
    }
    module = add(mm, "act_link", {"on_events": {"module_install": [link]}})
    monkeypatch.setattr(os, "symlink", no_symlink)

    with pytest.raises(Exception, match="cannot link") as error:
        await module.execute_init()

    assert (DEVELOPER_MODE in str(error.value)) == (sys.platform == "win32")


def test_detached_command_keeps_backslashes_in_paths(tmp_path: Path) -> None:
    if " " in sys.executable:
        pytest.skip("the command names the interpreter unquoted")
    out = tmp_path / "with space" / "out.txt"
    out.parent.mkdir()
    write = "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('ran')"
    # On Windows the interpreter's path holds backslashes, unquoted as a
    # module author would write it, and POSIX splitting would drop them.
    run_shell_command_detached(f'{sys.executable} -c "{write}" "{out}"')

    deadline = time.monotonic() + 30
    while not out.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert out.read_text() == "ran"


CONSOLE_PROBE = """
import asyncio, subprocess, sys, time
from pathlib import Path

if sys.argv[2] == "without_flag":
    subprocess.CREATE_NO_WINDOW = 0

from pimpmyrice.module_utils import run_shell_command, run_shell_command_detached

out = Path(sys.argv[1])
write = (
    "import ctypes, sys; "
    "open(sys.argv[1], 'w').write(str(ctypes.windll.kernel32.GetConsoleWindow()))"
)
command = f'"{sys.executable}" -c "{write}"'
asyncio.run(run_shell_command(f'{command} "{out / "shell"}"'))
run_shell_command_detached(f'{command} "{out / "detached"}"')
detached = out / "detached"
deadline = time.monotonic() + 30
while not (detached.exists() and detached.read_text()):
    if time.monotonic() > deadline:
        sys.exit("the detached command wrote nothing")
    time.sleep(0.1)
"""


@pytest.mark.parametrize("flag", ["with_flag", "without_flag"])
def test_module_commands_open_no_console_window(tmp_path: Path, flag: str) -> None:
    if sys.platform != "win32":
        pytest.skip("console windows exist only on Windows")
    # The daemon runs without a console, as start_detached starts it. A
    # command it starts gets a console of its own, and only CREATE_NO_WINDOW
    # keeps that console's window away. "without_flag" checks that the
    # runner can see the window at all.
    probe = subprocess.run(
        [sys.executable, "-c", CONSOLE_PROBE, str(tmp_path), flag],
        creationflags=subprocess.DETACHED_PROCESS,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.returncode == 0, probe.stderr

    windows = {
        name: int((tmp_path / name).read_text()) for name in ("shell", "detached")
    }
    if flag == "with_flag":
        assert windows == {"shell": 0, "detached": 0}
    else:
        assert 0 not in windows.values()


def test_lowercase_path_variables_migrate_to_uppercase(mm: ModuleManager) -> None:
    shell = {
        "action": "shell",
        "command": "{{ files_dir }}/run {% if module_dir %}{{ theme.config_dir }}{% endif %}",
    }
    file = {"action": "file", "target": "{{config_dir}}/app/out.txt"}
    add(mm, "act_migrate", {"on_events": {"theme_apply": [file, shell]}})

    assert load_yaml(MODULES_DIR / "act_migrate" / "module.yaml") == {
        "on_events": {
            "theme_apply": [
                {"action": "file", "target": "{{CONFIG_DIR}}/app/out.txt"},
                {
                    "action": "shell",
                    "command": "{{ FILES_DIR }}/run "
                    "{% if MODULE_DIR %}{{ theme.config_dir }}{% endif %}",
                },
            ]
        }
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "{{ module_dir }}/{{pimp_config_dir}}",
            "{{ MODULE_DIR }}/{{PIMP_CONFIG_DIR}}",
        ),
        ("{{ x | default(home_dir) }}", "{{ x | default(HOME_DIR) }}"),
        ("{{ config_dir.name }}", "{{ CONFIG_DIR.name }}"),
        ("{{ '}}' ~ config_dir }}", "{{ '}}' ~ CONFIG_DIR }}"),
        (
            "{%- if files_dir -%}\n  x {%+ endif %}",
            "{%- if FILES_DIR -%}\n  x {%+ endif %}",
        ),
        (
            "a\r\n{{ files_dir }}\r{{ home_dir }}",
            "a\r\n{{ FILES_DIR }}\r{{ HOME_DIR }}",
        ),
        ("{{ f(config_dir=config_dir) }}", "{{ f(config_dir=CONFIG_DIR) }}"),
        ("{% set y = config_dir %}{{ y }}", "{% set y = CONFIG_DIR %}{{ y }}"),
        (
            "{% for x in [config_dir] %}{{ x }}{% endfor %}",
            "{% for x in [CONFIG_DIR] %}{{ x }}{% endfor %}",
        ),
        (
            "{% with y = config_dir %}{% endwith %}",
            "{% with y = CONFIG_DIR %}{% endwith %}",
        ),
        # attributes, longer names, strings, comments, raw blocks and plain text
        ("{{ theme . config_dir }}", None),
        ("{{ my_config_dir }}", None),
        ("{{ '/tmp/config_dir/x' }}", None),
        ("{# {{ config_dir }} #}{% raw %}{{ config_dir }}{% endraw %}", None),
        ("config_dir", None),
        ("scripts/{{ config_dir", None),
        (
            "{%- macro m() %}/r{% endmacro %}{{ config_dir }}{{ m() }}",
            "{%- macro m() %}/r{% endmacro %}{{ CONFIG_DIR }}{{ m() }}",
        ),
        (
            "{% call emit(config_dir) %}{{ home_dir }}{% endcall %}",
            "{% call emit(CONFIG_DIR) %}{{ HOME_DIR }}{% endcall %}",
        ),
        (
            "{% macro m(a, b=config_dir) %}{{ b }}{% endmacro %}",
            "{% macro m(a, b=CONFIG_DIR) %}{{ b }}{% endmacro %}",
        ),
        (
            "{% macro m(p=['a', config_dir]) %}{{ p|join }}{% endmacro %}",
            "{% macro m(p=['a', CONFIG_DIR]) %}{{ p|join }}{% endmacro %}",
        ),
        # names the text binds itself
        ("{% set config_dir = 1 %}{{ config_dir }}", None),
        ("{% set a, config_dir = 1, 2 %}", None),
        ("{% for k, config_dir in d %}{% endfor %}", None),
        ("{% with config_dir = 1 %}{{ config_dir }}{% endwith %}", None),
        (
            "{% macro config_dir() %}/l{% endmacro %}{{ CONFIG_DIR }}{{ config_dir() }}",
            None,
        ),
        ("{% import 'x' as config_dir %}", None),
        ("{% from 'x' import config_dir %}", None),
        (
            "{% macro m(config_dir='x') %}{{ config_dir }}{% endmacro %}{{ m() }}",
            None,
        ),
        ("{% macro m(a, config_dir) %}{% endmacro %}{{ config_dir }}", None),
        ("{% call(files_dir) emit() %}{{ files_dir }}{% endcall %}", None),
        ("{{ CONFIG_DIR }}", None),
    ],
)
def test_path_variable_migration(text: str, expected: str | None) -> None:
    data = {"on_events": {"theme_apply": [{"action": "shell", "command": text}]}}

    migrated = migrate_module_dict(data)

    if expected is None:
        assert migrated is None
    else:
        assert migrated == {
            "on_events": {"theme_apply": [{"action": "shell", "command": expected}]}
        }

import json
import os
import shlex
import subprocess
import sys

import pytest

from pimpmyrice.module_utils import command_env, run_shell_command

PYTHON_DIR = os.path.dirname(sys.executable)
# what the PyApp executable puts first on PATH
PYAPP_PATH = [PYTHON_DIR, os.path.join(PYTHON_DIR, "Scripts")]
USER_PATH = [os.path.abspath("user-bin"), PYTHON_DIR]


@pytest.fixture
def pyapp(monkeypatch: pytest.MonkeyPatch) -> None:
    # the executable's path, from PYAPP_PASS_LOCATION
    monkeypatch.setenv("PYAPP", os.path.abspath("pimp"))
    monkeypatch.setenv("PYAPP_COMMAND_NAME", "self")
    # twice, as when a module command starts the executable again
    path = [*PYAPP_PATH, *PYAPP_PATH, *USER_PATH]
    monkeypatch.setenv("PATH", os.pathsep.join(path))


def test_commands_inherit_the_environment_outside_pyapp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYAPP", raising=False)

    assert command_env() is None


@pytest.mark.usefixtures("pyapp")
def test_commands_lose_what_pyapp_adds() -> None:
    env = command_env()

    assert env is not None
    assert env["PATH"] == os.pathsep.join(USER_PATH)
    assert "PYAPP" not in env
    assert "PYAPP_COMMAND_NAME" not in env
    assert env["PIMP_TESTING"] == os.environ["PIMP_TESTING"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("pyapp")
async def test_a_shell_action_runs_without_what_pyapp_adds() -> None:
    code = "import json, os; print(json.dumps([os.environ.get('PYAPP'), os.environ['PATH']]))"
    argv = [sys.executable, "-c", code]
    if sys.platform == "win32":
        command = subprocess.list2cmdline(argv)
    else:
        command = shlex.join(argv)

    res = await run_shell_command(command)

    assert res.returncode == 0, res.err
    assert json.loads(res.out) == [None, os.pathsep.join(USER_PATH)]

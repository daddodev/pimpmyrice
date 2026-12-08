import json
import logging
import shutil
from typing import Any, Iterator

import pytest
from rich.logging import RichHandler

from pimpmyrice import commands as c
from pimpmyrice.cli.app import app, main
from pimpmyrice.config_paths import MODULES_DIR
from pimpmyrice.files import create_config_dirs
from pimpmyrice.theme_store import ThemeStore
from tests.helpers import example_theme, write_module


def parse(*argv: str) -> Any:
    return app(list(argv))


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """main() sets up logging for the process: undo it for the next tests."""
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)
    for handler in root.handlers[:]:
        if isinstance(handler, RichHandler):
            root.removeHandler(handler)


def test_list_options_repeat() -> None:
    command = parse(
        "random",
        "--tag",
        "dark",
        "--tag",
        "warm",
        "--exclude-module",
        "kitty",
        "--exclude-module",
        "waybar",
        "--style",
        "a",
        "--style",
        "b",
    )
    assert command == c.Random(
        tags=["dark", "warm"], exclude_modules=["kitty", "waybar"], styles=["a", "b"]
    )
    # one value per flag: the next word is the mode, not another module
    assert parse("theme", "set", "nord", "--module", "kitty", "light") == c.ThemeSet(
        theme="nord", mode="light", modules=["kitty"]
    )


def test_mode_is_positional() -> None:
    assert parse("theme", "set", "nord", "light") == c.ThemeSet(
        theme="nord", mode="light"
    )
    assert parse("theme", "show") == c.ThemeShow()


def test_gen_random_and_refresh_work_at_the_top_level() -> None:
    gen = ("gen", "a.jpg", "https://x.org/b.png", "--apply", "--tag", "warm")
    assert parse(*gen) == parse("theme", *gen)
    assert parse(*gen) == c.Gen(
        images=["a.jpg", "https://x.org/b.png"], apply=True, tags=["warm"]
    )
    assert parse("random", "--name", "n") == parse("theme", "random", "--name", "n")
    assert parse("refresh") == parse("theme", "refresh") == c.Refresh()


def test_usage_errors_exit_with_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["theme", "set"]) == 2
    assert main(["them", "list"]) == 2
    capsys.readouterr()
    assert main(["--json", "gen"]) == 2
    error = json.loads(capsys.readouterr().out)
    assert "IMAGES" in error["error"]["message"]


@pytest.fixture
def themes() -> Iterator[ThemeStore]:
    create_config_dirs()
    store = ThemeStore()
    store.load_all()
    yield store
    store.load_all()
    for name in [n for n in store.themes if n.startswith("cli_")]:
        store.delete(name)
    shutil.rmtree(MODULES_DIR / "cli_mod", ignore_errors=True)
    shutil.rmtree(MODULES_DIR / "cli_boom", ignore_errors=True)


def run_json(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, Any]:
    capsys.readouterr()
    code = main(["--json", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_json_output(themes: ThemeStore, capsys: pytest.CaptureFixture[str]) -> None:
    themes.save(example_theme("cli_theme", tags={"warm"}))
    write_module("cli_mod")
    write_module("cli_boom", "boom")

    code, listed = run_json(capsys, "theme", "list")
    assert code == 0 and listed["kind"] == "theme_list"
    assert {"name": "cli_theme", "modes": ["dark"], "tags": ["warm"]} in listed[
        "themes"
    ]

    code, applied = run_json(capsys, "theme", "set", "cli_theme", "--module", "cli_mod")
    assert code == 0 and applied["kind"] == "apply"
    assert (applied["theme"], applied["mode"]) == ("cli_theme", "dark")
    assert [(m["name"], m["status"]) for m in applied["modules"]] == [
        ("cli_mod", "finished")
    ]

    # every selected module failed: an error, with the report
    code, failed = run_json(capsys, "theme", "set", "cli_theme", "--module", "cli_boom")
    assert code == 1 and "every module failed" in failed["error"]["message"]
    assert [
        (m["name"], m["status"], m["error"]) for m in failed["result"]["modules"]
    ] == [("cli_boom", "failed", "boom")]

    # an error logged along the way fails the command too
    code, failed = run_json(
        capsys, "tags", "add", "cli_theme", "cli_gone", "--tag", "x"
    )
    assert code == 1 and 'theme "cli_gone" not found' in failed["error"]["message"]

    code, renamed = run_json(capsys, "theme", "rename", "cli_theme", "cli_renamed")
    assert code == 0 and renamed is None

    code, failed = run_json(capsys, "theme", "show", "cli_theme")
    assert code == 1
    assert 'did you mean "cli_renamed"' in failed["error"]["message"]

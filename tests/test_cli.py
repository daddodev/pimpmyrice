import asyncio
import io
import json
import logging
import shutil
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
import yaml
from rich.logging import RichHandler

from pimpmyrice import commands as c
from pimpmyrice.cli.app import app, main
from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    MODULES_DIR,
    PALETTES_DIR,
    STYLES_DIR,
    THEME_FILTERS_FILE,
    THEMES_DIR,
)
from pimpmyrice.files import create_config_dirs
from pimpmyrice.theme import ThemeManager
from pimpmyrice.theme_store import ThemeStore
from tests.helpers import example_theme, palette, write_module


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


class Terminal(io.TextIOWrapper):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def pipe(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Sets what the next command reads from a stdin that is no terminal."""

    def set_stdin(text: str) -> None:
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text.encode())))

    return set_stdin


@pytest.mark.parametrize(
    ("kind", "folder", "content"),
    [
        ("style", STYLES_DIR, {"gaps": {"inner": 3}, "on": "yes", "é": "#ff0000"}),
        ("palette", PALETTES_DIR, palette("#123456").model_dump(mode="json")),
    ],
)
def test_global_get_set_delete(
    kind: str,
    folder: Path,
    content: dict[str, Any],
    tmp_path: Path,
    pipe: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    create_config_dirs()
    source = tmp_path / "source.json"
    source.write_text(json.dumps(content))
    first, second = folder / "cli_first.yaml", folder / "cli_second.yaml"
    try:
        assert main([kind, "set", "cli_first", str(source)]) == 0
        capsys.readouterr()
        assert main([kind, "get", "cli_first"]) == 0
        printed = capsys.readouterr().out
        assert yaml.safe_load(printed) == content

        # what get prints, set reads back
        pipe(printed)
        assert main([kind, "set", "cli_second", "-"]) == 0
        assert second.read_text(encoding="utf-8") == first.read_text(encoding="utf-8")

        # nothing on stdin, as after a failed get, keeps the old content
        pipe("")
        code, failed = run_json(capsys, kind, "set", "cli_second", "-")
        assert code == 1 and "mapping in stdin" in failed["error"]["message"]
        code, failed = run_json(capsys, kind, "set", "cli_second", "gone.yaml")
        assert code == 1 and "gone.yaml" in failed["error"]["message"]
        assert second.read_text(encoding="utf-8") == first.read_text(encoding="utf-8")

        # replacing one asks, or needs --yes
        old = second.read_text(encoding="utf-8")
        other = {**content, "normal": {"bg": "#abcdef", "fg": "#000000"}}
        source.write_text(json.dumps(other))
        command = (kind, "set", "cli_second", str(source))
        pipe("")
        code, failed = run_json(capsys, *command)
        assert code == 1 and "pass --yes to replace" in failed["error"]["message"]
        # Ctrl+D
        monkeypatch.setattr("sys.stdin", Terminal(io.BytesIO(b"")))
        assert main(list(command)) == 1
        assert "cancelled" in "".join(capsys.readouterr())
        monkeypatch.setattr("sys.stdin", Terminal(io.BytesIO(b"n\n")))
        assert main(list(command)) == 1
        shown = "".join(capsys.readouterr())
        assert f'replace all of {kind} "cli_second"? [y/N]' in shown
        assert second.read_text(encoding="utf-8") == old
        monkeypatch.setattr("sys.stdin", Terminal(io.BytesIO(b"y\n")))
        assert main(list(command)) == 0
        assert yaml.safe_load(second.read_text(encoding="utf-8")) == other
        assert main(["--yes", kind, "set", "cli_second", str(source)]) == 0

        pipe("")
        code, failed = run_json(capsys, kind, "delete", "cli_first")
        assert code == 1 and "pass --yes" in failed["error"]["message"]
        assert first.exists()
        assert main([kind, "delete", "cli_first", "--yes"]) == 0
        assert not first.exists()
        assert parse(kind, "delete", "x", "--unlink").unlink
    finally:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)


def test_whole_files_need_yes_to_be_replaced(
    themes: ThemeStore,
    pipe: Callable[[str], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    themes.save(example_theme("cli_theme", tags={"warm"}))
    # writes the default base style
    assert main(["style", "get-base"]) == 0
    base_style = BASE_STYLE_FILE.read_text(encoding="utf-8")
    THEME_FILTERS_FILE.unlink(missing_ok=True)
    cases: list[tuple[list[str], list[str], Path, dict[str, Any]]] = [
        (
            ["theme", "get", "cli_theme"],
            ["theme", "replace", "cli_theme", "-"],
            THEMES_DIR / "cli_theme" / "theme.yaml",
            {"tags": ["cold"]},
        ),
        (
            ["style", "get-base"],
            ["style", "set-base", "-"],
            BASE_STYLE_FILE,
            {"cli": 1},
        ),
        (
            ["filters", "get"],
            ["filters", "set", "-"],
            THEME_FILTERS_FILE,
            {"filters": [{"name": "b", "expression": ""}]},
        ),
    ]
    try:
        pipe(json.dumps({"filters": [{"name": "a", "expression": "'x' in tags"}]}))
        assert main(["filters", "set", "-", "--yes"]) == 0

        for get, write, file, change in cases:
            capsys.readouterr()
            assert main(get) == 0
            changed = {**yaml.safe_load(capsys.readouterr().out), **change}
            old = file.read_text(encoding="utf-8")

            pipe(json.dumps(changed))
            code, failed = run_json(capsys, *write)
            assert code == 1 and "pass --yes to replace" in failed["error"]["message"]
            assert file.read_text(encoding="utf-8") == old

            pipe(json.dumps(changed))
            assert main([*write, "--yes"]) == 0
            capsys.readouterr()
            assert main(get) == 0
            assert yaml.safe_load(capsys.readouterr().out) == changed

        # a file for something else
        pipe(json.dumps({"border": {"radius": 1}}))
        code, failed = run_json(capsys, "filters", "set", "-", "--yes")
        assert code == 1 and "invalid filters: border" in failed["error"]["message"]
    finally:
        BASE_STYLE_FILE.write_text(base_style, encoding="utf-8")
        THEME_FILTERS_FILE.unlink(missing_ok=True)


def test_get_prints_what_set_reads_without_utf8(
    pipe: Callable[[str], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    create_config_dirs()
    first, second = STYLES_DIR / "cli_first.yaml", STYLES_DIR / "cli_second.yaml"
    try:
        pipe('{"é": "日本"}')
        assert main(["style", "set", "cli_first", "-"]) == 0
        # a pipe on Windows
        printed = io.BytesIO()
        with monkeypatch.context() as patch:
            patch.setattr("sys.stdout", io.TextIOWrapper(printed, encoding="cp1252"))
            assert main(["style", "get", "cli_first"]) == 0
            text = printed.getvalue().decode("ascii")
        pipe(text)
        assert main(["style", "set", "cli_second", "-"]) == 0
        assert yaml.safe_load(second.read_text(encoding="utf-8")) == {"é": "日本"}
    finally:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)


def test_set_refuses_a_style_only_the_writer_sees(
    pipe: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    create_config_dirs()
    tm = ThemeManager()
    style = STYLES_DIR / "cli_first.yaml"
    try:
        style.write_text("a: 1\n", encoding="utf-8")
        # as when the daemon has another config folder than the shell
        monkeypatch.setattr("pimpmyrice.cli.run.STYLES_DIR", tmp_path)
        pipe("b: 1")
        code, failed = run_json(capsys, "style", "set", "cli_first", "-")
        assert code == 1 and "exists: pass --yes" in failed["error"]["message"]
        assert style.read_text(encoding="utf-8") == "a: 1\n"
        old_format = style.with_suffix(".json")
        style.rename(old_format)
        with pytest.raises(Exception, match="exists: pass --yes"):
            asyncio.run(tm.save_global("style", "cli_first", {"b": 1}, replace=False))
        old_format.rename(style)
        pipe("b: 1")
        assert main(["style", "set", "cli_first", "-", "--yes"]) == 0
        assert yaml.safe_load(style.read_text(encoding="utf-8")) == {"b": 1}
    finally:
        style.unlink(missing_ok=True)


def test_content_that_would_not_arrive_as_typed(
    pipe: Callable[[str], None], capsys: pytest.CaptureFixture[str]
) -> None:
    def read(text: str) -> Any:
        pipe(text)
        return parse("style", "set", "x", "-").style

    assert read('{"a": 1e-3, "b": 1E5}') == {"a": 0.001, "b": 100000.0}
    # a style may use the names of the envelope
    for style in (
        {"kind": "palettes", "border": 1},
        {"error": {"message": "#ff0000"}, "border": 1},
    ):
        assert read(json.dumps(style)) == style

    for text in ("a: {1: web}", "on: 1", "a: 2026-01-01", "a: .inf"):
        with pytest.raises(Exception, match="put it in quotes"):
            read(text)
    for command in (["style", "get-base"], ["style", "get", "cli_gone"]):
        _, printed = run_json(capsys, *command)
        with pytest.raises(Exception, match="output of --json"):
            read(json.dumps(printed))

    # not a file name
    assert main(["style", "set", "x", "--foo"]) == 2

import shutil
from pathlib import Path
from typing import Iterator

import pytest

from pimpmyrice import commands as c
from pimpmyrice.config_paths import MODULES_DIR
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.execute import execute
from pimpmyrice.files import create_config_dirs
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.results import (
    ApplyResult,
    GenResult,
    InfoResult,
    ModuleListResult,
    NameListResult,
    ThemeListResult,
    ThemeShowResult,
)
from pimpmyrice.theme import ThemeManager
from tests.helpers import EXAMPLE, example_theme, palette, write_module


@pytest.fixture
def tm() -> Iterator[ThemeManager]:
    create_config_dirs()
    manager = ThemeManager()
    themes_before = set(manager.themes)
    modules_before = set(manager.mm.modules)
    applied_before = (manager.config.theme, manager.config.mode)
    yield manager
    manager.config_file.save_theme_and_mode(*applied_before)
    for name in set(manager.themes) - themes_before:
        manager.store.delete(name)
    for name in set(manager.mm.modules) - modules_before:
        shutil.rmtree(MODULES_DIR / name, ignore_errors=True)
        manager.config_file.set_disabled(name, False)


def add_module(tm: ThemeManager, name: str, function_name: str) -> None:
    tm.mm.load_module(write_module(name, function_name))


@pytest.mark.asyncio
async def test_list_commands_return_data(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_list_b", tags={"warm"}))
    tm.store.save(example_theme("exec_list_a", mode_name="light"))

    themes = await execute(tm, c.ThemeList())
    assert isinstance(themes, ThemeListResult)
    names = [t.name for t in themes.themes]
    assert names == sorted(names)
    listed = {t.name: t for t in themes.themes}
    assert listed["exec_list_b"].tags == ["warm"]
    assert listed["exec_list_a"].modes == ["light"]

    tags = await execute(tm, c.TagsList())
    assert isinstance(tags, NameListResult) and "warm" in tags.names


@pytest.mark.asyncio
async def test_unknown_names_suggest_the_closest(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_gruvbox"))
    add_module(tm, "exec_kitty", "ok")

    with pytest.raises(Exception, match='did you mean "exec_gruvbox"'):
        await execute(tm, c.ThemeSet(theme="exec_gruvbx"))
    with pytest.raises(Exception, match='did you mean "exec_kitty"'):
        await execute(tm, c.ModuleEnable(modules=["exec_kity"]))
    with pytest.raises(Exception, match='mode "drak" not found.*"dark"'):
        await execute(tm, c.ThemeShow(theme="exec_gruvbox", mode="drak"))


@pytest.mark.asyncio
async def test_apply_reports_progress_and_returns_each_module(
    tm: ThemeManager,
) -> None:
    tm.store.save(example_theme("exec_apply"))
    add_module(tm, "exec_ok", "ok")
    add_module(tm, "exec_boom", "boom")
    events: list[ModuleProgress] = []

    result = await execute(
        tm,
        c.ThemeSet(theme="exec_apply", modules=["exec_ok", "exec_boom"]),
        events.append,
    )

    assert isinstance(result, ApplyResult)
    assert (result.theme, result.mode) == ("exec_apply", "dark")
    runs = {m.name: m for m in result.modules}
    assert runs["exec_ok"].status == "finished"
    assert runs["exec_boom"].status == "failed"
    assert runs["exec_boom"].error == "boom"
    assert sorted((e.module, e.status) for e in events) == [
        ("exec_boom", "failed"),
        ("exec_boom", "started"),
        ("exec_ok", "finished"),
        ("exec_ok", "started"),
    ]
    assert tm.config.theme == "exec_apply"


@pytest.mark.asyncio
async def test_state_changes_return_none(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_old"))
    add_module(tm, "exec_mod", "ok")

    renamed = await execute(tm, c.ThemeRename(theme="exec_old", new_name="exec_new"))
    assert renamed is None
    assert "exec_new" in tm.themes and "exec_old" not in tm.themes

    assert await execute(tm, c.ModuleDisable(modules=["exec_mod"])) is None
    modules = await execute(tm, c.ModuleList())
    assert isinstance(modules, ModuleListResult)
    listed = {m.name: m for m in modules.modules}
    assert listed["exec_mod"].enabled is False
    assert listed["exec_mod"].origin == "local"

    assert await execute(tm, c.ThemeDelete(theme="exec_new")) is None
    assert "exec_new" not in tm.themes


@pytest.mark.asyncio
async def test_show_describes_a_theme(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_show", tags={"b", "a"}))

    shown = await execute(tm, c.ThemeShow(theme="exec_show"))

    assert isinstance(shown, ThemeShowResult)
    assert shown.mode == "dark" and shown.tags == ["a", "b"]
    assert Path(shown.wallpaper).is_file()
    colors = {color.name: color.hex for color in shown.palette}
    assert colors["normal.bg"] == "#000000"
    assert len(colors) == 22


@pytest.mark.asyncio
async def test_info_shows_the_mode_and_palette_an_apply_uses(
    tm: ThemeManager,
) -> None:
    tm.store.save(
        example_theme("exec_info", mode_name="light", mode_palette=palette("#123456"))
    )
    # the config keeps a mode the theme lacks; applying it used its first mode
    tm.config_file.save_theme_and_mode("exec_info", "dark")

    shown = await execute(tm, c.Info())

    assert isinstance(shown, InfoResult)
    assert (shown.theme, shown.mode) == ("exec_info", "light")
    colors = {color.name: color.hex for color in shown.palette}
    assert colors["normal.bg"] == "#123456"


@pytest.mark.asyncio
async def test_gen_applies_the_last_theme_it_generated(tm: ThemeManager) -> None:
    tm.mm.load_module(write_module("exec_gen_ok"))
    before = set(tm.themes)
    command = c.Gen(
        images=[str(EXAMPLE), str(EXAMPLE.with_name("missing.jpg"))], apply=True
    )

    # the second image fails, and the first theme is still applied
    with pytest.raises(CommandFailed, match="missing.jpg") as failed:
        await execute(tm, command)

    assert isinstance(failed.value.result, GenResult)
    (name,) = set(tm.themes) - before
    assert failed.value.result.themes == [name]
    assert failed.value.result.applied is not None
    assert failed.value.result.applied.theme == name == tm.config.theme

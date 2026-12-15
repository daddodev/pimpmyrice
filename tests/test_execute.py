import json
import shutil
from pathlib import Path
from typing import Iterator

import pytest

from pimpmyrice import commands as c
from pimpmyrice.config_paths import GUI_CONFIG_FILE, MODULES_DIR, THEME_FILTERS_FILE
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.execute import execute
from pimpmyrice.files import create_config_dirs, load_yaml
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.results import (
    ApplyResult,
    BaseStyleResult,
    ConfigResult,
    GenResult,
    GuiConfigResult,
    InfoResult,
    ModuleListResult,
    ModulesResult,
    NameListResult,
    ThemeDictResult,
    ThemeFiltersResult,
    ThemeListResult,
    ThemeShowResult,
    ThemesResult,
)
from pimpmyrice.theme import ThemeManager
from pimpmyrice.theme_filters import ThemeFilter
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


@pytest.mark.asyncio
async def test_app_reads_return_json_forms(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_get_b", tags={"x"}))
    tm.store.save(example_theme("exec_get_a"))
    add_module(tm, "exec_get_mod", "ok")

    themes = await execute(tm, c.ThemeGet(names=["exec_get_b", "exec_get_a"]))
    assert isinstance(themes, ThemesResult)
    assert list(themes.themes) == ["exec_get_a", "exec_get_b"]
    assert themes.themes["exec_get_b"]["tags"] == ["x"]
    every = await execute(tm, c.ThemeGet())
    assert isinstance(every, ThemesResult) and set(every.themes) == set(tm.themes)
    with pytest.raises(Exception, match='did you mean "exec_get_a"'):
        await execute(tm, c.ThemeGet(names=["exec_get_aa"]))

    modules = await execute(tm, c.ModuleGet(names=["exec_get_mod"]))
    assert isinstance(modules, ModulesResult)
    assert modules.modules["exec_get_mod"]["enabled"] is True
    assert "on_events" in modules.modules["exec_get_mod"]

    config = await execute(tm, c.ConfigGet())
    assert isinstance(config, ConfigResult)
    assert config.config == tm.config.model_dump(mode="json")

    base_style = await execute(tm, c.BaseStyleGet())
    assert isinstance(base_style, BaseStyleResult)
    # colors come back as strings, ready for JSON
    json.dumps(base_style.style)


@pytest.mark.asyncio
async def test_gui_config_is_read_as_the_module_wrote_it(tm: ThemeManager) -> None:
    GUI_CONFIG_FILE.unlink(missing_ok=True)
    with pytest.raises(Exception, match="pimp-gui module writes it"):
        await execute(tm, c.GuiConfigGet())

    GUI_CONFIG_FILE.write_text('{"cssVars": {"background": "#000000"}}')
    try:
        first = await execute(tm, c.GuiConfigGet())
        GUI_CONFIG_FILE.write_text('{"cssVars": {"background": "#ffffff"}}')
        second = await execute(tm, c.GuiConfigGet())
    finally:
        GUI_CONFIG_FILE.unlink()

    assert isinstance(first, GuiConfigResult) and isinstance(second, GuiConfigResult)
    assert first.config["cssVars"]["background"] == "#000000"
    assert second.config["cssVars"]["background"] == "#ffffff"
    assert not GUI_CONFIG_FILE.with_suffix(".yaml").exists()


@pytest.mark.asyncio
async def test_style_set_commands_save_the_style(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_style"))

    result = await execute(
        tm, c.ThemeStyleSet(theme="exec_style", style={"accent": "#ff0000"})
    )

    assert result is None
    assert str(tm.themes["exec_style"].style["accent"]) == "#ff0000"


@pytest.mark.asyncio
async def test_theme_dict_is_json_for_the_theme_and_mode_a_read_names(
    tm: ThemeManager,
) -> None:
    tm.store.save(example_theme("exec_dict", mode_palette=palette("#123456")))
    tm.config_file.save_theme_and_mode(None, "dark")
    with pytest.raises(Exception, match="no theme set"):
        await execute(tm, c.ThemeDict())

    # the config's mode is missing from the theme, which falls back to its first
    tm.config_file.save_theme_and_mode("exec_dict", "light")
    result = await execute(tm, c.ThemeDict())

    assert isinstance(result, ThemeDictResult)
    assert (result.theme, result.mode) == ("exec_dict", "dark")
    theme_dict = result.theme_dict
    assert json.loads(json.dumps(theme_dict)) == theme_dict
    assert theme_dict["normal"]["bg"] == "#123456"
    assert theme_dict["panel"]["bg"] == "#123456"
    assert theme_dict["border"]["radius"] == 15
    assert theme_dict["font"]["normal"]["family"] == "DejaVu Sans"
    assert Path(theme_dict["wallpaper"]["path"]).is_file()
    assert theme_dict["wallpaper"]["mode"] == "fill"

    with pytest.raises(Exception, match='did you mean "exec_dict"'):
        await execute(tm, c.ThemeDict(theme="exec_dic"))
    with pytest.raises(Exception, match='mode "light" not found'):
        await execute(tm, c.ThemeDict(theme="exec_dict", mode="light"))


@pytest.mark.asyncio
async def test_theme_dict_names_the_theme_it_failed_for(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_dict_bad", style={"from_global": "missing"}))

    with pytest.raises(
        Exception, match='theme_dict for theme "exec_dict_bad": style "missing"'
    ):
        await execute(tm, c.ThemeDict(theme="exec_dict_bad"))


@pytest.mark.asyncio
async def test_filters_set_replaces_the_saved_filters(tm: ThemeManager) -> None:
    THEME_FILTERS_FILE.unlink(missing_ok=True)
    try:
        empty = await execute(tm, c.FiltersGet())
        assert empty == ThemeFiltersResult(filters=[], default=None)

        warm = ThemeFilter(name=" warm ", expression="warm and not light")
        dark = ThemeFilter(name="dark", expression="dark")
        saved = await execute(tm, c.FiltersSet(filters=[warm, dark], default="warm"))
        assert saved is None

        result = await execute(tm, c.FiltersGet())
        assert isinstance(result, ThemeFiltersResult)
        assert [f.name for f in result.filters] == ["warm", "dark"]
        assert result.default == "warm"
        assert load_yaml(THEME_FILTERS_FILE) == {
            "filters": [
                {"name": "warm", "expression": "warm and not light"},
                {"name": "dark", "expression": "dark"},
            ],
            "default": "warm",
        }

        with pytest.raises(Exception, match='^filter "dark" is defined twice$'):
            await execute(tm, c.FiltersSet(filters=[dark, dark]))
        with pytest.raises(
            Exception, match='^default filter "drak" not found, did you mean "dark"'
        ):
            await execute(tm, c.FiltersSet(filters=[dark], default="drak"))
        # a failed set keeps the saved filters
        assert tm.get_theme_filters() == result

        with pytest.raises(ValueError, match="filter name is empty"):
            c.command_adapter.validate_python(
                {
                    "command": "filters set",
                    "filters": [{"name": "  ", "expression": "x"}],
                }
            )

        assert await execute(tm, c.FiltersSet()) is None
        assert await execute(tm, c.FiltersGet()) == empty
    finally:
        THEME_FILTERS_FILE.unlink(missing_ok=True)


def test_commands_declare_how_the_daemon_queues_them() -> None:
    reads = [
        c.ThemeList(),
        c.ThemeShow(),
        c.TagsList(),
        c.Info(),
        c.ThemeGet(),
        c.ConfigGet(),
        c.ModuleGet(),
        c.GuiConfigGet(),
        c.ThemeDict(),
        c.FiltersGet(),
    ]
    assert {command.kind for command in reads} == {"read"}

    full_applies = [c.ThemeSet(theme="t", palette="p"), c.Random()]
    assert {command.kind for command in full_applies} == {"full_apply"}
    assert c.Refresh().kind == "refresh"

    writes = [
        c.ThemeSet(theme="t", modules=["kitty"]),
        c.Refresh(exclude_modules=["kitty"]),
        # a refresh with options does what a waiting apply may not
        c.Refresh(palette="p"),
        c.Refresh(mode="light"),
        c.ModeSet(mode="light"),
        c.ModeToggle(),
        c.ThemeExport(theme="t", out_dir="/tmp"),
        c.Gen(images=["a.png"], apply=True),
        c.TagsAdd(themes=["t"], tags=["x"]),
        c.BaseStyleSet(style={}),
        c.ThemeStyleSet(theme="t", style={}),
        c.FiltersSet(),
    ]
    assert {command.kind for command in writes} == {"write"}

    # kind is not a field, so it stays out of the JSON a client sends
    assert "kind" not in c.ThemeSet(theme="t").model_dump()

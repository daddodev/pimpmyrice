import json
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Iterator

import pytest
import requests
import yaml
from PIL import Image

from pimpmyrice import commands as c
from pimpmyrice.archives import archive_file, remove_old_folders
from pimpmyrice.color_extract import extract_colors
from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.config_paths import (
    ARCHIVES_DIR,
    MODULES_DIR,
    OS_CONFIG_DIR,
    PALETTES_DIR,
    STYLES_DIR,
    THEME_FILTERS_FILE,
    THEMES_DIR,
)
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.execute import execute
from pimpmyrice.files import create_config_dirs, load_yaml, save_yaml
from pimpmyrice.module import ModuleManager
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.results import (
    ApplyResult,
    ArchiveResult,
    BaseStyleResult,
    ConfigResult,
    GenResult,
    InfoResult,
    ModuleFileResult,
    ModuleListResult,
    ModulesResult,
    ModuleSummary,
    NameListResult,
    OfficialModule,
    OfficialModulesResult,
    PaletteResult,
    PalettesResult,
    SchemaResult,
    StylesResult,
    ThemeDictResult,
    ThemeFileResult,
    ThemeFiltersResult,
    ThemeImportResult,
    ThemeListResult,
    ThemeShowResult,
    ThemesResult,
)
from pimpmyrice.theme import ThemeManager
from pimpmyrice.theme_export import share_zip, unpack_share_zip
from pimpmyrice.theme_filters import ThemeFilter
from pimpmyrice.theme_utils import Mode, Theme, Wallpaper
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
async def test_module_list_keeps_how_each_module_last_ran(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_runs"))
    script = {"action": "python", "py_file_path": "apply.py", "function_name": "ok"}
    tm.mm.load_module(write_module("exec_run_ok", scripts={"reload": [script]}))
    add_module(tm, "exec_run_boom", "boom")

    async def listed() -> dict[str, ModuleSummary]:
        result = await execute(tm, c.ModuleList())
        assert isinstance(result, ModuleListResult)
        return {m.name: m for m in result.modules}

    before = await listed()
    assert before["exec_run_ok"].scripts == ["reload"]
    assert before["exec_run_ok"].last_run is None

    both = ["exec_run_ok", "exec_run_boom"]
    await execute(tm, c.ThemeSet(theme="exec_runs", modules=both))
    await execute(tm, c.ThemeSet(theme="exec_runs", modules=["exec_run_ok"]))
    after = await listed()
    ok, boom = after["exec_run_ok"].last_run, after["exec_run_boom"].last_run
    assert ok is not None and ok.status == "finished"
    # an apply that left it out keeps its last run
    assert boom is not None and (boom.status, boom.error) == ("failed", "boom")

    # an export runs no python actions, and leaves the last runs alone
    out = MODULES_DIR.parent / "exec_runs_export"
    try:
        await execute(
            tm, c.ThemeExport(theme="exec_runs", out_dir=str(out), modules=both)
        )
    finally:
        shutil.rmtree(out, ignore_errors=True)
    assert tm.mm.last_runs["exec_run_boom"] == boom
    # a restarted daemon reads them back
    assert ModuleManager(tm.config_file).last_runs["exec_run_boom"] == boom

    await execute(tm, c.ModuleDelete(modules=["exec_run_boom"]))
    assert "exec_run_boom" not in tm.mm.last_runs
    # and a folder removed by hand
    shutil.rmtree(MODULES_DIR / "exec_run_ok")
    assert tm.mm.reload_module("exec_run_ok")
    assert "exec_run_ok" not in tm.mm.last_runs


@pytest.mark.asyncio
async def test_module_official_lists_the_organization_repos(
    tm: ThemeManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Answer:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> list[dict[str, object]]:
            return [
                {
                    "name": "waybar",
                    "description": "Bar colors",
                    "archived": False,
                    "topics": ["linux", "wayland"],
                },
                {"name": ".github", "description": None, "archived": False},
                {"name": "old", "description": None, "archived": True},
                {"name": "alacritty", "description": None, "archived": False},
            ]

    monkeypatch.setattr(requests, "get", lambda *_, **__: Answer())
    result = await execute(tm, c.ModuleOfficial())
    assert isinstance(result, OfficialModulesResult)
    assert result.modules == [
        OfficialModule(name="alacritty", description=""),
        OfficialModule(name="waybar", description="Bar colors", os=["linux"]),
    ]

    def offline(*_: object, **__: object) -> None:
        raise requests.ConnectionError("no network")

    monkeypatch.setattr(requests, "get", offline)
    with pytest.raises(Exception, match="could not list the official modules"):
        await execute(tm, c.ModuleOfficial())


def git(*args: str | Path) -> None:
    """Run git in the test home, as a test author."""
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@test", *map(str, args)],
        check=True,
        capture_output=True,
    )


@pytest.mark.asyncio
async def test_module_update_pulls_and_applies(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_upd_theme"))
    tm.config_file.save_theme_and_mode("exec_upd_theme", "dark")
    remote = MODULES_DIR.parent / "exec_upd.git"
    other = MODULES_DIR.parent / "exec_upd_other"
    module_dir = MODULES_DIR / "exec_upd"
    try:
        git("init", "-q", "--bare", remote)
        git("clone", "-q", remote, module_dir)
        write_module("exec_upd", exist_ok=True)
        git("-C", module_dir, "add", ".")
        git("-C", module_dir, "commit", "-q", "-m", "first")
        git("-C", module_dir, "push", "-q", "-u", "origin", "HEAD")
        tm.mm.load_module(module_dir)

        # someone pushes a script and a file action over a file the user has
        git("clone", "-q", remote, other)
        script = {"action": "python", "py_file_path": "apply.py", "function_name": "ok"}
        write = {"action": "file", "target": "{{CONFIG_DIR}}/exec_upd/out.conf"}
        manifest = other / "module.yaml"
        data = load_yaml(manifest)
        data["scripts"] = {"reload": [script]}
        data["on_events"]["theme_apply"].append(write)
        save_yaml(manifest, data)
        (other / "templates").mkdir()
        (other / "templates" / "out.conf.j2").write_text("from the module")
        git("-C", other, "add", ".")
        git("-C", other, "commit", "-q", "-m", "add a script and a file")
        git("-C", other, "push", "-q")
        mine = OS_CONFIG_DIR / "exec_upd" / "out.conf"
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_text("mine")
        mine.chmod(0o600)

        assert await execute(tm, c.ModuleUpdate(module="exec_upd")) is None
        assert list(tm.mm.modules["exec_upd"].scripts) == ["reload"]
        # the current theme applied to it, after a backup of the user's file
        assert tm.mm.last_runs["exec_upd"].status == "finished"
        assert mine.read_text() == "from the module"
        backup = mine.with_name("out.conf.bkp")
        assert backup.read_text() == "mine"
        if os.name == "posix":
            assert backup.stat().st_mode & 0o777 == 0o600

        # a local change to module.yaml makes git refuse a pull that touches it
        with (module_dir / "module.yaml").open("a") as file:
            file.write("# mine\n")
        save_yaml(manifest, {**load_yaml(manifest), "after": ["exec_upd_local"]})
        git("-C", other, "commit", "-q", "-am", "order it")
        git("-C", other, "push", "-q")
        with pytest.raises(Exception, match="git pull failed(.|\n)*drop it with"):
            await execute(tm, c.ModuleUpdate(module="exec_upd"))
        assert (module_dir / "module.yaml").read_text().endswith("# mine\n")

        # a checkout loading converted from module.json
        (module_dir / "module.json").write_text("{}")
        git("-C", module_dir, "add", "module.json")
        git("-C", module_dir, "commit", "-q", "-m", "a json manifest")
        (module_dir / "module.json").unlink()
        with pytest.raises(Exception, match="was converted from module.json"):
            await execute(tm, c.ModuleUpdate(module="exec_upd"))
    finally:
        shutil.rmtree(remote, ignore_errors=True)
        shutil.rmtree(other, ignore_errors=True)
        shutil.rmtree(OS_CONFIG_DIR / "exec_upd", ignore_errors=True)

    add_module(tm, "exec_upd_local", "ok")
    with pytest.raises(Exception, match="was not cloned from git"):
        await execute(tm, c.ModuleUpdate(module="exec_upd_local"))

    with pytest.raises(Exception, match='module "exec_upd_nope" not found'):
        await execute(tm, c.ModuleUpdate(module="exec_upd_nope"))


@pytest.mark.asyncio
async def test_module_file_reads_the_manifest_and_templates(
    tm: ThemeManager,
) -> None:
    module_dir = write_module("exec_files")
    tm.mm.load_module(module_dir)
    (module_dir / "templates" / "sub").mkdir(parents=True)
    (module_dir / "templates" / "sub" / "conf.j2").write_text("{{ normal.bg }}")
    (module_dir / "templates" / "blob.bin").write_bytes(b"\xff\xfe\x00")
    secret = MODULES_DIR.parent / "exec_files_secret"
    secret.write_text("secret")
    try:
        (module_dir / "templates" / "outside.j2").symlink_to(secret)
        result = await execute(tm, c.ModuleFileGet(module="exec_files"))
    finally:
        secret.unlink()
    assert isinstance(result, ModuleFileResult)
    assert "function_name: ok" in result.manifest
    # binary files and links out of the module stay out
    assert result.templates == {"sub/conf.j2": "{{ normal.bg }}"}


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


@pytest.mark.asyncio
async def test_global_styles_and_palettes_round_trip(tm: ThemeManager) -> None:
    style_file = STYLES_DIR / "exec_glob.yaml"
    palette_file = PALETTES_DIR / "exec_glob.yaml"
    try:
        style = {"gaps": {"inner": 3}, "border": {"active": "rgb(255, 0, 0)"}}
        assert await execute(tm, c.StyleSet(name="exec_glob", style=style)) is None
        assert load_yaml(style_file) == style
        styles = await execute(tm, c.StyleGet(names=["exec_glob"]))
        assert styles == StylesResult(
            styles={
                "exec_glob": {"gaps": {"inner": 3}, "border": {"active": "#ff0000"}}
            }
        )

        with pytest.raises(Exception, match="invalid palette: .*secondary"):
            await execute(
                tm,
                c.PaletteSet(
                    name="exec_glob",
                    palette={**palette().model_dump(mode="json"), "secondary": {}},
                ),
            )
        assert not palette_file.exists()
        content = palette("#123456").model_dump(mode="json")
        await execute(tm, c.PaletteSet(name="exec_glob", palette=content))
        assert load_yaml(palette_file) == content
        palettes = await execute(tm, c.PaletteGet(names=["exec_glob"]))
        assert palettes == PalettesResult(palettes={"exec_glob": content})

        with pytest.raises(Exception, match='invalid name "../x"'):
            await execute(tm, c.StyleSet(name="../x", style={}))
        with pytest.raises(Exception, match='style "exec_gone" not found'):
            await execute(tm, c.StyleGet(names=["exec_gone"]))

        # a theme that links a global keeps it from being deleted
        tm.store.save(
            example_theme(
                "exec_glob_user",
                mode_palette=LinkPalette(from_global="exec_glob"),
                mode_style={"from_global": "exec_glob"},
            )
        )
        for command in (
            c.StyleDelete(name="exec_glob"),
            c.PaletteDelete(name="exec_glob"),
        ):
            with pytest.raises(Exception, match="is used by exec_glob_user"):
                await execute(tm, command)
        assert style_file.exists() and palette_file.exists()

        tm.store.delete("exec_glob_user")
        modeless = example_theme("exec_glob_user", style={"from_global": "exec_glob"})
        modeless.modes = {}
        tm.store.save(modeless)
        with pytest.raises(Exception, match="is used by exec_glob_user"):
            await execute(tm, c.StyleDelete(name="exec_glob"))
        tm.store.delete("exec_glob_user")
        await execute(tm, c.StyleDelete(name="exec_glob"))
        await execute(tm, c.PaletteDelete(name="exec_glob"))
        assert not style_file.exists() and not palette_file.exists()
        assert "exec_glob" not in tm.styles and "exec_glob" not in tm.palettes
        with pytest.raises(Exception, match='palette "exec_glob" not found'):
            await execute(tm, c.PaletteDelete(name="exec_glob"))
    finally:
        style_file.unlink(missing_ok=True)
        palette_file.unlink(missing_ok=True)


def test_commands_declare_how_the_daemon_queues_them() -> None:
    reads = [
        c.ThemeList(),
        c.ThemeShow(),
        c.TagsList(),
        c.Info(),
        c.ThemeGet(),
        c.ConfigGet(),
        c.ModuleGet(),
        c.ModuleOfficial(),
        c.ModuleFileGet(module="m"),
        c.ThemeDict(),
        c.FiltersGet(),
        c.ThemeFileGet(theme="t"),
        c.PaletteGenerate(theme="t"),
        c.PaletteAdjust(palette={}),
        c.SchemaGet(name="theme"),
        c.ThemeShare(theme="t"),
        c.StyleGet(),
        c.PaletteGet(),
    ]
    assert {command.kind for command in reads} == {"read"}
    assert c.ThemePreview(theme="t", file={}).kind == "preview"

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
        c.ThemeUpdate(theme="t", file={}, apply=True),
        c.ThemeExportZip(theme="t"),
        c.StyleSet(name="s", style={}),
        c.StyleDelete(name="s"),
        c.PaletteSet(name="p", palette={}),
        c.PaletteDelete(name="p"),
    ]
    assert {command.kind for command in writes} == {"write"}

    # kind is not a field, so it stays out of the JSON a client sends
    assert "kind" not in c.ThemeSet(theme="t").model_dump()


@pytest.mark.asyncio
async def test_theme_file_keeps_an_outside_wallpaper_absolute(
    tm: ThemeManager,
) -> None:
    tm.store.save(example_theme("exec_file"))
    theme_file = THEMES_DIR / "exec_file" / "theme.yaml"

    read = await execute(tm, c.ThemeFileGet(theme="exec_file"))
    assert isinstance(read, ThemeFileResult)
    assert read.file == load_yaml(theme_file)
    assert read.last_modified == tm.themes["exec_file"].last_modified

    # a hand-written theme.yaml can name an image anywhere
    save_yaml(theme_file, {**read.file, "wallpaper": {"path": str(EXAMPLE)}})
    tm.store.reload("exec_file")
    read = await execute(tm, c.ThemeFileGet(theme="exec_file"))
    assert isinstance(read, ThemeFileResult)
    assert read.file["wallpaper"] == {"path": str(EXAMPLE)}

    # saving that content copies the image in
    await execute(tm, c.ThemeUpdate(theme="exec_file", file=read.file))
    assert load_yaml(theme_file)["wallpaper"] == {"path": "example.jpg"}


@pytest.mark.asyncio
async def test_palette_reads_generate_and_adjust(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_palettes"))

    generated = await execute(tm, c.PaletteGenerate(theme="exec_palettes"))
    assert isinstance(generated, PalettesResult)
    assert {"dark", "light"} <= set(generated.palettes)
    Palette.model_validate(generated.palettes["dark"])
    with pytest.raises(Exception, match='^mode "lihgt" not found'):
        await execute(tm, c.PaletteGenerate(theme="exec_palettes", mode="lihgt"))
    # an image other than the wallpaper, relative to the theme's folder
    other = c.PaletteGenerate(theme="exec_palettes", image="nope.jpg")
    with pytest.raises(FileNotFoundError, match=r"exec_palettes[\\/]nope\.jpg"):
        await execute(tm, other)

    async def adjusted(color: str, **shift: float) -> str:
        red = palette(color).model_dump(mode="json")
        command = c.PaletteAdjust.model_validate({"palette": red, **shift})
        result = await execute(tm, command)
        assert isinstance(result, PaletteResult)
        bg: str = result.palette["normal"]["bg"]
        return bg

    assert await adjusted("#ff0000") == "#ff0000"
    assert await adjusted("#ff0000", hue=120) == "#00ff00"
    assert await adjusted("#ff0000", hue=-120) == "#0000ff"
    # grey stays grey, whatever the hue and saturation
    assert await adjusted("#808080", hue=90, saturation=100) == "#808080"
    assert await adjusted("#ff0000", saturation=-100) == "#808080"
    assert await adjusted("#000000", lightness=100) == "#ffffff"
    assert await adjusted("#000000", contrast=-100) == "#808080"
    assert await adjusted("#404040", contrast=100) == "#000000"
    # translucent colors keep their alpha
    assert await adjusted("#ff000080", hue=120) == "#00ff0080"

    with pytest.raises(
        Exception, match=r"^invalid palette: term\.color0: Field required"
    ):
        await execute(tm, c.PaletteAdjust(palette={"term": {}}, hue=10))


@pytest.mark.asyncio
async def test_palette_generate_runs_every_generator_when_extraction_fails(
    tm: ThemeManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    tm.store.save(example_theme("exec_extract"))

    def broken(_: Path) -> None:
        raise ValueError("cannot read the image")

    async def fixed(_: Path) -> Palette:
        return palette("#123456")

    async def failing(_: Path) -> Palette:
        raise ValueError("no colors")

    monkeypatch.setattr("pimpmyrice.theme.extract_colors", broken)
    monkeypatch.setattr(tm, "palette_generators", {"f": fixed, "x": failing})
    generated = await execute(tm, c.PaletteGenerate(theme="exec_extract"))
    assert isinstance(generated, PalettesResult)
    assert set(generated.palettes) == {"f"}


def test_extract_colors_reads_an_image_one_pixel_high(tmp_path: Path) -> None:
    thin = tmp_path / "thin.png"
    Image.new("RGB", (1000, 1), "#ff0000").save(thin)
    assert {str(color) for color, _ in extract_colors(thin)} == {"#ff0000"}


@pytest.mark.asyncio
async def test_schema_get_describes_theme_yaml_and_styles(tm: ThemeManager) -> None:
    theme = await execute(tm, c.SchemaGet(name="theme"))
    assert isinstance(theme, SchemaResult)
    assert set(theme.json_schema["properties"]) == {
        "wallpaper",
        "modes",
        "style",
        "tags",
    }
    assert theme.json_schema["required"] == ["wallpaper"]
    assert "Style" in theme.json_schema["$defs"]

    style = await execute(tm, c.SchemaGet(name="style"))
    assert isinstance(style, SchemaResult)
    assert set(style.json_schema["properties"]) == set(tm.base_style)
    assert style.json_schema["required"] == []


def test_share_zip_renames_wallpapers_that_cannot_sit_together(
    tmp_path: Path,
) -> None:
    theme_dir = tmp_path / "t"
    (theme_dir / "sub").mkdir(parents=True)
    inside = theme_dir / "sub" / "image.jpg"
    outside = tmp_path / "outside"
    outside.mkdir()
    # images from outside the folder go in by their file name
    named_like_the_manifest = outside / "Theme.yaml"
    named_like_a_folder = outside / "sub"
    for image in (inside, named_like_the_manifest, named_like_a_folder):
        shutil.copy(EXAMPLE, image)
    theme = Theme(
        path=theme_dir,
        name="t",
        wallpaper=Wallpaper(path=named_like_the_manifest),
        modes={
            "a": Mode(name="a", palette=palette(), wallpaper=Wallpaper(path=inside)),
            "b": Mode(
                name="b",
                palette=palette(),
                wallpaper=Wallpaper(path=named_like_a_folder),
            ),
        },
    )

    dest = tmp_path / "t.zip"
    share_zip(theme, dest, {}, {})
    with zipfile.ZipFile(dest) as archive:
        assert sorted(archive.namelist()) == [
            "themes/t/Theme_2.yaml",
            "themes/t/sub/image.jpg",
            "themes/t/sub_2",
            "themes/t/theme.yaml",
        ]
        archive.extractall(tmp_path / "out")
    file = load_yaml(tmp_path / "out" / "themes" / "t" / "theme.yaml")
    assert file["wallpaper"]["path"] == "Theme_2.yaml"
    assert file["modes"]["a"]["wallpaper"]["path"] == "sub/image.jpg"
    assert file["modes"]["b"]["wallpaper"]["path"] == "sub_2"


@pytest.mark.asyncio
async def test_share_and_export_zip_build_archives(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_share"))
    # an export needs a module; its python action does not run on export
    add_module(tm, "exec_share_mod", "ok")

    shared = await execute(tm, c.ThemeShare(theme="exec_share"))
    assert isinstance(shared, ArchiveResult)
    assert shared.filename == "exec_share.zip"
    path = archive_file(shared.id)
    assert path is not None and path.name == shared.filename
    with zipfile.ZipFile(path) as archive:
        assert sorted(archive.namelist()) == [
            "themes/exec_share/example.jpg",
            "themes/exec_share/theme.yaml",
        ]
        text = archive.read("themes/exec_share/theme.yaml").decode()
    assert "path: example.jpg" in text

    # the global files a theme links go in as they are, next to the theme
    style_file = STYLES_DIR / "exec_style.yaml"
    palette_file = PALETTES_DIR / "exec_palette.yaml"
    style_file.write_text("# kept\ngaps: {inner: 3}\n")
    save_yaml(palette_file, palette("#123456").model_dump(mode="json"))
    try:
        tm.reload_style("exec_style")
        tm.reload_palette("exec_palette")
        tm.store.save(
            example_theme(
                "exec_linked",
                mode_palette=LinkPalette(from_global="exec_palette"),
                style={"from_global": "exec_style", "gaps": {"outer": 1}},
                mode_style={"from_global": "exec_gone"},
            )
        )
        linked = await execute(tm, c.ThemeShare(theme="exec_linked"))
        assert isinstance(linked, ArchiveResult)
        path = archive_file(linked.id)
        assert path is not None
        with zipfile.ZipFile(path) as archive:
            assert sorted(archive.namelist()) == [
                "palettes/exec_palette.yaml",
                "styles/exec_style.yaml",
                "themes/exec_linked/example.jpg",
                "themes/exec_linked/theme.yaml",
            ]
            assert archive.read("styles/exec_style.yaml") == style_file.read_bytes()
            shared_file = yaml.safe_load(archive.read("themes/exec_linked/theme.yaml"))
        # theme.yaml keeps its links, the missing global's too
        assert shared_file["style"] == {
            "from_global": "exec_style",
            "gaps": {"outer": 1},
        }
        dark = shared_file["modes"]["dark"]
        assert dark["palette"] == {"from_global": "exec_palette"}
        assert dark["style"] == {"from_global": "exec_gone"}
    finally:
        style_file.unlink()
        palette_file.unlink()

    exported = await execute(tm, c.ThemeExportZip(theme="exec_share"))
    assert isinstance(exported, ArchiveResult)
    assert exported.filename == "exec_share_dark.zip"
    path = archive_file(exported.id)
    assert path is not None
    # the export folder went once packed
    assert list(path.parent.iterdir()) == [path]
    with zipfile.ZipFile(path) as archive:
        assert sorted(archive.namelist()) == [
            "exec_share_dark/README.md",
            "exec_share_dark/example.jpg",
        ]

    assert archive_file("not-an-id") is None
    assert archive_file("0" * 32) is None
    # an hour later, it no longer downloads, and the next archive removes it
    hour_ago = time.time() - 3601
    os.utime(path.parent, (hour_ago, hour_ago))
    assert archive_file(exported.id) is None
    assert path.is_file()
    remove_old_folders()
    assert not path.exists()
    assert archive_file(exported.id) is None
    assert archive_file(shared.id) is not None
    shutil.rmtree(ARCHIVES_DIR)


@pytest.mark.asyncio
async def test_import_adds_a_shared_theme_with_its_globals(tm: ThemeManager) -> None:
    style_file = STYLES_DIR / "exec_imp_style.yaml"
    palette_file = PALETTES_DIR / "exec_imp_palette.yaml"
    style_file.write_text("gaps: {inner: 3}\n")
    save_yaml(palette_file, palette("#123456").model_dump(mode="json"))
    tm.reload_style("exec_imp_style")
    tm.reload_palette("exec_imp_palette")
    tm.store.save(
        example_theme(
            "exec_imp",
            mode_palette=LinkPalette(from_global="exec_imp_palette"),
            style={"from_global": "exec_imp_style"},
        )
    )
    shared = await execute(tm, c.ThemeShare(theme="exec_imp"))
    assert isinstance(shared, ArchiveResult)
    archive = archive_file(shared.id)
    assert archive is not None
    try:
        # identical globals are reused, and the theme gets a free name
        copy = await execute(tm, c.ThemeImport(archive=str(archive)))
        assert isinstance(copy, ThemeImportResult)
        assert copy.name == "exec_imp_2"
        theme = tm.themes[copy.name]
        assert theme.style["from_global"] == "exec_imp_style"
        assert (theme.path / "example.jpg").is_file()
        assert not (STYLES_DIR / "exec_imp_style_2.yaml").exists()

        # a global that differs here comes in under a free name, linked
        style_file.write_text("gaps: {inner: 9}\n")
        tm.reload_style("exec_imp_style")
        other = await execute(tm, c.ThemeImport(archive=str(archive)))
        assert isinstance(other, ThemeImportResult)
        theme = tm.themes[other.name]
        assert theme.style["from_global"] == "exec_imp_style_2"
        assert load_yaml(STYLES_DIR / "exec_imp_style_2.yaml") == {"gaps": {"inner": 3}}
        assert "exec_imp_style_2" in tm.styles
        dark = theme.modes["dark"].palette
        assert dark == LinkPalette(from_global="exec_imp_palette")
    finally:
        for name in [n for n in tm.themes if n.startswith("exec_imp")]:
            tm.store.delete(name)
        for file in (*STYLES_DIR.glob("exec_imp*"), *PALETTES_DIR.glob("exec_imp*")):
            file.unlink()


def test_unpack_share_zip_keeps_to_the_share_layout(tmp_path: Path) -> None:
    def zipped(*members: str) -> Path:
        path = tmp_path / "share.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for member in members:
                archive.writestr(member, "wallpaper: {path: a.jpg}\n")
        return path

    dest = tmp_path / "out"
    dest.mkdir()
    archive = zipped(
        "themes/x/theme.yaml",
        "themes/x/../../evil.txt",
        "/abs.txt",
        "notes/readme.txt",
        "styles/s.yaml",
        "styles/deeper/t.yaml",
    )
    assert unpack_share_zip(archive, dest) == dest / "themes" / "x"
    found = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*.*"))
    assert found == ["styles/s.yaml", "themes/x/theme.yaml"]
    assert not (tmp_path / "evil.txt").exists()

    for members, message in (
        (("themes/x/theme.yaml", "themes/y/theme.yaml"), "one folder in themes/"),
        (("themes/x/a.jpg",), "has no theme.yaml"),
    ):
        shutil.rmtree(dest)
        dest.mkdir()
        with pytest.raises(Exception, match=message):
            unpack_share_zip(zipped(*members), dest)
    (tmp_path / "plain.zip").write_text("no")
    with pytest.raises(Exception, match="it is not a .zip"):
        unpack_share_zip(tmp_path / "plain.zip", dest)

    shutil.rmtree(dest)
    dest.mkdir()
    aliased = tmp_path / "aliased.zip"
    with zipfile.ZipFile(aliased, "w") as written:
        written.writestr("themes/x/theme.yaml", "a: &x [1]\nb: *x\n")
    with pytest.raises(Exception, match="uses YAML aliases"):
        unpack_share_zip(aliased, dest)


@pytest.mark.asyncio
async def test_import_reads_no_global_outside_the_share_file(
    tm: ThemeManager, tmp_path: Path
) -> None:
    # a style file that reading would migrate, and so rewrite
    victim = tmp_path / "victim.yaml"
    victim.write_text("color: $primary\n")
    archive = tmp_path / "escape.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.write(EXAMPLE, "themes/exec_esc/a.jpg")
        zipped.writestr(
            "themes/exec_esc/theme.yaml",
            f"wallpaper: a.jpg\nstyle: {{from_global: {tmp_path / 'victim'}}}\n",
        )
    with pytest.raises(Exception, match="invalid name"):
        await execute(tm, c.ThemeImport(archive=str(archive)))
    assert victim.read_text() == "color: $primary\n"
    assert "exec_esc" not in tm.themes


@pytest.mark.asyncio
async def test_import_keeps_a_missing_link_name_free(
    tm: ThemeManager, tmp_path: Path
) -> None:
    local = STYLES_DIR / "exec_res.yaml"
    local.write_text("gaps: {inner: 1}\n")
    tm.reload_style("exec_res")
    archive = tmp_path / "reserved.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.write(EXAMPLE, "themes/exec_res/a.jpg")
        zipped.writestr(
            "themes/exec_res/theme.yaml",
            "wallpaper: a.jpg\nstyle: {from_global: exec_res}\n"
            "modes:\n  dark:\n    palette: {from_global: x}\n"
            "    style: {from_global: exec_res_2}\n",
        )
        zipped.writestr("styles/exec_res.yaml", "gaps: {inner: 2}\n")
    try:
        result = await execute(tm, c.ThemeImport(archive=str(archive)))
        assert isinstance(result, ThemeImportResult)
        theme = tm.themes[result.name]
        # the shared file skips exec_res_2, which the theme links without one
        assert theme.style["from_global"] == "exec_res_3"
        assert theme.modes["dark"].style["from_global"] == "exec_res_2"
        assert not (STYLES_DIR / "exec_res_2.yaml").exists()
    finally:
        for name in [n for n in tm.themes if n.startswith("exec_res")]:
            tm.store.delete(name)
        for file in STYLES_DIR.glob("exec_res*"):
            file.unlink()


@pytest.mark.asyncio
async def test_import_writes_no_global_when_the_theme_fails(
    tm: ThemeManager, tmp_path: Path
) -> None:
    local = STYLES_DIR / "exec_part.yaml"
    local.write_text("gaps: {inner: 1}\n")
    tm.reload_style("exec_part")
    archive = tmp_path / "part.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr(
            "themes/exec_part/theme.yaml",
            "wallpaper: missing.jpg\nstyle: {from_global: exec_part}\n",
        )
        zipped.writestr("styles/exec_part.yaml", "gaps: {inner: 2}\n")
    try:
        with pytest.raises(FileNotFoundError, match="missing.jpg"):
            await execute(tm, c.ThemeImport(archive=str(archive)))
        assert not (STYLES_DIR / "exec_part_2.yaml").exists()
        assert "exec_part_2" not in tm.styles
    finally:
        local.unlink()


@pytest.mark.asyncio
async def test_import_refuses_a_wallpaper_outside_the_share_file(
    tm: ThemeManager, tmp_path: Path
) -> None:
    archive = tmp_path / "outside.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("themes/exec_out/theme.yaml", f"wallpaper: {EXAMPLE}\n")
    with pytest.raises(Exception, match="is not in the share file"):
        await execute(tm, c.ThemeImport(archive=str(archive)))
    assert "exec_out" not in tm.themes


@pytest.mark.asyncio
async def test_theme_dict_reads_unsaved_content(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_draft", style={"gaps": {"inner": 1}}))
    read = await execute(tm, c.ThemeFileGet(theme="exec_draft"))
    assert isinstance(read, ThemeFileResult)

    draft = {**read.file, "style": {"gaps": {"inner": 2}}}
    result = await execute(tm, c.ThemeDict(theme="exec_draft", file=draft))
    assert isinstance(result, ThemeDictResult)
    assert result.theme_dict["gaps"]["inner"] == 2

    result = await execute(
        tm,
        c.ThemeDict(
            theme="exec_draft",
            base_style={**tm.base_style, "exec_key": "#ff0000"},
            styles={"exec_unsaved": {"gaps": {"inner": 3}}},
        ),
    )
    assert isinstance(result, ThemeDictResult)
    # an unsaved global style merges last, over the theme's own
    assert result.theme_dict["gaps"]["inner"] == 3
    assert result.theme_dict["exec_key"] == "#ff0000"
    assert "exec_unsaved" not in tm.styles


@pytest.mark.asyncio
async def test_deleting_with_unlink_copies_the_global_into_its_themes(
    tm: ThemeManager,
) -> None:
    content = palette("#123456").model_dump(mode="json")
    await execute(tm, c.PaletteSet(name="exec_unl", palette=content))
    await execute(
        tm, c.StyleSet(name="exec_unl", style={"gaps": {"inner": 3, "outer": 4}})
    )
    try:
        tm.store.save(
            example_theme(
                "exec_unl_user",
                mode_palette=LinkPalette(from_global="exec_unl"),
                style={"from_global": "exec_unl", "gaps": {"outer": 9}},
            )
        )
        await execute(tm, c.PaletteDelete(name="exec_unl", unlink=True))

        # a style that resets a key cannot fold into one that sets it again
        await execute(tm, c.StyleSet(name="exec_reset", style={"bar": None}))
        tm.store.save(
            example_theme(
                "exec_unl_reset",
                style={"from_global": "exec_reset", "bar": {"exec_x": 1}},
            )
        )
        with pytest.raises(Exception, match='"exec_unl_reset" would look different'):
            await execute(tm, c.StyleDelete(name="exec_reset", unlink=True))
        assert "exec_reset" in tm.styles

        # expressions do not run in the check, so a random one does not refuse
        await execute(tm, c.StyleSet(name="exec_rand", style={}))
        tm.store.save(
            example_theme(
                "exec_unl_rand",
                style={"from_global": "exec_rand", "pick": "{{ range(99) | random }}"},
            )
        )
        await execute(tm, c.StyleDelete(name="exec_rand", unlink=True))

        await execute(tm, c.StyleDelete(name="exec_unl", unlink=True))

        theme = tm.themes["exec_unl_user"]
        assert theme.modes["dark"].palette == palette("#123456")
        # the theme's own keys stay over the copied ones
        assert theme.style == {"gaps": {"inner": 3, "outer": 9}}
        on_disk = load_yaml(THEMES_DIR / "exec_unl_user" / "theme.yaml")
        assert "from_global" not in str(on_disk)
        assert "exec_unl" not in tm.styles and "exec_unl" not in tm.palettes
    finally:
        for file in ("exec_unl.yaml", "exec_reset.yaml", "exec_rand.yaml"):
            (STYLES_DIR / file).unlink(missing_ok=True)
        (PALETTES_DIR / "exec_unl.yaml").unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_typed_theme_yaml_keeps_its_comments(tm: ThemeManager) -> None:
    tm.store.save(example_theme("exec_text"))
    read = await execute(tm, c.ThemeFileGet(theme="exec_text"))
    assert isinstance(read, ThemeFileResult) and read.text is not None

    file = {**read.file, "tags": ["typed"]}
    text = read.text + "# kept on save\ntags:\n- typed\n"
    await execute(tm, c.ThemeUpdate(theme="exec_text", file=file, text=text))
    theme_yaml = THEMES_DIR / "exec_text" / "theme.yaml"
    assert theme_yaml.read_text() == text
    again = await execute(tm, c.ThemeFileGet(theme="exec_text"))
    assert isinstance(again, ThemeFileResult) and again.text == text

    # text that reads otherwise is not written; the save updates the file,
    # which keeps the comments it has
    file = {**read.file, "tags": ["other"]}
    await execute(tm, c.ThemeUpdate(theme="exec_text", file=file, text=text))
    assert theme_yaml.read_text() != text
    assert "# kept on save" in theme_yaml.read_text()
    assert load_yaml(theme_yaml)["tags"] == ["other"]

    # text PyYAML cannot load is not written either, and the save stands
    tagged = read.text + "tags: !custom [typed]\n"
    file = {**read.file, "tags": ["typed"]}
    await execute(tm, c.ThemeUpdate(theme="exec_text", file=file, text=tagged))
    assert "!custom" not in theme_yaml.read_text()
    assert load_yaml(theme_yaml)["tags"] == ["typed"]

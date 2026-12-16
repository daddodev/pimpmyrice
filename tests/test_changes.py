import os
import shutil
import stat
from typing import Iterator

import pytest

from pimpmyrice.changes import (
    Applied,
    BaseStyleChanged,
    Change,
    ConfigChanged,
    ModuleDeleted,
    ModuleSaved,
    PalettesChanged,
    Previewed,
    StylesChanged,
    ThemeDeleted,
    ThemeFiltersChanged,
    ThemeSaved,
)
from pimpmyrice.colors import Color, LinkPalette, Palette
from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    CONFIG_FILE,
    MODULES_DIR,
    PALETTES_DIR,
    STYLES_DIR,
    THEME_FILTERS_FILE,
    THEMES_DIR,
    THUMBNAILS_DIR,
)
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.files import create_config_dirs, load_yaml, save_yaml
from pimpmyrice.results import ThemeUpdateResult
from pimpmyrice.theme import ThemeManager
from pimpmyrice.theme_filters import ThemeFilter
from tests.helpers import example_theme, palette, write_module


class Recorder:
    """A change sink that keeps the changes until `take` returns them."""

    def __init__(self) -> None:
        self.changes: list[Change] = []

    def __call__(self, change: Change) -> None:
        self.changes.append(change)

    def take(self) -> list[Change]:
        changes, self.changes = self.changes, []
        return changes


@pytest.fixture
def changes() -> Recorder:
    return Recorder()


@pytest.fixture
def tm(changes: Recorder) -> Iterator[ThemeManager]:
    create_config_dirs()
    base_style = BASE_STYLE_FILE.read_bytes() if BASE_STYLE_FILE.exists() else None
    manager = ThemeManager(changes)
    themes_before = set(manager.themes)
    modules_before = set(manager.mm.modules)
    disabled_before = list(manager.config.disabled_modules)
    applied_before = (manager.config.theme, manager.config.mode)
    changes.take()
    yield manager
    manager.config_file.save_theme_and_mode(*applied_before)
    for name in set(manager.themes) - themes_before:
        manager.store.delete(name)
    for name in set(manager.mm.modules) - modules_before:
        shutil.rmtree(MODULES_DIR / name, ignore_errors=True)
    for name in set(manager.config.disabled_modules) - set(disabled_before):
        manager.config_file.set_disabled(name, False)
    for name in disabled_before:
        manager.config_file.set_disabled(name, True)
    if base_style is not None:
        BASE_STYLE_FILE.write_bytes(base_style)


async def only_module(tm: ThemeManager, name: str) -> None:
    """Disable every module but `name`, so a full apply runs only it."""
    tm.mm.load_module(write_module(name))
    for other in set(tm.mm.modules) - {name}:
        await tm.mm.set_enabled(other, False)


def applied(theme: str, modules: list[str], colors: Palette | None = None) -> Applied:
    return Applied(
        theme=theme, mode="dark", palette=colors or palette(), modules=modules
    )


@pytest.mark.asyncio
async def test_saving_renaming_and_deleting_a_theme(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_a"))
    assert changes.take() == [ThemeSaved(name="chg_a")]

    tm.config_file.save_theme_and_mode("chg_a", "dark")
    assert changes.take() == [ConfigChanged()]

    await tm.rename_theme("chg_a", "chg_b")
    assert changes.take() == [
        ThemeDeleted(name="chg_a"),
        ConfigChanged(),
        ThemeSaved(name="chg_b"),
    ]

    await tm.delete_theme("chg_b")
    assert changes.take() == [ThemeDeleted(name="chg_b"), ConfigChanged()]


@pytest.mark.asyncio
async def test_tags_save_a_theme_once_and_only_when_they_change(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_tags", tags={"a"}))
    changes.take()

    await tm.add_tags(["chg_tags"], {"a", "b", "c"})
    assert changes.take() == [ThemeSaved(name="chg_tags")]
    assert tm.themes["chg_tags"].tags == {"a", "b", "c"}

    await tm.add_tags(["chg_tags"], {"a"})
    await tm.remove_tags(["chg_tags"], {"missing"})
    assert changes.take() == []

    await tm.remove_tags(["chg_tags"], {"a", "b"})
    assert changes.take() == [ThemeSaved(name="chg_tags")]
    assert tm.themes["chg_tags"].tags == {"c"}


@pytest.mark.asyncio
async def test_a_failed_tag_save_leaves_the_theme_for_a_retry(
    tm: ThemeManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pimpmyrice import theme_store

    await tm.save_theme(example_theme("chg_retry", tags={"a"}))

    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(theme_store, "save_yaml", fail)
    with pytest.raises(OSError):
        await tm.add_tags(["chg_retry"], {"b"})
    with pytest.raises(OSError):
        await tm.remove_tags(["chg_retry"], {"a"})
    assert tm.themes["chg_retry"].tags == {"a"}

    monkeypatch.undo()
    await tm.add_tags(["chg_retry"], {"b"})
    await tm.remove_tags(["chg_retry"], {"a"})
    assert load_yaml(THEMES_DIR / "chg_retry" / "theme.yaml")["tags"] == ["b"]


@pytest.mark.asyncio
async def test_apply_reports_the_theme_mode_palette_and_modules(
    tm: ThemeManager, changes: Recorder
) -> None:
    # a style can override palette colors, and the modules get its color
    await tm.save_theme(example_theme("chg_apply", style={"normal": {"bg": "#ff0000"}}))
    tm.mm.load_module(write_module("chg_ok"))
    tm.mm.load_module(write_module("chg_boom", "boom"))
    changes.take()

    await tm.apply_theme("chg_apply", include_modules=["chg_ok"])

    expected = palette()
    expected.normal.bg = Color("#ff0000")
    assert changes.take() == [
        ConfigChanged(),
        Applied(theme="chg_apply", mode="dark", palette=expected, modules=["chg_ok"]),
    ]

    # a palette color the parser rejects: the modules still run, unreported
    await tm.save_theme(example_theme("chg_odd", style={"term": {"color0": "rgb"}}))
    changes.take()
    await tm.apply_theme("chg_odd", include_modules=["chg_ok"])
    assert changes.take() == [ConfigChanged()]

    await tm.apply_theme(
        "chg_apply", include_modules=["chg_ok"], exclude_modules=["chg_boom"]
    )
    reported = changes.take()[-1]
    assert isinstance(reported, Applied)
    assert (reported.modules, reported.exclude_modules) == (["chg_ok"], ["chg_boom"])

    # nothing applied: the config stays and no apply is reported
    with pytest.raises(CommandFailed):
        await tm.apply_theme("chg_apply", include_modules=["chg_boom"])
    assert changes.take() == []


@pytest.mark.asyncio
async def test_style_changes_apply_the_current_theme(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_style"))
    await tm.save_theme(example_theme("chg_other"))
    await only_module(tm, "chg_style_mod")
    tm.config_file.save_theme_and_mode("chg_style", "dark")
    changes.take()

    await tm.save_theme_style("chg_other", {"accent": "#ff0000"})
    assert changes.take() == [ThemeSaved(name="chg_other")]

    await tm.save_theme_style("chg_style", {"accent": "#00ff00"})
    assert changes.take() == [ThemeSaved(name="chg_style"), applied("chg_style", [])]
    assert str(tm.themes["chg_style"].style["accent"]) == "#00ff00"

    await tm.save_base_style({**load_yaml(BASE_STYLE_FILE), "chg_key": 1})
    assert changes.take() == [BaseStyleChanged(), applied("chg_style", [])]
    assert tm.base_style["chg_key"] == 1


@pytest.mark.asyncio
async def test_global_saves_apply_the_current_theme_that_links_them(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(
        example_theme(
            "chg_glob",
            mode_palette=LinkPalette(from_global="chg_glob"),
            style={"from_global": "chg_glob"},
        )
    )
    await only_module(tm, "chg_glob_mod")
    try:
        await tm.save_global("palette", "chg_glob", palette().model_dump(mode="json"))
        tm.config_file.save_theme_and_mode("chg_glob", "dark")
        changes.take()

        await tm.save_global("style", "chg_glob", {"accent": "#ff0000"})
        assert changes.take() == [StylesChanged(), applied("chg_glob", [])]
        # the same content changes nothing, and applies again, which retries
        # an apply that failed
        await tm.save_global("style", "chg_glob", {"accent": "#ff0000"})
        assert changes.take() == [applied("chg_glob", [])]

        await tm.save_global("palette", "chg_glob", palette().model_dump(mode="json"))
        assert changes.take() == [applied("chg_glob", [])]
        await tm.save_global("style", "chg_unused", {})
        assert changes.take() == [StylesChanged()]
        await tm.delete_global("style", "chg_unused")
        assert changes.take() == [StylesChanged()]
    finally:
        for file in (
            STYLES_DIR / "chg_glob.yaml",
            STYLES_DIR / "chg_unused.yaml",
            PALETTES_DIR / "chg_glob.yaml",
        ):
            file.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_module_changes(tm: ThemeManager, changes: Recorder) -> None:
    await tm.mm.create_module("chg_created")
    # a new module starts disabled
    assert changes.take() == [ConfigChanged(), ModuleSaved(name="chg_created")]

    await tm.mm.set_enabled("chg_created", True)
    assert changes.take() == [ConfigChanged()]
    await tm.mm.set_enabled("chg_created", True)
    assert changes.take() == []

    await tm.mm.rewrite_modules(names=["chg_created"])
    assert changes.take() == [ModuleSaved(name="chg_created")]

    await tm.mm.delete_module("chg_created")
    assert changes.take() == [ModuleDeleted(name="chg_created")]


@pytest.mark.asyncio
async def test_delete_module_removes_read_only_files(tm: ThemeManager) -> None:
    await tm.mm.create_module("chg_read_only")
    # git marks its object files read-only, and Windows refuses to delete them
    pack = MODULES_DIR / "chg_read_only" / "pack.idx"
    pack.write_bytes(b"")
    pack.chmod(stat.S_IREAD)

    await tm.mm.delete_module("chg_read_only")

    assert not (MODULES_DIR / "chg_read_only").exists()


@pytest.mark.asyncio
async def test_reload_theme_reports_only_a_difference(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_reload"))
    changes.take()

    # its own save reads back the same
    assert tm.reload_theme("chg_reload") is False

    theme_file = THEMES_DIR / "chg_reload" / "theme.yaml"
    data = load_yaml(theme_file)
    save_yaml(theme_file, data)
    assert tm.reload_theme("chg_reload") is False

    save_yaml(theme_file, {**data, "tags": ["edited"]})
    assert tm.reload_theme("chg_reload") is True
    assert tm.themes["chg_reload"].tags == {"edited"}
    assert changes.take() == [ThemeSaved(name="chg_reload")]

    tm.config_file.save_theme_and_mode("chg_reload", "dark")
    changes.take()
    shutil.rmtree(THEMES_DIR / "chg_reload")
    assert tm.reload_theme("chg_reload") is True
    assert tm.reload_theme("chg_reload") is False
    assert "chg_reload" not in tm.themes
    assert changes.take() == [ThemeDeleted(name="chg_reload")]
    # the config keeps naming it, and applying it fails like any missing name
    with pytest.raises(Exception, match='theme "chg_reload" not found'):
        await tm.apply_theme()


@pytest.mark.asyncio
async def test_reload_theme_finds_a_new_folder(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_source"))
    shutil.copytree(THEMES_DIR / "chg_source", THEMES_DIR / "chg_copy")
    changes.take()

    assert tm.reload_theme("chg_copy") is True
    assert changes.take() == [ThemeSaved(name="chg_copy")]


def test_reload_base_style_reports_only_a_difference(
    tm: ThemeManager, changes: Recorder
) -> None:
    data = load_yaml(BASE_STYLE_FILE)
    save_yaml(BASE_STYLE_FILE, data)
    assert tm.reload_base_style() is False

    save_yaml(BASE_STYLE_FILE, {**data, "chg_key": "#123456"})
    assert tm.reload_base_style() is True
    assert str(tm.base_style["chg_key"]) == "#123456"
    assert changes.take() == [BaseStyleChanged()]

    # an editor replacing the file can leave it missing for a moment
    BASE_STYLE_FILE.unlink()
    assert tm.reload_base_style() is False
    assert "chg_key" in tm.base_style


def test_theme_filters_report_a_save_once(
    tm: ThemeManager, changes: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    THEME_FILTERS_FILE.unlink(missing_ok=True)
    try:
        tm.save_theme_filters([ThemeFilter(name="warm", expression="warm")], "warm")
        assert changes.take() == [ThemeFiltersChanged()]
        # the watcher sees the daemon's own write
        assert tm.reload_theme_filters() is False
        assert changes.take() == []

        save_yaml(THEME_FILTERS_FILE, {"filters": [{"name": "a", "expression": "a"}]})
        assert tm.reload_theme_filters() is True
        assert [f.name for f in tm.theme_filters.filters] == ["a"]
        assert changes.take() == [ThemeFiltersChanged()]

        # an invalid file keeps the filters in memory
        save_yaml(THEME_FILTERS_FILE, {"filters": [], "default": "a"})
        assert tm.reload_theme_filters() is False
        assert "theme_filters.yaml" in caplog.text
        assert [f.name for f in tm.theme_filters.filters] == ["a"]

        THEME_FILTERS_FILE.unlink()
        assert tm.reload_theme_filters() is True
        assert tm.theme_filters.filters == []
        assert changes.take() == [ThemeFiltersChanged()]
    finally:
        THEME_FILTERS_FILE.unlink(missing_ok=True)


def test_reload_global_styles_and_palettes(tm: ThemeManager, changes: Recorder) -> None:
    style_file = STYLES_DIR / "chg_style.yaml"
    palette_file = PALETTES_DIR / "chg_palette.yaml"
    try:
        save_yaml(style_file, {"accent": "#ff0000"})
        save_yaml(palette_file, palette().model_dump(mode="json"))
        assert tm.reload_style("chg_style") is True
        assert tm.reload_palette("chg_palette") is True
        assert changes.take() == [StylesChanged(), PalettesChanged()]

        assert tm.reload_style("chg_style") is False
        assert tm.reload_palette("chg_palette") is False

        save_yaml(style_file, {"accent": "#00ff00"})
        save_yaml(palette_file, palette("#111111").model_dump(mode="json"))
        assert tm.reload_style("chg_style") is True
        assert tm.reload_palette("chg_palette") is True
        assert str(tm.palettes["chg_palette"].normal.bg) == "#111111"
        assert changes.take() == [StylesChanged(), PalettesChanged()]
    finally:
        style_file.unlink(missing_ok=True)
        palette_file.unlink(missing_ok=True)

    assert tm.reload_style("chg_style") is True
    assert tm.reload_palette("chg_palette") is True
    assert tm.reload_style("chg_style") is False
    assert tm.reload_palette("chg_palette") is False
    assert "chg_style" not in tm.styles and "chg_palette" not in tm.palettes
    assert changes.take() == [StylesChanged(), PalettesChanged()]


def test_reload_module_compares_the_manifest_and_templates(
    tm: ThemeManager, changes: Recorder
) -> None:
    module_dir = write_module("chg_reload_mod")
    template = module_dir / "templates" / "config.j2"
    template.parent.mkdir()
    template.write_text("bg = {{ normal.bg }}")
    tm.mm.load_module(module_dir)

    assert tm.mm.reload_module("chg_reload_mod") is False

    # the same content written again
    template.write_text("bg = {{ normal.bg }}")
    assert tm.mm.reload_module("chg_reload_mod") is False

    template.write_text("fg = {{ normal.fg }}")
    assert tm.mm.reload_module("chg_reload_mod") is True
    assert tm.mm.reload_module("chg_reload_mod") is False

    manifest = load_yaml(module_dir / "module.yaml")
    save_yaml(module_dir / "module.yaml", {**manifest, "after": ["other"]})
    assert tm.mm.reload_module("chg_reload_mod") is True
    assert tm.mm.modules["chg_reload_mod"].after == ["other"]
    assert changes.take() == [
        ModuleSaved(name="chg_reload_mod"),
        ModuleSaved(name="chg_reload_mod"),
    ]

    shutil.rmtree(module_dir)
    assert tm.mm.reload_module("chg_reload_mod") is True
    assert tm.mm.reload_module("chg_reload_mod") is False
    assert changes.take() == [ModuleDeleted(name="chg_reload_mod")]


def test_config_reload_reports_only_a_difference(
    tm: ThemeManager, changes: Recorder
) -> None:
    tm.config_file.reload()
    assert changes.take() == []

    tm.config_file.set_disabled("chg_off", True)
    assert changes.take() == [ConfigChanged()]
    tm.config_file.set_disabled("chg_off", True)
    assert changes.take() == []


def test_dumping_a_theme_writes_no_thumbnail(tm: ThemeManager) -> None:
    tm.store.save(example_theme("chg_thumb"))
    theme = tm.themes["chg_thumb"]

    dump = theme.model_dump(mode="json")

    assert "thumb" not in dump["wallpaper"]
    assert not (THUMBNAILS_DIR / "chg_thumb").exists()
    # templates can still ask for one
    assert theme.wallpaper.thumb.is_file()


@pytest.mark.asyncio
async def test_update_saves_theme_file_content(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_edit", tags={"a"}))
    await tm.save_theme(example_theme("chg_taken"))
    read = await tm.get_theme_file("chg_edit")
    file = read.file
    file["tags"] = ["b"]
    file["modes"]["dark"]["palette"]["normal"]["bg"] = "#123456"
    file["wallpaper"]["focus"] = {"x": "30%", "y": "60%"}
    changes.take()

    result = await tm.update_theme("chg_edit", file, last_modified=read.last_modified)

    assert result == ThemeUpdateResult(name="chg_edit")
    assert changes.take() == [ThemeSaved(name="chg_edit")]
    saved = load_yaml(THEMES_DIR / "chg_edit" / "theme.yaml")
    assert saved["tags"] == ["b"]
    assert saved["wallpaper"] == {
        "path": "example.jpg",
        "focus": {"x": "30%", "y": "60%"},
    }
    assert saved["modes"]["dark"]["palette"]["normal"]["bg"] == "#123456"

    # an edit that started before the last save
    with pytest.raises(Exception, match='^theme "chg_edit" changed since it was read'):
        await tm.update_theme("chg_edit", file, last_modified=read.last_modified - 1)
    # or before a save by another program, which the watcher has not seen
    read = await tm.get_theme_file("chg_edit")
    theme_yaml = THEMES_DIR / "chg_edit" / "theme.yaml"
    save_yaml(theme_yaml, {**read.file, "tags": ["outside"]})
    later = read.last_modified / 1000 + 5
    os.utime(theme_yaml, (later, later))
    with pytest.raises(Exception, match="changed since it was read"):
        await tm.update_theme("chg_edit", file, last_modified=read.last_modified)
    assert load_yaml(theme_yaml)["tags"] == ["outside"]
    # reading again gets that save, and its mtime, and leaves the reload
    # and its report to the watcher
    read = await tm.get_theme_file("chg_edit")
    assert read.file["tags"] == ["outside"]
    assert tm.themes["chg_edit"].tags == {"b"}
    assert changes.take() == []
    assert tm.reload_theme("chg_edit")
    assert changes.take() == [ThemeSaved(name="chg_edit")]
    # a touch changes only the mtime, which the next read returns
    os.utime(theme_yaml, (later + 5, later + 5))
    read = await tm.get_theme_file("chg_edit")
    assert read.last_modified == (later + 5) * 1000
    await tm.update_theme("chg_edit", file, last_modified=read.last_modified)
    assert load_yaml(theme_yaml)["tags"] == ["b"]
    # reading a file in pre-0.5.0 syntax rewrites it, and returns the
    # rewritten file's mtime
    save_yaml(theme_yaml, {**file, "style": {"bar": {"bg": "$primary.bg"}}})
    os.utime(theme_yaml, (later - 1000, later - 1000))
    read = await tm.get_theme_file("chg_edit")
    assert read.file["style"] == {"bar": {"bg": "{{primary.bg}}"}}
    assert read.last_modified == os.path.getmtime(theme_yaml) * 1000
    await tm.update_theme("chg_edit", file, last_modified=read.last_modified)
    changes.take()
    with pytest.raises(Exception, match='^a theme named "chg_taken" already exists'):
        await tm.update_theme("chg_edit", file, new_name="CHG_taken")
    with pytest.raises(Exception, match="^a theme needs at least one mode"):
        await tm.update_theme("chg_edit", {**file, "modes": {}})
    with pytest.raises(Exception, match=r"^modes\.dark\.palette\.term: "):
        bad = load_yaml(THEMES_DIR / "chg_edit" / "theme.yaml")
        del bad["modes"]["dark"]["palette"]["term"]
        await tm.update_theme("chg_edit", bad)
    assert changes.take() == []

    renamed = await tm.update_theme("chg_edit", file, new_name="Chg Renamed")
    assert renamed.name == "chg_renamed"
    assert changes.take() == [
        ThemeDeleted(name="chg_edit"),
        ThemeSaved(name="chg_renamed"),
    ]


@pytest.mark.asyncio
async def test_update_applies_when_asked_and_reports_the_save_on_failure(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_save_apply"))
    await only_module(tm, "chg_save_apply_mod")
    file = (await tm.get_theme_file("chg_save_apply")).file
    changes.take()

    result = await tm.update_theme("chg_save_apply", file, apply=True)

    assert result.applied is not None and result.applied.theme == "chg_save_apply"
    assert tm.config.theme == "chg_save_apply"
    assert [type(c) for c in changes.take()] == [ThemeSaved, ConfigChanged, Applied]

    tm.mm.load_module(write_module("chg_save_apply_boom", "boom"))
    await tm.mm.set_enabled("chg_save_apply_mod", False)
    with pytest.raises(CommandFailed) as raised:
        await tm.update_theme("chg_save_apply", file, new_name="chg_saved", apply=True)
    failed = raised.value.result
    assert isinstance(failed, ThemeUpdateResult) and failed.name == "chg_saved"
    assert failed.applied is not None and failed.applied.failed
    assert "chg_saved" in tm.themes


@pytest.mark.asyncio
async def test_preview_applies_unsaved_content_without_saving(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_preview"))
    await tm.save_theme(example_theme("chg_current"))
    await only_module(tm, "chg_preview_mod")
    await tm.apply_theme("chg_current")
    theme_file = THEMES_DIR / "chg_preview" / "theme.yaml"
    before = theme_file.read_bytes()
    file = (await tm.get_theme_file("chg_preview")).file
    file["modes"]["dark"]["palette"]["normal"]["bg"] = "#123456"
    changes.take()

    result = await tm.preview_theme("chg_preview", file)

    assert (result.theme, result.mode) == ("chg_preview", "dark")
    assert [(m.name, m.status) for m in result.modules] == [
        ("chg_preview_mod", "finished")
    ]
    expected = palette()
    expected.normal.bg = Color("#123456")
    # no `applied` and no `config_changed`: the current theme stays
    assert changes.take() == [
        Previewed(theme="chg_preview", mode="dark", palette=expected)
    ]
    assert tm.config.theme == "chg_current"
    assert theme_file.read_bytes() == before
    assert tm.themes["chg_preview"].modes["dark"].palette == palette()

    with pytest.raises(Exception, match='^mode "light" not found'):
        await tm.preview_theme("chg_preview", file, "light")
    file["wallpaper"]["path"] = "gone.png"
    with pytest.raises(FileNotFoundError, match="gone.png"):
        await tm.preview_theme("chg_preview", file)
    assert changes.take() == []


@pytest.mark.asyncio
async def test_applies_of_the_current_theme_keep_the_last_overrides(
    tm: ThemeManager, changes: Recorder
) -> None:
    await tm.save_theme(example_theme("chg_over"))
    await only_module(tm, "chg_over_mod")
    await tm.save_global("palette", "chg_over", palette("#222222").model_dump())
    await tm.save_global("style", "chg_over", {"chg_key": 1})
    try:
        await tm.apply_theme(
            "chg_over", palette_name="chg_over", styles_names=["chg_over"]
        )
        assert (tm.config.palette, tm.config.styles) == ("chg_over", ["chg_over"])
        saved = load_yaml(CONFIG_FILE)
        assert (saved["palette"], saved["styles"]) == ("chg_over", ["chg_over"])
        changes.take()

        # a refresh, a mode change or the watcher keeps them
        await tm.apply_theme()
        assert changes.take() == [applied("chg_over", [], palette("#222222"))]
        shown = tm.palette_for()
        assert shown is not None and str(shown.normal.bg) == "#222222"
        assert tm.uses_global("style", "chg_over")
        theme_dict = await tm.get_theme_dict()
        assert theme_dict.theme_dict["chg_key"] == 1
        # the current theme by name too, as its preview and save do
        theme_dict = await tm.get_theme_dict("chg_over")
        assert theme_dict.theme_dict["chg_key"] == 1

        # saving and applying the current theme keeps them too
        read = await tm.get_theme_file("chg_over")
        await tm.update_theme("chg_over", read.file, apply=True)
        assert (tm.config.palette, tm.config.styles) == ("chg_over", ["chg_over"])

        # a deleted global no longer applies, from the next apply on
        await tm.delete_global("style", "chg_over")
        await tm.apply_theme()
        assert tm.config.styles == []
        assert tm.config.palette == "chg_over"

        # an apply of a named theme without overrides drops them
        await tm.apply_theme("chg_over")
        assert tm.config.model_dump(include={"palette", "styles"}) == {
            "palette": None,
            "styles": [],
        }
        assert "palette" not in load_yaml(CONFIG_FILE)
    finally:
        for file in (STYLES_DIR / "chg_over.yaml", PALETTES_DIR / "chg_over.yaml"):
            file.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_a_remembered_global_that_is_gone_no_longer_applies(
    tm: ThemeManager, caplog: pytest.LogCaptureFixture
) -> None:
    await tm.save_theme(example_theme("chg_gone"))
    await only_module(tm, "chg_gone_mod")
    tm.config_file.save_theme_and_mode("chg_gone", "dark", "chg_none", ["chg_none"])
    await tm.apply_theme()
    assert 'palette "chg_none" is gone' in caplog.text
    assert tm.config.model_dump(include={"palette", "styles"}) == {
        "palette": None,
        "styles": [],
    }

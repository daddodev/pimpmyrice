import asyncio
import shutil
from typing import Any, Iterator

import pytest

from pimpmyrice import commands as c
from pimpmyrice.changes import (
    PalettesChanged,
    StylesChanged,
    ThemeDeleted,
    ThemeFiltersChanged,
    ThemeSaved,
)
from pimpmyrice.colors import LinkPalette
from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    CONFIG_FILE,
    GUI_CONFIG_FILE,
    MODULES_DIR,
    PALETTES_DIR,
    STYLES_DIR,
    THEME_FILTERS_FILE,
    THEMES_DIR,
)
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.daemon.event_log import DaemonEvent, GuiConfigChanged
from pimpmyrice.daemon.queue import Job
from pimpmyrice.daemon.watcher import reload_paths
from pimpmyrice.files import create_config_dirs, load_yaml, save_yaml
from tests.helpers import example_theme, palette, write_module


class Recorder:
    def __init__(self, ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch) -> None:
        self.submitted: list[c.Command] = []
        self.events: list[DaemonEvent] = []
        monkeypatch.setattr(
            ctx, "submit", lambda command, *_: self.submitted.append(command)
        )
        monkeypatch.setattr(ctx.events, "publish", self.events.append)

    def clear(self) -> None:
        self.submitted.clear()
        self.events.clear()


@pytest.fixture
def ctx() -> Iterator[DaemonContext]:
    create_config_dirs()
    context = DaemonContext(tray=None)
    yield context
    for name in [n for n in context.tm.themes if n.startswith("watch_")]:
        context.tm.store.delete(name)
    for directory in (STYLES_DIR, PALETTES_DIR, MODULES_DIR):
        for path in directory.glob("watch_*"):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    # `module create` disables the module it creates
    context.tm.config_file.set_disabled("watch_created", False)
    context.tm.config_file.save_theme_and_mode(None, "dark")


def set_current(ctx: DaemonContext, name: str, **fields: Any) -> None:
    ctx.tm.store.save(example_theme(name, **fields))
    ctx.tm.config_file.save_theme_and_mode(name, "dark")


def edit_theme_file(name: str, **changes: object) -> None:
    file = THEMES_DIR / name / "theme.yaml"
    save_yaml(file, {**load_yaml(file), **changes})


def test_the_daemons_own_writes_change_nothing(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    set_current(ctx, "watch_current")
    asyncio.run(ctx.tm.add_tags(["watch_current"], {"warm"}))
    asyncio.run(ctx.tm.mm.create_module("watch_created"))
    recorder.clear()

    reload_paths(
        ctx,
        {
            THEMES_DIR / "watch_current" / "theme.yaml",
            CONFIG_FILE,
            BASE_STYLE_FILE,
            MODULES_DIR / "watch_created" / "module.yaml",
            MODULES_DIR / "watch_created" / "templates",
        },
    )
    assert recorder.submitted == []
    assert recorder.events == []


def test_an_edited_current_theme_applies_and_another_does_not(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    set_current(ctx, "watch_current")
    ctx.tm.store.save(example_theme("watch_other"))
    recorder.clear()

    edit_theme_file("watch_other", tags=["edited"])
    reload_paths(ctx, {THEMES_DIR / "watch_other" / "theme.yaml"})
    assert recorder.events == [ThemeSaved(name="watch_other")]
    assert recorder.submitted == []

    # one apply for a batch with several files
    edit_theme_file("watch_current", tags=["edited"])
    save_yaml(BASE_STYLE_FILE, {**load_yaml(BASE_STYLE_FILE), "watch_key": "x"})
    try:
        reload_paths(
            ctx,
            {
                THEMES_DIR / "watch_current",
                THEMES_DIR / "watch_current" / "theme.yaml",
                BASE_STYLE_FILE,
            },
        )
    finally:
        data = load_yaml(BASE_STYLE_FILE)
        del data["watch_key"]
        save_yaml(BASE_STYLE_FILE, data)
    assert recorder.submitted == [c.Refresh()]


def test_a_theme_edited_while_it_is_being_set_applies_again(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    set_current(ctx, "watch_current")
    ctx.tm.store.save(example_theme("watch_next", style={"from_global": "watch_style"}))
    # `theme set watch_next` runs: the config names the old theme until it ends
    running = Job(1, c.ThemeSet(theme="watch_next"), "cli")
    monkeypatch.setattr(ctx.queue, "_running", running)
    recorder.clear()

    edit_theme_file("watch_next", tags=["edited"])
    reload_paths(ctx, {THEMES_DIR / "watch_next" / "theme.yaml"})
    # and a global style only that theme reads
    save_yaml(STYLES_DIR / "watch_style.yaml", {"watch_key": "x"})
    reload_paths(ctx, {STYLES_DIR / "watch_style.yaml"})
    assert recorder.submitted == [c.Refresh(), c.Refresh()]


def test_a_deleted_current_theme_is_dropped_without_an_apply(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    set_current(ctx, "watch_gone")
    recorder.clear()

    # moved away as a whole: only the folder is reported
    shutil.rmtree(THEMES_DIR / "watch_gone")
    reload_paths(ctx, {THEMES_DIR / "watch_gone"})
    assert recorder.events == [ThemeDeleted(name="watch_gone")]
    assert recorder.submitted == []


def test_globals_apply_only_when_the_current_theme_reads_them(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    set_current(
        ctx,
        "watch_current",
        style={"from_global": "watch_style"},
        mode_palette=LinkPalette(from_global="watch_palette"),
    )
    recorder.clear()

    for name in ("watch_style", "watch_unused"):
        save_yaml(STYLES_DIR / f"{name}.yaml", {"watch_key": name})
    save_yaml(PALETTES_DIR / "watch_palette.yaml", palette().model_dump(mode="json"))
    reload_paths(ctx, {STYLES_DIR / "watch_unused.yaml"})
    assert recorder.submitted == []
    reload_paths(ctx, {STYLES_DIR / "watch_style.yaml"})
    reload_paths(ctx, {PALETTES_DIR / "watch_palette.yaml"})
    assert recorder.submitted == [c.Refresh(), c.Refresh()]
    assert recorder.events == [StylesChanged(), StylesChanged(), PalettesChanged()]


def test_a_module_edit_applies_that_module(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    set_current(ctx, "watch_current")
    module_dir = write_module("watch_module")
    ctx.tm.mm.load_module(module_dir)
    recorder.clear()

    (module_dir / "templates").mkdir()
    (module_dir / "templates" / "conf.j2").write_text("{{ normal.bg }}")
    reload_paths(ctx, {module_dir / "templates" / "conf.j2"})
    assert recorder.submitted == [c.Refresh(modules=["watch_module"])]


def test_config_never_applies_and_gui_config_is_announced(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    ctx.tm.store.save(example_theme("watch_current"))
    recorder.clear()

    # a dotfiles rebuild that brings another theme
    save_yaml(CONFIG_FILE, {**load_yaml(CONFIG_FILE), "theme": "watch_current"})
    GUI_CONFIG_FILE.write_text("{}")
    try:
        reload_paths(ctx, {CONFIG_FILE, GUI_CONFIG_FILE})
    finally:
        GUI_CONFIG_FILE.unlink()
    assert recorder.submitted == []
    assert recorder.events == [GuiConfigChanged()]


def test_edited_theme_filters_reload_and_never_apply(
    ctx: DaemonContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ctx, monkeypatch)
    set_current(ctx, "watch_current")
    recorder.clear()

    save_yaml(THEME_FILTERS_FILE, {"filters": [{"name": "w", "expression": "warm"}]})
    try:
        reload_paths(ctx, {THEME_FILTERS_FILE})
        assert [f.name for f in ctx.tm.theme_filters.filters] == ["w"]
        assert recorder.events == [ThemeFiltersChanged()]
        assert recorder.submitted == []

        recorder.clear()
        reload_paths(ctx, {THEME_FILTERS_FILE})
        assert recorder.events == []
    finally:
        THEME_FILTERS_FILE.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_the_watcher_follows_the_config_directory() -> None:
    create_config_dirs()
    ctx = DaemonContext(tray=None)
    seen: list[DaemonEvent] = []
    ctx.events.publish = seen.append  # type: ignore[method-assign,assignment]
    await ctx.start()
    try:
        # watchfiles reports a change once it has started watching
        for _ in range(100):
            save_yaml(STYLES_DIR / "watch_live.yaml", {"watch_key": len(seen)})
            await asyncio.sleep(0.1)
            if StylesChanged() in seen:
                break
        assert StylesChanged() in seen
    finally:
        await ctx.stop()
        (STYLES_DIR / "watch_live.yaml").unlink()

from __future__ import annotations

import asyncio
import logging
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest
import traykit
from PIL import Image

import pimpmyrice.daemon.tray as tray_module
from pimpmyrice.changes import Applied, ConfigChanged, Previewed
from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.daemon.tray import DEFAULT_COLORS, TrayIcon, logo_colors, render_logo
from pimpmyrice.theme import ThemeManager


def make_palette(primary: tuple[str, str], secondary: tuple[str, str]) -> Palette:
    return Palette.model_validate(
        {
            "term": {f"color{i}": "#000000" for i in range(16)},
            "normal": {"bg": "#16140f", "fg": "#d6c5ab"},
            "primary": {"bg": primary[0], "fg": primary[1]},
            "secondary": {"bg": secondary[0], "fg": secondary[1]},
        }
    )


DARK = make_palette(("#ffffff", "#000000"), ("#ffffff", "#000000"))
PAPER = make_palette(("#000000", "#ffffff"), ("#000000", "#ffffff"))


def test_dark_palette_takes_lighter_primary_for_rice() -> None:
    # dark modes put the bright color in bg
    colors = logo_colors(make_palette(("#e89a40", "#281a0b"), ("#fcc66f", "#3d2f1a")))
    assert colors == {"rice": "#e89a40", "ink": "#281a0b", "blush": "#fcc66f"}


def test_light_palette_gives_the_same_roles() -> None:
    # light modes swap bg and fg, the logo keeps the bright color as rice
    colors = logo_colors(make_palette(("#66431c", "#ffa947"), ("#66502c", "#ffc870")))
    assert colors == {"rice": "#ffa947", "ink": "#66431c", "blush": "#ffc870"}


def test_luminance_linearizes_srgb() -> None:
    # weighting gamma-encoded channels would rank #008000 (0.359) above red (0.213);
    # linearized, red is 0.213 and green 0.154
    colors = logo_colors(make_palette(("#008000", "#ff0000"), ("#008000", "#ff0000")))
    assert colors == {"rice": "#ff0000", "ink": "#008000", "blush": "#ff0000"}


def test_render_logo_recolors_the_vector() -> None:
    img = render_logo({"rice": "#e89a40", "ink": "#281a0b", "blush": "#fcc66f"})
    assert img.size == (256, 256)
    corner = img.getpixel((0, 0))
    assert isinstance(corner, tuple) and corner[3] == 0
    # onigiri.svg units map to pixels as (unit - 44 or 45) * 256 / 424
    assert img.getpixel((128, 63)) == (0xE8, 0x9A, 0x40, 255)  # rice at (256, 150)
    assert img.getpixel((128, 30)) == (0x28, 0x1A, 0x0B, 255)  # outline at (256, 95)
    assert img.getpixel((128, 202)) == (0x28, 0x1A, 0x0B, 255)  # nori at (256, 380)
    assert img.getpixel((63, 141)) == (0xFC, 0xC6, 0x6F, 255)  # blush center (148, 278)


def fake_tm(
    theme: str | None, mode: str, modes: dict[str, Any], palettes: dict[str, Palette]
) -> Any:
    themes = {"t": SimpleNamespace(modes=modes)}
    config = SimpleNamespace(theme=theme, mode=mode, palette=None, styles=[])
    return SimpleNamespace(themes=themes, config=config, palettes=palettes)


def test_palette_for_picks_like_gen_theme_dict() -> None:
    modes = {
        "dark": SimpleNamespace(palette=DARK),
        "light": SimpleNamespace(palette=LinkPalette(from_global="paper")),
        "broken": SimpleNamespace(palette=LinkPalette(from_global="missing")),
    }

    def palette_for(theme: str | None, mode: str, *args: str | None) -> Palette | None:
        tm = fake_tm(theme, mode, modes, {"paper": PAPER})
        return ThemeManager.palette_for(tm, *args)

    assert palette_for("t", "dark", None, None, None) is DARK
    assert palette_for("t", "light", None, None, None) is PAPER
    # a mode the theme lacks falls back to its first mode, like apply_theme
    assert palette_for("t", "sepia", None, None, None) is DARK
    assert palette_for(None, "dark", None, None, None) is None
    # explicit arguments win over the config
    assert palette_for(None, "dark", "t", "light", None) is PAPER
    # --palette wins before the mode is looked at, even when the mode's link is broken
    assert palette_for("t", "broken", None, None, "paper") is PAPER


class FakeTray:
    def __init__(self) -> None:
        self.palettes: list[Palette | None] = []

    def set_palette(self, palette: Palette | None) -> None:
        self.palettes.append(palette)


def test_the_tray_follows_full_applies_while_a_theme_is_set() -> None:
    ctx = DaemonContext.__new__(DaemonContext)
    ctx.tm = fake_tm("t", "dark", {"dark": SimpleNamespace(palette=DARK)}, {})
    ctx.tray = FakeTray()  # type: ignore[assignment]
    ctx.events = SimpleNamespace(publish=lambda _: None)  # type: ignore[assignment]
    ctx._tray_follows = True
    ctx._previewing = False
    tray: Any = ctx.tray

    ctx._on_change(Applied(theme="t", mode="dark", palette=PAPER))
    assert tray.palettes == [PAPER]
    # the desktop shows a preview until the next apply
    ctx._on_change(Previewed(theme="t", mode="dark", palette=DARK))
    ctx._on_change(Applied(theme="t", mode="dark", palette=PAPER))
    assert tray.palettes == [PAPER, DARK, PAPER]
    del tray.palettes[1:]
    # an apply limited to some modules leaves the rest of the desktop alone
    ctx._on_change(Applied(theme="t", mode="dark", palette=DARK, modules=["kitty"]))
    ctx._on_change(ConfigChanged())
    assert tray.palettes == [PAPER]
    # deleting the current theme clears config.theme
    ctx.tm.config.theme = None
    ctx._on_change(ConfigChanged())
    assert tray.palettes == [PAPER, None]
    # but a preview stays on the desktop, as on the tray, until a full apply
    ctx._on_change(Previewed(theme="t", mode="dark", palette=DARK))
    ctx._on_change(ConfigChanged())
    assert tray.palettes == [PAPER, None, DARK]
    ctx._on_change(Applied(theme="t", mode="dark", palette=PAPER))
    ctx.tm.config.theme = None
    ctx._on_change(ConfigChanged())
    assert tray.palettes == [PAPER, None, DARK, PAPER, None]


def test_set_palette_recolors_the_icon_once_per_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tray = TrayIcon()
    tray.set_palette(DARK)
    assert tray._tray.icon.tobytes() == render_logo(logo_colors(DARK)).tobytes()

    renders: list[dict[str, str]] = []

    def counting_render(colors: dict[str, str]) -> Image.Image:
        renders.append(colors)
        return render_logo(colors)

    monkeypatch.setattr(tray_module, "render_logo", counting_render)
    tray.set_palette(DARK)
    assert renders == []
    tray.set_palette(None)
    assert renders == [DEFAULT_COLORS]


@pytest.mark.asyncio
async def test_runs_without_a_tray_where_there_is_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    tray = TrayIcon()

    async def unavailable() -> None:
        raise traykit.TrayUnavailable("no session bus")

    monkeypatch.setattr(tray._tray, "start", unavailable)
    with caplog.at_level(logging.INFO, logger="pimpmyrice.daemon.tray"):
        async with tray:
            tray.set_palette(DARK)
    assert caplog.messages == ["running without a tray icon: no session bus"]


@pytest.mark.asyncio
async def test_a_tray_that_does_not_start_does_not_hold_up_the_daemon(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    tray = TrayIcon()
    cancelled: list[bool] = []

    async def hangs() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(tray_module, "TRAY_START_TIMEOUT", 0.05)
    monkeypatch.setattr(tray._tray, "start", hangs)
    with caplog.at_level(logging.INFO, logger="pimpmyrice.daemon.tray"):
        async with tray:
            pass
    assert cancelled == [True]
    assert caplog.messages == ["the tray icon did not start in 0 s, running without it"]


def test_open_gui_is_greyed_out_until_the_app_is_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    found: list[str | None] = [None]
    monkeypatch.setattr(tray_module, "find_gui", lambda: found[0])
    started: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", started.append)
    tray = TrayIcon()
    assert [(i.label, i.enabled) for i in tray._tray.menu] == [
        ("Open GUI", False),
        ("Stop server", True),
    ]
    # no default item, so a left click opens the menu
    assert not any(i.default for i in tray._tray.menu)
    menu = tray._tray.menu
    tray.check_gui()
    assert tray._tray.menu is menu

    found[0] = "/opt/pimp-gui"
    tray.check_gui()
    open_gui = tray._tray.menu[0]
    assert open_gui.enabled and open_gui.default
    open_gui.action()
    assert started == [["/opt/pimp-gui"]]

    # an app removed since the last check: the click logs it and greys it out
    found[0] = None
    with caplog.at_level(logging.ERROR, logger="pimpmyrice.daemon.tray"):
        open_gui.action()
    assert started == [["/opt/pimp-gui"]]
    assert caplog.messages[0].startswith("found no app")
    assert not tray._tray.menu[0].enabled


@pytest.mark.asyncio
async def test_the_running_tray_finds_an_app_started_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found: list[str | None] = [None]
    monkeypatch.setattr(tray_module, "find_gui", lambda: found[0])
    monkeypatch.setattr(tray_module, "GUI_CHECK_INTERVAL", 0.01)
    tray = TrayIcon()

    async def noop() -> None:
        pass

    monkeypatch.setattr(tray._tray, "start", noop)
    monkeypatch.setattr(tray._tray, "stop", noop)
    async with tray:
        found[0] = "/opt/pimp-gui"
        async with asyncio.timeout(5):
            while not tray._tray.menu[0].enabled:
                await asyncio.sleep(0.01)
    assert tray._check_gui is not None
    await asyncio.sleep(0)
    assert tray._check_gui.cancelled()


def test_stop_server_calls_the_servers_stop(caplog: pytest.LogCaptureFixture) -> None:
    tray = TrayIcon()
    stop_server = tray._tray.menu[1]
    assert stop_server.label == "Stop server"
    # before run_server set it, the click does nothing
    with caplog.at_level(logging.WARNING, logger="pimpmyrice.daemon.tray"):
        stop_server.action()
    assert caplog.messages == ["the daemon is still starting, cannot stop it yet"]

    stops: list[bool] = []
    tray.on_stop = lambda: stops.append(True)
    stop_server.action()
    assert stops == [True]

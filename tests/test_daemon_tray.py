from __future__ import annotations

import asyncio
from threading import Lock
from types import SimpleNamespace
from typing import Any

import pytest
from pimpmyrice.colors import LinkPalette, Palette

from pimpmyrice_daemon import context as context_module
from pimpmyrice_daemon.context import DaemonContext, _ApplyReportingThemeManager
from pimpmyrice_daemon.tray import DEFAULT_COLORS, TrayIcon, logo_colors, render_logo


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
    assert img.getpixel((0, 0))[3] == 0
    # onigiri.svg units map to pixels as (unit - 44 or 45) * 256 / 424
    assert img.getpixel((128, 63)) == (0xE8, 0x9A, 0x40, 255)  # rice at (256, 150)
    assert img.getpixel((128, 30)) == (0x28, 0x1A, 0x0B, 255)  # outline at (256, 95)
    assert img.getpixel((128, 202)) == (0x28, 0x1A, 0x0B, 255)  # nori at (256, 380)
    assert img.getpixel((63, 141)) == (0xFC, 0xC6, 0x6F, 255)  # blush center (148, 278)


def fake_tm(
    theme: str | None, mode: str, modes: dict[str, Any], palettes: dict[str, Palette]
) -> Any:
    themes = {"t": SimpleNamespace(modes=modes)}
    config = SimpleNamespace(theme=theme, mode=mode)
    return SimpleNamespace(themes=themes, config=config, palettes=palettes)


def test_palette_for_picks_like_gen_theme_dict() -> None:
    modes = {
        "dark": SimpleNamespace(palette=DARK),
        "light": SimpleNamespace(palette=LinkPalette(from_global="paper")),
        "broken": SimpleNamespace(palette=LinkPalette(from_global="missing")),
    }

    def palette_for(theme: str | None, mode: str, *args: str | None) -> Palette | None:
        tm = fake_tm(theme, mode, modes, {"paper": PAPER})
        return _ApplyReportingThemeManager.palette_for(tm, *args)

    assert palette_for("t", "dark", None, None, None) is DARK
    assert palette_for("t", "light", None, None, None) is PAPER
    # a mode the theme lacks falls back to its first mode, like apply_theme
    assert palette_for("t", "sepia", None, None, None) is DARK
    assert palette_for(None, "dark", None, None, None) is None
    # explicit arguments win over the config
    assert palette_for(None, "dark", "t", "light", None) is PAPER
    # --palette wins before the mode is looked at, even when the mode's link is broken
    assert palette_for("t", "broken", None, None, "paper") is PAPER


def test_apply_reports_its_palette_only_after_a_full_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tm = _ApplyReportingThemeManager.__new__(_ApplyReportingThemeManager)
    fake = fake_tm(
        "t", "dark", {"dark": SimpleNamespace(palette=DARK)}, {"paper": PAPER}
    )
    # ThemeManager.themes reads and writes store.themes
    tm.store = SimpleNamespace(themes=fake.themes)  # type: ignore[assignment]
    tm.config, tm.palettes = fake.config, fake.palettes
    seen: list[Palette | None] = []
    tm.on_applied = seen.append

    async def fake_apply(
        self: Any, theme_name: str | None = None, *_: Any, **__: Any
    ) -> None:
        if theme_name == "broken":
            raise RuntimeError("every module failed")
        # the watcher swaps in an edited theme while the modules run
        self.themes = {
            "t": SimpleNamespace(modes={"dark": SimpleNamespace(palette=PAPER)})
        }

    monkeypatch.setattr(context_module.ThemeManager, "apply_theme", fake_apply)

    asyncio.run(tm.apply_theme("t", palette_name="paper"))
    tm.themes = fake.themes
    asyncio.run(tm.apply_theme("t", "dark", None))
    asyncio.run(tm.apply_theme(include_modules=["kitty"]))
    with pytest.raises(Exception, match="every module failed"):
        asyncio.run(tm.apply_theme("broken"))
    # the second apply reports the palette its modules got, not the edited one
    assert seen == [PAPER, DARK]


class FakeTray:
    def __init__(self) -> None:
        self.palettes: list[Palette | None] = []

    def set_palette(self, palette: Palette | None) -> None:
        self.palettes.append(palette)


def test_tray_shows_the_last_applied_palette_while_a_theme_is_set() -> None:
    ctx = DaemonContext.__new__(DaemonContext)
    ctx.tm = fake_tm("t", "dark", {"dark": SimpleNamespace(palette=DARK)}, {})
    ctx.tray = FakeTray()  # type: ignore[assignment]
    tray: Any = ctx.tray

    ctx.theme_applied(PAPER)
    assert tray.palettes[-1] is PAPER
    ctx.refresh_tray()
    assert tray.palettes[-1] is PAPER
    # deleting the current theme clears config.theme
    ctx.tm.config.theme = None
    ctx.refresh_tray()
    assert tray.palettes[-1] is None


class FakeIcon:
    def __init__(self) -> None:
        self.visible = False
        self._icon: object = "first image"
        self.published: list[tuple[bool, object]] = []

    @property
    def icon(self) -> object:
        return self._icon

    @icon.setter
    def icon(self, value: object) -> None:
        self._icon = value
        self.published.append((self.visible, value))


def test_setup_shows_an_image_set_while_the_icon_was_hidden() -> None:
    tray = TrayIcon.__new__(TrayIcon)
    tray._lock = Lock()
    tray._colors = DEFAULT_COLORS
    tray._image = render_logo(DEFAULT_COLORS)
    icon = FakeIcon()
    tray._icon = icon  # type: ignore[assignment]

    tray.set_palette(make_palette(("#e89a40", "#281a0b"), ("#fcc66f", "#3d2f1a")))
    hidden_visible, new_image = icon.published[-1]
    assert hidden_visible is False

    tray._setup(icon)
    assert icon.visible is True
    assert icon.published[-1] == (True, new_image)

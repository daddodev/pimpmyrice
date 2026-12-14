from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Callable

import traykit

from pimpmyrice.config_paths import PIMP_CACHE_DIR

if TYPE_CHECKING:
    from PIL import Image

    from pimpmyrice.colors import Color, Palette

log = logging.getLogger(__name__)

GUI_CMD = "pimp-tauri"
# A contract with the app: on every start it writes the absolute path of its
# executable here, so "Open GUI" finds an app that is not on PATH.
GUI_PATH_FILE = PIMP_CACHE_DIR / "gui_path"

MASK_FILE = Path(__file__).parent / "assets" / "tray-mask.png"

# A tray host that never answers would hold up the server behind the tray,
# and `pimp daemon start --detach` gives up after 15 s.
TRAY_START_TIMEOUT = 10.0

# How often the running tray looks for the app again, so that "Open GUI"
# turns on for an app installed or first started after the daemon.
GUI_CHECK_INTERVAL = 5.0

# Rice, ink and blush of the logo where no theme applies. The tray uses them
# until it gets a palette.
DEFAULT_COLORS = {"rice": "#f3e9d2", "ink": "#1b1f23", "blush": "#ff6f7d"}


def find_gui() -> str | None:
    """
    The app's executable: the path the app wrote to `GUI_PATH_FILE`, when
    that file exists, or else `pimp-tauri` on PATH.

    Returns:
        str | None: Its path, or None when neither names one.
    """
    try:
        written = GUI_PATH_FILE.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        written = ""
    if written and Path(written).is_absolute() and Path(written).is_file():
        return written
    return shutil.which(GUI_CMD)


def _luminance(color: Color) -> float:
    """WCAG relative luminance: linearize each sRGB channel, then weight it."""

    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in color.rgb_tuple())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def logo_colors(palette: Palette) -> dict[str, str]:
    """Map a palette to the logo's rice, ink and blush, as in core's brand/README.md.

    Rice and ink are the lighter and darker colors of the primary pair, and the
    blush is the lighter color of the secondary pair. Light and dark modes swap
    the pairs' bg and fg, so the logo keeps its look in both.
    """
    primary = sorted((palette.primary.bg, palette.primary.fg), key=_luminance)
    secondary = max((palette.secondary.bg, palette.secondary.fg), key=_luminance)
    return {"rice": primary[1].hex, "ink": primary[0].hex, "blush": secondary.hex}


def render_logo(colors: dict[str, str]) -> Image.Image:
    """The vector logo at 256 px, recolored. The tray host scales it to its icon size.

    tray-mask.png comes from core's brand/export.py: R is the rice weight, G the
    blush weight over ink, A the coverage.
    """
    from PIL import Image

    with Image.open(MASK_FILE) as mask:
        rice, blush, _, alpha = mask.convert("RGBA").split()
    size = alpha.size
    img = Image.new("RGB", size, colors["ink"])
    img = Image.composite(Image.new("RGB", size, colors["blush"]), img, blush)
    img = Image.composite(Image.new("RGB", size, colors["rice"]), img, rice)
    img.putalpha(alpha)
    return img


class TrayIcon:
    """
    The daemon's tray icon: the logo in the current palette's colors, with
    "Open GUI" and "Stop server".

    Enter it with `async with` on the daemon's event loop. When the machine
    has no tray at all, the daemon runs without one.
    """

    def __init__(self) -> None:
        if not MASK_FILE.exists():
            raise RuntimeError(f"tray icon missing: {MASK_FILE}")

        # set by the server once it runs, so "Stop server" stops the daemon
        # as `POST /v1/shutdown` does
        self.on_stop: Callable[[], None] | None = None
        self._has_gui = find_gui() is not None
        self._check_gui: asyncio.Task[None] | None = None
        self._colors = DEFAULT_COLORS
        self._tray = traykit.Tray(
            "pimpmyrice",
            render_logo(self._colors),
            title="PimpMyRice daemon",
            menu=self._menu(),
        )

    def _menu(self) -> list[traykit.MenuItem]:
        return [
            traykit.MenuItem(
                "Open GUI",
                self._open_gui,
                # a left click opens the menu instead while there is no app
                default=self._has_gui,
                enabled=self._has_gui,
            ),
            traykit.MenuItem("Stop server", self._stop_server),
        ]

    def _open_gui(self) -> None:
        # looked up on each click: the app can have moved since the last check
        exe = find_gui()
        if exe is None:
            log.error(
                'found no app: "%s" names none, and "%s" is not on PATH',
                GUI_PATH_FILE,
                GUI_CMD,
            )
            self.check_gui()
            return
        subprocess.Popen([exe])

    def _stop_server(self) -> None:
        # run_server sets on_stop right after the tray started, so only a
        # click that arrives while the tray starts finds none. No os.kill
        # fallback: on Windows that is TerminateProcess.
        if self.on_stop is None:
            log.warning("the daemon is still starting, cannot stop it yet")
            return
        self.on_stop()

    def check_gui(self) -> None:
        """Turn "Open GUI" on when `find_gui` finds the app, and off when not."""
        has_gui = find_gui() is not None
        if has_gui != self._has_gui:
            self._has_gui = has_gui
            self._tray.menu = self._menu()

    async def _check_gui_forever(self) -> None:
        while True:
            await asyncio.sleep(GUI_CHECK_INTERVAL)
            self.check_gui()

    def set_palette(self, palette: Palette | None) -> None:
        """Recolor the icon from a palette, or back to the default colors for None."""
        colors = DEFAULT_COLORS if palette is None else logo_colors(palette)
        if colors == self._colors:
            return
        self._colors = colors
        self._tray.icon = render_logo(colors)

    async def __aenter__(self) -> None:
        try:
            async with asyncio.timeout(TRAY_START_TIMEOUT):
                await self._tray.start()
            log.debug("the tray icon started")
            self._check_gui = asyncio.create_task(self._check_gui_forever())
        except traykit.TrayUnavailable as exc:
            log.info("running without a tray icon: %s", exc)
        except TimeoutError:
            # traykit cleans up a start that was cancelled
            log.warning(
                "the tray icon did not start in %.0f s, running without it",
                TRAY_START_TIMEOUT,
            )

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._check_gui is not None:
            self._check_gui.cancel()
        await self._tray.stop()

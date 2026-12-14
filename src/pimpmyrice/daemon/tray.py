from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
from importlib.util import find_spec
from pathlib import Path
from threading import Lock, Thread
from typing import TYPE_CHECKING, Any, Callable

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


class _PystrayDockNoiseFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "Failed to dock icon" not in record.getMessage()


class NoopTray:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: Any) -> None:
        return None


class TrayIcon:
    def __init__(self) -> None:
        # set by the server once it runs, so "Stop server" stops the daemon
        # as `POST /v1/shutdown` does
        self.on_stop: Callable[[], None] | None = None
        if os.environ.get("XDG_SESSION_TYPE") == "wayland":
            os.environ.setdefault("PYSTRAY_BACKEND", "appindicator")

        try:
            import pystray
            from pystray import Icon, Menu, MenuItem
        except Exception as exc:  # pragma: no cover
            raise RuntimeError("tray dependencies not installed") from exc

        logging.getLogger("pystray").addFilter(_PystrayDockNoiseFilter())
        logging.getLogger("pystray._xorg").addFilter(_PystrayDockNoiseFilter())

        if os.environ.get("XDG_SESSION_TYPE") == "wayland" and find_spec("gi") is None:
            log.warning(
                "Wayland tray support is limited without GI/AppIndicator; "
                "install system tray libs for reliable tray docking."
            )

        if os.environ.get(
            "XDG_SESSION_TYPE"
        ) == "wayland" and pystray.Icon.__module__.endswith("._xorg"):
            raise RuntimeError(
                "pystray is using Xorg backend on Wayland; AppIndicator backend is required"
            )

        def open_gui() -> None:
            # looked up on each click: the app writes its path when it starts,
            # which can be after the daemon
            exe = find_gui()
            if exe is None:
                log.error(
                    'found no app: "%s" names none, and "%s" is not on PATH',
                    GUI_PATH_FILE,
                    GUI_CMD,
                )
                return
            subprocess.Popen([exe])

        def stop_server() -> None:
            if self.on_stop is not None:
                self.on_stop()
            else:
                # the daemon is still loading, before it handles SIGTERM
                os.kill(os.getpid(), signal.SIGTERM)

        if not MASK_FILE.exists():
            raise RuntimeError(f"tray icon missing: {MASK_FILE}")

        menu = Menu(
            MenuItem("Open GUI", open_gui, default=True),
            MenuItem("Stop server", stop_server),
        )
        # set_palette runs on the event loop and _setup on pystray's thread
        self._lock = Lock()
        self._colors = DEFAULT_COLORS
        self._image = render_logo(self._colors)
        self._icon = Icon(
            name="PimpMyRice daemon",
            title="PimpMyRice daemon",
            icon=self._image,
            menu=menu,
        )
        self._thread = Thread(target=self._icon.run, kwargs={"setup": self._setup})

    def _setup(self, icon: Any) -> None:
        with self._lock:
            icon.visible = True
            # pystray keeps an image set while the icon is hidden without
            # showing it, so show the latest one now
            icon.icon = self._image

    def set_palette(self, palette: Palette | None) -> None:
        """Recolor the icon from a palette, or back to the default colors for None."""
        colors = DEFAULT_COLORS if palette is None else logo_colors(palette)
        with self._lock:
            if colors == self._colors:
                return
            self._colors = colors
            self._image = render_logo(colors)
            self._icon.icon = self._image

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_: Any) -> None:
        self._icon.stop()

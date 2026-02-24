from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
from importlib.util import find_spec
from pathlib import Path
from threading import Thread
from typing import Any

log = logging.getLogger(__name__)

GUI_CMD = "pimp-tauri"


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
        if os.environ.get("XDG_SESSION_TYPE") == "wayland":
            os.environ.setdefault("PYSTRAY_BACKEND", "appindicator")

        try:
            import pystray
            from PIL import Image
            from pystray import Icon, Menu, MenuItem
        except Exception as exc:  # pragma: no cover
            raise RuntimeError("tray dependencies not installed") from exc

        logging.getLogger("pystray").addFilter(_PystrayDockNoiseFilter())
        logging.getLogger("pystray._xorg").addFilter(_PystrayDockNoiseFilter())

        if (
            os.environ.get("XDG_SESSION_TYPE") == "wayland"
            and find_spec("gi") is None
        ):
            log.warning(
                "Wayland tray support is limited without GI/AppIndicator; "
                "install system tray libs for reliable tray docking."
            )

        if (
            os.environ.get("XDG_SESSION_TYPE") == "wayland"
            and pystray.Icon.__module__.endswith("._xorg")
        ):
            raise RuntimeError(
                "pystray is using Xorg backend on Wayland; AppIndicator backend is required"
            )

        exe = shutil.which(GUI_CMD)

        def open_gui() -> None:
            if exe is None:
                log.error('"%s" not found in PATH', GUI_CMD)
                return
            subprocess.Popen([exe])

        def stop_server() -> None:
            os.kill(os.getpid(), signal.SIGTERM)

        assets_dir = Path(__file__).parent / "assets"
        icon_path = assets_dir / "pimp.ico"
        if not icon_path.exists():
            raise RuntimeError(f"tray icon missing: {icon_path}")

        menu = Menu(
            MenuItem("Open GUI", open_gui, default=True, enabled=exe is not None),
            MenuItem("Stop server", stop_server),
        )
        self._icon = Icon(
            name="PimpMyRice daemon",
            title="PimpMyRice daemon",
            icon=Image.open(icon_path),
            menu=menu,
        )
        self._thread = Thread(target=self._icon.run)

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_: Any) -> None:
        self._icon.stop()

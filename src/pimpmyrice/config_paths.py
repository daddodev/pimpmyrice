import os
import sys
from enum import Enum
from pathlib import Path


class Os(str, Enum):
    LINUX = "linux"
    WINDOWS = "windows"
    MAC = "mac"

    def __str__(self) -> str:
        return self.value


APP_NAME = "pimpmyrice"


# --- Home directory (test override) ---
TESTING = bool(os.environ.get("PIMP_TESTING"))
if TESTING:
    HOME_DIR = Path("./tests/files").resolve()
else:
    HOME_DIR = Path.home()


def _os_dir(variable: str, default: Path) -> Path:
    """
    Return the directory an environment variable names, or a default.

    Under PIMP_TESTING the variable is ignored, so every directory stays in
    HOME_DIR and tests never reach a real config on any OS.
    """
    value = None if TESTING else os.environ.get(variable)
    return Path(value) if value else default


# The Linux config folder of 0.4.3, which ignored XDG_CONFIG_HOME. None on
# the other OSes, where 0.4.3 used PIMP_CONFIG_DIR too.
OLD_CONFIG_DIR: Path | None = None

# --- Platform-specific directories ---
# On Windows and macOS the config stays in ~/pimpmyrice, where 0.4.3 kept it
# and where Explorer and Finder show it. Modules still get the OS config
# folder as {{CONFIG_DIR}}.
match sys.platform:
    case "win32":
        CLIENT_OS = Os.WINDOWS

        OS_CONFIG_DIR = _os_dir("APPDATA", HOME_DIR / "AppData" / "Roaming")
        OS_CACHE_DIR = _os_dir("LOCALAPPDATA", HOME_DIR / "AppData" / "Local")

        PIMP_CONFIG_DIR = HOME_DIR / APP_NAME
        PIMP_CACHE_DIR = OS_CACHE_DIR / APP_NAME
        PIMP_RUNTIME_DIR = PIMP_CACHE_DIR

    case "linux":
        CLIENT_OS = Os.LINUX

        OS_CONFIG_DIR = _os_dir("XDG_CONFIG_HOME", HOME_DIR / ".config")
        OS_CACHE_DIR = _os_dir("XDG_CACHE_HOME", HOME_DIR / ".cache")
        OS_RUNTIME_DIR = _os_dir("XDG_RUNTIME_DIR", HOME_DIR / ".local" / "run")

        PIMP_CONFIG_DIR = OS_CONFIG_DIR / APP_NAME
        PIMP_CACHE_DIR = OS_CACHE_DIR / APP_NAME
        PIMP_RUNTIME_DIR = OS_RUNTIME_DIR / APP_NAME
        OLD_CONFIG_DIR = HOME_DIR / ".config" / APP_NAME

    case "darwin":
        CLIENT_OS = Os.MAC

        OS_CONFIG_DIR = HOME_DIR / "Library/Application Support"
        OS_CACHE_DIR = HOME_DIR / "Library/Caches"

        PIMP_CONFIG_DIR = HOME_DIR / APP_NAME
        PIMP_CACHE_DIR = OS_CACHE_DIR / APP_NAME
        PIMP_RUNTIME_DIR = OS_CONFIG_DIR / APP_NAME / "run"

    case _:
        raise RuntimeError(f"Unsupported platform: {sys.platform}")


# --- Files & subdirectories ---

# Config
CONFIG_FILE = PIMP_CONFIG_DIR / "config.yaml"
BASE_STYLE_FILE = PIMP_CONFIG_DIR / "base_style.yaml"
# the theme filters every client of the daemon shares
THEME_FILTERS_FILE = PIMP_CONFIG_DIR / "theme_filters.yaml"

THEMES_DIR = PIMP_CONFIG_DIR / "themes"
STYLES_DIR = PIMP_CONFIG_DIR / "styles"
PALETTES_DIR = PIMP_CONFIG_DIR / "palettes"
PALETTE_GENERATORS_DIR = PIMP_CONFIG_DIR / "palette_generators"
MODULES_DIR = PIMP_CONFIG_DIR / "modules"
JSON_SCHEMA_DIR = PIMP_CONFIG_DIR / ".json_schemas"

# Runtime
CORE_PID_FILE = PIMP_RUNTIME_DIR / "core.pid"
SERVER_PID_FILE = PIMP_RUNTIME_DIR / "server.pid"
# the daemon's host, port, version and start time, while it runs
SERVER_ADDRESS_FILE = PIMP_RUNTIME_DIR / "server.json"
# held while a pimp restarts the daemon to load its own version
DAEMON_RESTART_LOCK = PIMP_RUNTIME_DIR / "restart.lock"

# Cache / logs
TEMP_DOWNLOADS_DIR = PIMP_CACHE_DIR / "downloads"
THUMBNAILS_DIR = PIMP_CACHE_DIR / "thumbnails"
LOGS_DIR = PIMP_CACHE_DIR / "logs"
# the packages modules list in python_dependencies, one directory per set
PYTHON_PACKAGES_DIR = PIMP_CACHE_DIR / "python"
# images and share files the app sends, kept until unused for an hour
UPLOADS_DIR = PIMP_CACHE_DIR / "uploads"
# .zip files the app downloads from the daemon, kept for an hour
ARCHIVES_DIR = PIMP_CACHE_DIR / "archives"
# the token every daemon request carries. Not in the config directory, which
# is often a public dotfiles repository.
DAEMON_TOKEN_FILE = PIMP_CACHE_DIR / "daemon_token"
# the daemon's latest commands, for `GET /v1/activity`
ACTIVITY_FILE = PIMP_CACHE_DIR / "activity.json"
# how each module ended its last run, for `module list`
LAST_RUNS_FILE = PIMP_CACHE_DIR / "last_runs.json"

# Remote repos
REPOS_BASE_ADDR = "https://github.com/pimpmyrice-modules"
REPOS_API_ADDR = "https://api.github.com/orgs/pimpmyrice-modules/repos"

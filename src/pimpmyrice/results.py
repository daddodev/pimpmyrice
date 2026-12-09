"""
What commands return.

Each result is a pydantic model with a `kind` field, so `pimp --json` and the
daemon's event stream can carry it as JSON and read it back.

The results of the app's read commands hold themes, modules and the config
in their JSON form. `pimp` reads every result model when it talks to the
daemon, and importing the models those come from would slow each command.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class ModuleRun(BaseModel):
    """How one module ended an apply."""

    name: str
    status: Literal["finished", "failed", "skipped"]
    elapsed: float
    error: str | None = None


class ApplyResult(BaseModel):
    """A theme applied to the modules."""

    kind: Literal["apply"] = "apply"
    theme: str
    mode: str
    elapsed: float
    modules: list[ModuleRun] = []

    @property
    def failed(self) -> list[ModuleRun]:
        """The modules that failed."""
        return [m for m in self.modules if m.status == "failed"]


class GenResult(BaseModel):
    """Themes generated from images."""

    kind: Literal["gen"] = "gen"
    themes: list[str]
    applied: ApplyResult | None = None


class ExportResult(BaseModel):
    """A theme exported to a directory."""

    kind: Literal["export"] = "export"
    path: str


class ThemeSummary(BaseModel):
    """A theme's name, modes and tags."""

    name: str
    modes: list[str]
    tags: list[str]


class ThemeListResult(BaseModel):
    """Every theme, and which one is applied."""

    kind: Literal["theme_list"] = "theme_list"
    current: str | None
    themes: list[ThemeSummary]


class NameListResult(BaseModel):
    """A list of names: modes, styles, palettes or tags."""

    kind: Literal["names"] = "names"
    # what the names name: "mode", "style", "palette" or "tag"
    of: str
    names: list[str]
    current: str | None = None


class ModuleSummary(BaseModel):
    """A module's state and where it came from."""

    name: str
    enabled: bool
    compatible: bool
    # "official", a repository URL without credentials, or "local"
    origin: str


class ModuleListResult(BaseModel):
    """Every module."""

    kind: Literal["module_list"] = "module_list"
    modules: list[ModuleSummary]


class PaletteColor(BaseModel):
    """A named palette color, such as "primary.bg"."""

    name: str
    hex: str


class ThemeShowResult(BaseModel):
    """What a theme looks like in one mode."""

    kind: Literal["theme_show"] = "theme_show"
    name: str
    mode: str
    modes: list[str]
    tags: list[str]
    wallpaper: str
    palette: list[PaletteColor]
    # global styles the theme and the mode use
    styles: list[str]
    current: bool


class DaemonStatus(BaseModel):
    """Whether the daemon runs, and where."""

    kind: Literal["daemon_status"] = "daemon_status"
    running: bool
    pid: int | None = None
    host: str | None = None
    port: int | None = None
    version: str | None = None
    # seconds since the daemon started
    uptime: float | None = None


class InfoResult(BaseModel):
    """The state of pimp at a glance."""

    kind: Literal["info"] = "info"
    version: str
    theme: str | None
    mode: str
    palette: list[PaletteColor]
    themes: int
    modules: int
    enabled_modules: int
    daemon: DaemonStatus


class ThemesResult(BaseModel):
    """Themes, by name."""

    kind: Literal["themes"] = "themes"
    # each a `theme_utils.Theme` in its JSON form
    themes: dict[str, dict[str, Any]]


class ConfigResult(BaseModel):
    """The config in memory."""

    kind: Literal["config"] = "config"
    # a `config_file.ThemeConfig` in its JSON form
    config: dict[str, Any]


class BaseStyleResult(BaseModel):
    """The base style."""

    kind: Literal["base_style"] = "base_style"
    style: dict[str, Any]


class ModulesResult(BaseModel):
    """Modules, by name."""

    kind: Literal["modules"] = "modules"
    # each a `module_utils.Module` in its JSON form, with `enabled`
    modules: dict[str, dict[str, Any]]


class GuiConfigResult(BaseModel):
    """The app's settings and colors, as the pimp-gui module wrote them."""

    kind: Literal["gui_config"] = "gui_config"
    config: dict[str, Any]


Result = Annotated[
    ApplyResult
    | GenResult
    | ExportResult
    | ThemeListResult
    | NameListResult
    | ModuleListResult
    | ThemeShowResult
    | DaemonStatus
    | InfoResult
    | ThemesResult
    | ConfigResult
    | BaseStyleResult
    | ModulesResult
    | GuiConfigResult,
    Field(discriminator="kind"),
]

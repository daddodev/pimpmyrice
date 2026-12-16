"""
What commands return.

Each result is a pydantic model with a `kind` field, so `pimp --json` and the
daemon's event stream can carry it as JSON and read it back.

The results of the app's read commands hold themes, modules and the config
in their JSON form. `pimp` reads every result model when it talks to the
daemon, and importing the models those come from would slow each command.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, Field

from pimpmyrice.theme_filters import ThemeFilter

if TYPE_CHECKING:
    from pydantic import GetJsonSchemaHandler
    from pydantic.json_schema import JsonSchemaValue
    from pydantic_core import CoreSchema


@dataclass(frozen=True)
class _JsonOf:
    """
    Marks a dict that holds a model in its JSON form. Only the JSON Schema
    imports the model, to describe the dict.
    """

    module: str
    model: str

    def __get_pydantic_json_schema__(
        self, _: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        model: type[BaseModel] = getattr(import_module(self.module), self.model)
        return handler(model.__pydantic_core_schema__)


ThemeJson = Annotated[dict[str, Any], _JsonOf("pimpmyrice.theme_utils", "Theme")]
ModuleJson = Annotated[dict[str, Any], _JsonOf("pimpmyrice.module_utils", "Module")]
ConfigJson = Annotated[dict[str, Any], _JsonOf("pimpmyrice.config_file", "ThemeConfig")]
ThemeFileJson = Annotated[
    dict[str, Any], _JsonOf("pimpmyrice.theme_utils", "ThemeFile")
]
PaletteJson = Annotated[dict[str, Any], _JsonOf("pimpmyrice.colors", "Palette")]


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
    """A module's state, where it came from, and how its last run ended."""

    name: str
    enabled: bool
    compatible: bool
    # "official", a repository URL without credentials, or "local"
    origin: str
    scripts: list[str] = []
    # its last run, in an apply, a preview or an install; None before that
    last_run: ModuleRun | None = None


class ModuleListResult(BaseModel):
    """Every module."""

    kind: Literal["module_list"] = "module_list"
    modules: list[ModuleSummary]


class OfficialModule(BaseModel):
    """A module of the official GitHub organization."""

    name: str
    description: str
    # the OSes it runs on, "linux", "mac" or "windows", from its repository's
    # topics; empty when it has none
    os: list[str] = []


class OfficialModulesResult(BaseModel):
    """The official modules, which `module install NAME` installs."""

    kind: Literal["official_modules"] = "official_modules"
    modules: list[OfficialModule]


class ModuleFileResult(BaseModel):
    """A module's folder, module.yaml and templates, as text."""

    kind: Literal["module_file"] = "module_file"
    name: str
    path: str
    manifest: str
    # each text file under templates/, by its path in that folder
    templates: dict[str, str]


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
    # whether it starts at login: `pimp daemon enable`, or a package's unit
    login: bool = False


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
    # the folder that holds config.yaml, themes and modules
    config_dir: str


class ThemesResult(BaseModel):
    """Themes, by name."""

    kind: Literal["themes"] = "themes"
    themes: dict[str, ThemeJson]


class ConfigResult(BaseModel):
    """The config in memory."""

    kind: Literal["config"] = "config"
    config: ConfigJson


class BaseStyleResult(BaseModel):
    """The base style."""

    kind: Literal["base_style"] = "base_style"
    style: dict[str, Any]


class ModulesResult(BaseModel):
    """Modules, by name."""

    kind: Literal["modules"] = "modules"
    modules: dict[str, ModuleJson]


class ThemeDictResult(BaseModel):
    """
    The theme_dict of a theme in one mode, in JSON form: colors as hex, or
    hexa when translucent, paths as strings.
    """

    kind: Literal["theme_dict"] = "theme_dict"
    theme: str
    mode: str
    theme_dict: dict[str, Any]


class ThemeFiltersResult(BaseModel):
    """The saved theme filters, and the one the app selects first."""

    kind: Literal["theme_filters"] = "theme_filters"
    filters: list[ThemeFilter]
    default: str | None


class ThemeFileResult(BaseModel):
    """
    A theme's theme.yaml content, as `theme update` and `theme preview` take
    it. A wallpaper outside the theme's folder has an absolute path.
    """

    kind: Literal["theme_file"] = "theme_file"
    name: str
    file: ThemeFileJson
    # theme.yaml's mtime on disk in milliseconds, read before the content,
    # which `theme update` can check
    last_modified: float
    # theme.yaml's text, comments included, when it reads as `file`
    text: str | None = None


class ThemeUpdateResult(BaseModel):
    """A theme saved from theme.yaml content, and its apply when asked."""

    kind: Literal["theme_update"] = "theme_update"
    # the name it was saved under
    name: str
    applied: ApplyResult | None = None


class ThemeImportResult(BaseModel):
    """A theme added from a share file."""

    kind: Literal["theme_import"] = "theme_import"
    # the name it was saved under
    name: str


class StylesResult(BaseModel):
    """Global styles, by name."""

    kind: Literal["styles"] = "styles"
    styles: dict[str, dict[str, Any]]


class PalettesResult(BaseModel):
    """
    Palettes by name: global ones, or one from each palette generator that
    succeeded.
    """

    kind: Literal["palettes"] = "palettes"
    palettes: dict[str, PaletteJson]


class PaletteResult(BaseModel):
    """A palette."""

    kind: Literal["palette"] = "palette"
    palette: PaletteJson


class SchemaResult(BaseModel):
    """The JSON Schema editors validate a file with."""

    kind: Literal["schema"] = "schema"
    name: str
    json_schema: dict[str, Any]


class ArchiveResult(BaseModel):
    """A .zip to download from `GET /v1/archives/{id}`, for an hour."""

    kind: Literal["archive"] = "archive"
    id: str
    # the name to save it under
    filename: str


# a type statement, so schemas/api-v1.json names the union
type Result = Annotated[
    ApplyResult
    | GenResult
    | ExportResult
    | ThemeListResult
    | NameListResult
    | ModuleListResult
    | OfficialModulesResult
    | ModuleFileResult
    | ThemeShowResult
    | DaemonStatus
    | InfoResult
    | ThemesResult
    | ConfigResult
    | BaseStyleResult
    | ModulesResult
    | ThemeDictResult
    | ThemeFiltersResult
    | ThemeFileResult
    | ThemeUpdateResult
    | ThemeImportResult
    | StylesResult
    | PalettesResult
    | PaletteResult
    | SchemaResult
    | ArchiveResult,
    Field(discriminator="kind"),
]

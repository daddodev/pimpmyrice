"""
One model per command that runs on a ThemeManager.

`pimp` turns argv into one of these, and `execute` runs it, in the CLI
process or in the daemon, which receives it as JSON. The `command` field
names the command and tells the models apart.

Commands without a `pimp` subcommand serve the app. A command gets one only
when someone wants it in a terminal.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from pimpmyrice.results import PaletteJson, ThemeFileJson
from pimpmyrice.theme_filters import ThemeFilter

# How the daemon queues a command:
# - "read" changes nothing and skips the queue.
# - "write" waits for the commands before it.
# - "full_apply", `theme set` or `random` for every module, waits too, and
#   replaces a full apply or refresh that waits: the newer one applies what
#   the user asked last.
# - "refresh", a bare `refresh`, waits too, and is dropped while a full apply
#   or refresh waits, which applies the current files anyway.
# - "preview", `theme preview`, waits too, and replaces a preview that
#   waits. A full apply or refresh replaces a waiting preview: it would run
#   after it and cover the whole desktop.
# `mode set`, `mode toggle`, a refresh with options and applies limited to
# some modules are writes: a newer apply does not do what they would have
# done.
CommandKind = Literal["read", "write", "full_apply", "refresh", "preview"]


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @property
    def kind(self) -> CommandKind:
        """How the daemon queues the command."""
        return "write"


class _Read(_Command):
    @property
    def kind(self) -> CommandKind:
        return "read"


class ApplyOptions(_Command):
    """What every apply takes, besides the theme."""

    mode: str | None = None
    palette: str | None = None
    styles: list[str] = []
    modules: list[str] = []
    exclude_modules: list[str] = []
    print_theme_dict: bool = False


class _Apply(ApplyOptions):
    @property
    def kind(self) -> CommandKind:
        return "write" if self.modules or self.exclude_modules else "full_apply"


class ThemeSet(_Apply):
    command: Literal["theme set"] = "theme set"
    theme: str


class Random(_Apply):
    command: Literal["random"] = "random"
    name: str | None = None
    tags: list[str] = []
    exclude_tags: list[str] = []


class Refresh(_Apply):
    command: Literal["refresh"] = "refresh"

    @property
    def kind(self) -> CommandKind:
        return "refresh" if self == Refresh() else "write"


class ThemeExport(ApplyOptions):
    command: Literal["theme export"] = "theme export"
    theme: str
    out_dir: str


class Gen(_Command):
    command: Literal["gen"] = "gen"
    images: list[str]
    name: str | None = None
    tags: list[str] = []
    apply: bool = False


class ThemeRename(_Command):
    command: Literal["theme rename"] = "theme rename"
    theme: str
    new_name: str


class ThemeDelete(_Command):
    command: Literal["theme delete"] = "theme delete"
    theme: str


class ThemeList(_Read):
    command: Literal["theme list"] = "theme list"


class ThemeRegen(_Command):
    command: Literal["theme regen"] = "theme regen"
    themes: list[str] = []


class ThemeRewrite(_Command):
    command: Literal["theme rewrite"] = "theme rewrite"
    themes: list[str] = []
    name: str | None = None


class ThemeShow(_Read):
    command: Literal["theme show"] = "theme show"
    theme: str | None = None
    mode: str | None = None


class ThemeDict(_Read):
    """
    The theme_dict an apply of a theme in a mode hands to the modules, with
    the remembered overrides for the current theme, or with unsaved content
    for an editor.
    """

    command: Literal["theme dict"] = "theme dict"
    theme: str | None = None
    mode: str | None = None
    # theme.yaml content to read instead of the saved theme's
    file: ThemeFileJson | None = None
    # a base style to read instead of the saved one
    base_style: dict[str, Any] | None = None
    # global styles by name, which replace the saved ones and merge last
    styles: dict[str, dict[str, Any]] = {}


class ModeSet(_Command):
    command: Literal["mode set"] = "mode set"
    mode: str


class ModeToggle(_Command):
    command: Literal["mode toggle"] = "mode toggle"


class ModeList(_Read):
    command: Literal["mode list"] = "mode list"


class StyleList(_Read):
    command: Literal["style list"] = "style list"


class PaletteList(_Read):
    command: Literal["palette list"] = "palette list"


class StyleGet(_Read):
    command: Literal["style get"] = "style get"
    # every global style when empty
    names: list[str] = []


class StyleSet(_Command):
    """
    Write a global style, new or over the old one, and apply the current
    theme when it links the style.
    """

    command: Literal["style set"] = "style set"
    name: str
    style: dict[str, Any]
    # False refuses to write over a style that exists
    replace: bool = True


class StyleDelete(_Command):
    """
    Delete a global style that no theme links, or with `unlink`, give each
    theme that links it a copy of its keys first.
    """

    command: Literal["style delete"] = "style delete"
    name: str
    unlink: bool = False


class PaletteGet(_Read):
    command: Literal["palette get"] = "palette get"
    # every global palette when empty
    names: list[str] = []


class PaletteSet(_Command):
    """
    Write a global palette, new or over the old one, and apply the current
    theme when it links the palette.
    """

    command: Literal["palette set"] = "palette set"
    name: str
    palette: PaletteJson
    # False refuses to write over a palette that exists
    replace: bool = True


class PaletteDelete(_Command):
    """
    Delete a global palette that no theme links, or with `unlink`, give each
    mode that links it a copy of its colors first.
    """

    command: Literal["palette delete"] = "palette delete"
    name: str
    unlink: bool = False


class TagsAdd(_Command):
    command: Literal["tags add"] = "tags add"
    themes: list[str]
    tags: list[str]


class TagsRemove(_Command):
    command: Literal["tags remove"] = "tags remove"
    # every theme when empty
    themes: list[str] = []
    tags: list[str]


class TagsList(_Read):
    command: Literal["tags list"] = "tags list"


class ModuleInstall(_Command):
    command: Literal["module install"] = "module install"
    sources: list[str]


class ModuleClone(_Command):
    command: Literal["module clone"] = "module clone"
    sources: list[str]
    out: str | None = None


class ModuleInit(_Command):
    command: Literal["module init"] = "module init"
    module: str


class ModuleScript(_Command):
    command: Literal["module script"] = "module script"
    module: str
    script: str
    args: list[str] = []


class ModuleCreate(_Command):
    command: Literal["module create"] = "module create"
    module: str


class ModuleDelete(_Command):
    command: Literal["module delete"] = "module delete"
    modules: list[str]


class ModuleEnable(_Command):
    command: Literal["module enable"] = "module enable"
    modules: list[str]


class ModuleDisable(_Command):
    command: Literal["module disable"] = "module disable"
    modules: list[str]


class ModuleList(_Read):
    command: Literal["module list"] = "module list"


class ModuleUpdate(_Command):
    """
    Pull a module cloned from git, and apply the current theme to it when
    it is enabled.
    """

    command: Literal["module update"] = "module update"
    module: str


class ModuleFileGet(_Read):
    """A module's folder, module.yaml and templates, as text."""

    command: Literal["module file"] = "module file"
    module: str


class ModuleOfficial(_Read):
    """The official modules, from the GitHub organization that holds them."""

    command: Literal["module official"] = "module official"


class ModuleRewrite(_Command):
    command: Literal["module rewrite"] = "module rewrite"
    modules: list[str] = []
    name: str | None = None


class Info(_Read):
    command: Literal["info"] = "info"


class ThemeGet(_Read):
    command: Literal["theme get"] = "theme get"
    # every theme when empty
    names: list[str] = []


class ThemeStyleSet(_Command):
    """Replace a theme's style, and apply it when it is the current theme."""

    command: Literal["theme style set"] = "theme style set"
    theme: str
    style: dict[str, Any]


class ConfigGet(_Read):
    command: Literal["config get"] = "config get"


class BaseStyleGet(_Read):
    command: Literal["base style get"] = "base style get"


class BaseStyleSet(_Command):
    """Replace the base style, and apply the current theme."""

    command: Literal["base style set"] = "base style set"
    style: dict[str, Any]


class ModuleGet(_Read):
    command: Literal["module get"] = "module get"
    # every module when empty
    names: list[str] = []


class FiltersGet(_Read):
    command: Literal["filters get"] = "filters get"


class FiltersSet(_Command):
    """Replace every saved theme filter."""

    command: Literal["filters set"] = "filters set"
    filters: list[ThemeFilter] = []
    default: str | None = None


class ThemeFileGet(_Read):
    """A theme's theme.yaml content, which the app's editor starts from."""

    command: Literal["theme file"] = "theme file"
    theme: str


class ThemeUpdate(_Command):
    """
    Replace a theme with theme.yaml content, and rename and apply it when
    asked. Relative wallpaper paths name files in the theme's folder, and
    an image elsewhere is copied in.
    """

    command: Literal["theme update"] = "theme update"
    theme: str
    file: ThemeFileJson
    new_name: str | None = None
    # the `last_modified` of `theme file` the edit started from: the update
    # fails when the theme changed since
    last_modified: float | None = None
    # theme.yaml as typed, written instead of the dump when it reads as the
    # saved content, so its comments stay
    text: str | None = None
    apply: bool = False
    # the mode to apply, the config's by default
    mode: str | None = None


class ThemePreview(_Command):
    """
    Apply unsaved theme.yaml content of a theme to the modules, without
    saving it or changing the current theme in the config. Applying the
    current theme again, as `refresh` does, ends the preview.
    """

    command: Literal["theme preview"] = "theme preview"
    theme: str
    file: ThemeFileJson
    mode: str | None = None

    @property
    def kind(self) -> CommandKind:
        return "preview"


class PaletteGenerate(_Read):
    """
    Run every palette generator on a theme's wallpaper, the mode's own when
    it has one, or on `image`, without saving anything.
    """

    command: Literal["palette generate"] = "palette generate"
    theme: str
    mode: str | None = None
    # an image to read instead, such as a draft's wallpaper: a path relative
    # to the theme's folder, an absolute one, or `upload:<id>`
    image: str | None = None


class PaletteAdjust(_Read):
    """Shift every color of a palette (`colors.adjust_palette`)."""

    command: Literal["palette adjust"] = "palette adjust"
    palette: PaletteJson
    hue: float = Field(default=0, ge=-180, le=180)
    saturation: float = Field(default=0, ge=-100, le=100)
    lightness: float = Field(default=0, ge=-100, le=100)
    contrast: float = Field(default=0, ge=-100, le=100)


class SchemaGet(_Read):
    """
    The JSON Schema of theme.yaml, or of a style, with the base style's
    keys, the installed modules and the known tags and fonts.
    """

    command: Literal["schema get"] = "schema get"
    name: Literal["theme", "style"]


class ThemeShare(_Read):
    """Pack a theme's theme.yaml and wallpapers into a .zip to share."""

    command: Literal["theme share"] = "theme share"
    theme: str


class ThemeImport(_Command):
    """
    Add the theme of a share file, with the global styles and palettes it
    links, under free names.
    """

    command: Literal["theme import"] = "theme import"
    # the .zip `theme share` builds: a path, or `upload:<id>`
    archive: str


class ThemeExportZip(ApplyOptions):
    """Export a theme as `theme export` does, packed into a .zip."""

    command: Literal["theme export zip"] = "theme export zip"
    theme: str


# a type statement, so schemas/api-v1.json names the union
type Command = Annotated[
    ThemeSet
    | Random
    | Refresh
    | ThemeExport
    | Gen
    | ThemeRename
    | ThemeDelete
    | ThemeList
    | ThemeRegen
    | ThemeRewrite
    | ThemeShow
    | ThemeDict
    | ModeSet
    | ModeToggle
    | ModeList
    | StyleList
    | PaletteList
    | StyleGet
    | StyleSet
    | StyleDelete
    | PaletteGet
    | PaletteSet
    | PaletteDelete
    | TagsAdd
    | TagsRemove
    | TagsList
    | ModuleInstall
    | ModuleClone
    | ModuleInit
    | ModuleScript
    | ModuleCreate
    | ModuleDelete
    | ModuleEnable
    | ModuleDisable
    | ModuleList
    | ModuleOfficial
    | ModuleUpdate
    | ModuleFileGet
    | ModuleRewrite
    | Info
    | ThemeGet
    | ThemeStyleSet
    | ConfigGet
    | BaseStyleGet
    | BaseStyleSet
    | ModuleGet
    | FiltersGet
    | FiltersSet
    | ThemeFileGet
    | ThemeUpdate
    | ThemePreview
    | PaletteGenerate
    | PaletteAdjust
    | SchemaGet
    | ThemeShare
    | ThemeImport
    | ThemeExportZip,
    Field(discriminator="command"),
]

command_adapter: TypeAdapter[Command] = TypeAdapter(Command)

"""
One model per command that runs on a ThemeManager.

`pimp` turns argv into one of these, and `execute` runs it, in the CLI
process or in the daemon, which receives it as JSON. The `command` field
names the command and tells the models apart.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ApplyOptions(_Command):
    """What every apply takes, besides the theme."""

    mode: str | None = None
    palette: str | None = None
    styles: list[str] = []
    modules: list[str] = []
    exclude_modules: list[str] = []
    print_theme_dict: bool = False


class ThemeSet(ApplyOptions):
    command: Literal["theme set"] = "theme set"
    theme: str


class Random(ApplyOptions):
    command: Literal["random"] = "random"
    name: str | None = None
    tags: list[str] = []
    exclude_tags: list[str] = []


class Refresh(ApplyOptions):
    command: Literal["refresh"] = "refresh"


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


class ThemeList(_Command):
    command: Literal["theme list"] = "theme list"


class ThemeRegen(_Command):
    command: Literal["theme regen"] = "theme regen"
    themes: list[str] = []


class ThemeRewrite(_Command):
    command: Literal["theme rewrite"] = "theme rewrite"
    themes: list[str] = []
    name: str | None = None


class ThemeShow(_Command):
    command: Literal["theme show"] = "theme show"
    theme: str | None = None
    mode: str | None = None


class ModeSet(_Command):
    command: Literal["mode set"] = "mode set"
    mode: str


class ModeToggle(_Command):
    command: Literal["mode toggle"] = "mode toggle"


class ModeList(_Command):
    command: Literal["mode list"] = "mode list"


class StyleList(_Command):
    command: Literal["style list"] = "style list"


class PaletteList(_Command):
    command: Literal["palette list"] = "palette list"


class TagsAdd(_Command):
    command: Literal["tags add"] = "tags add"
    themes: list[str]
    tags: list[str]


class TagsRemove(_Command):
    command: Literal["tags remove"] = "tags remove"
    # every theme when empty
    themes: list[str] = []
    tags: list[str]


class TagsList(_Command):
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


class ModuleList(_Command):
    command: Literal["module list"] = "module list"


class ModuleRewrite(_Command):
    command: Literal["module rewrite"] = "module rewrite"
    modules: list[str] = []
    name: str | None = None


class Info(_Command):
    command: Literal["info"] = "info"


Command = Annotated[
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
    | ModeSet
    | ModeToggle
    | ModeList
    | StyleList
    | PaletteList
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
    | ModuleRewrite
    | Info,
    Field(discriminator="command"),
]

command_adapter: TypeAdapter[Command] = TypeAdapter(Command)

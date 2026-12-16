"""
The changes `ThemeManager`, `ModuleManager` and `ConfigFile` make to memory
and disk.

Each reports its changes to a `ChangeSink` given at construction, which drops
them by default, so `pimp` without a daemon pays nothing. Changes carry
names, not content: a client reads what it needs with a read command.
"""

from __future__ import annotations

from typing import Annotated, Callable, Literal

from pydantic import BaseModel, Field

from pimpmyrice.colors import Palette


class Applied(BaseModel):
    """A theme applied to the modules, with the palette they got."""

    type: Literal["applied"] = "applied"
    theme: str
    mode: str
    palette: Palette
    # the modules the apply was limited to and the ones it left out; both
    # empty for every enabled module
    modules: list[str] = []
    exclude_modules: list[str] = []


class Previewed(BaseModel):
    """
    An unsaved theme applied to the modules to preview an edit. The config
    still names the current theme, and nothing was saved, so a client that
    follows the current theme, such as a phone's wallpaper sync, ignores it.
    """

    type: Literal["previewed"] = "previewed"
    # the saved theme the edit started from
    theme: str
    mode: str
    palette: Palette


class ConfigChanged(BaseModel):
    """
    The config in memory changed: the current theme or mode, or the disabled
    modules, which decide each module's `enabled`.
    """

    type: Literal["config_changed"] = "config_changed"


class ThemeSaved(BaseModel):
    """A theme was created or changed. A rename reports the old name deleted."""

    type: Literal["theme_saved"] = "theme_saved"
    name: str


class ThemeDeleted(BaseModel):
    """A theme is gone."""

    type: Literal["theme_deleted"] = "theme_deleted"
    name: str


class ModuleSaved(BaseModel):
    """A module was added, or its manifest or templates changed."""

    type: Literal["module_saved"] = "module_saved"
    name: str


class ModuleDeleted(BaseModel):
    """A module is gone."""

    type: Literal["module_deleted"] = "module_deleted"
    name: str


class BaseStyleChanged(BaseModel):
    """The base style changed."""

    type: Literal["base_style_changed"] = "base_style_changed"


class StylesChanged(BaseModel):
    """A global style was added, changed or removed."""

    type: Literal["styles_changed"] = "styles_changed"


class PalettesChanged(BaseModel):
    """A global palette was added, changed or removed."""

    type: Literal["palettes_changed"] = "palettes_changed"


class ThemeFiltersChanged(BaseModel):
    """The saved theme filters changed."""

    type: Literal["theme_filters_changed"] = "theme_filters_changed"


# a type statement, so schemas/api-v1.json names the union
type Change = Annotated[
    Applied
    | Previewed
    | ConfigChanged
    | ThemeSaved
    | ThemeDeleted
    | ModuleSaved
    | ModuleDeleted
    | BaseStyleChanged
    | StylesChanged
    | PalettesChanged
    | ThemeFiltersChanged,
    Field(discriminator="type"),
]

# called on the thread that made the change, right after it
ChangeSink = Callable[[Change], None]


def no_changes(_: Change) -> None:
    """A sink that drops every change."""

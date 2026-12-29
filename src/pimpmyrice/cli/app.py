"""
The `pimp` command line: argv to a command, nothing more.

Each command function returns what to run (typed `object`, because cyclopts
evaluates the annotations at import, before the lazy imports): a model from
`pimpmyrice.commands`, which the dispatcher runs on a ThemeManager, or a
local action from `pimpmyrice.cli.local`. `pimpmyrice.cli.run` runs it and
renders the result.

The shell runs `pimp __complete` for values that need a completer, so this
module imports only cyclopts and `completion_data` at the top. Every other
import happens inside a function.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from cyclopts import App, Group, Parameter
from cyclopts.completion._engine import CompletionContext

from pimpmyrice import completion_data as data

Shell = Literal["bash", "zsh", "fish"]
# the `kind` of the results that hold what a command such as `style set` reads,
# and the key they hold it under
JSON_RESULTS = (
    ("styles", "styles"),
    ("palettes", "palettes"),
    ("base_style", "style"),
    ("theme_file", "file"),
    ("theme_filters", "filters"),
)
Candidates = list[tuple[str, str]]


# --- completers ---


def _marked(names: list[str], current: str | None) -> Candidates:
    return [(name, "current" if name == current else "") for name in names]


def _raw(ctx: CompletionContext, name: str) -> str | None:
    argument = ctx.get(name)
    return argument.raw if argument is not None else None


def complete_theme(_: CompletionContext) -> Candidates:
    return _marked(data.themes(), data.current_theme())


def complete_more_themes(ctx: CompletionContext) -> Candidates:
    """Themes not typed yet for this argument."""
    typed = {token.value for token in ctx.argument.tokens}
    return [c for c in complete_theme(ctx) if c[0] not in typed]


def complete_mode(ctx: CompletionContext) -> Candidates:
    """The modes of the theme typed before, or of the applied theme."""
    config = data.config()
    theme = _raw(ctx, "theme") or config.get("theme")
    current = config.get("mode") if theme == config.get("theme") else None
    return _marked(data.modes(theme if isinstance(theme, str) else None), current)


def complete_current_mode(_: CompletionContext) -> Candidates:
    config = data.config()
    mode = config.get("mode")
    return _marked(data.modes(None), mode if isinstance(mode, str) else None)


def complete_module(_: CompletionContext) -> list[str]:
    return data.modules()


def complete_more_modules(ctx: CompletionContext) -> list[str]:
    """Modules not typed yet for this argument."""
    typed = {token.value for token in ctx.argument.tokens}
    return [name for name in data.modules() if name not in typed]


def complete_enabled_module(_: CompletionContext) -> list[str]:
    disabled = data.disabled_modules()
    return [name for name in data.modules() if name not in disabled]


def complete_disabled_module(_: CompletionContext) -> list[str]:
    disabled = data.disabled_modules()
    return [name for name in data.modules() if name in disabled]


def complete_script(ctx: CompletionContext) -> list[str]:
    module = _raw(ctx, "module")
    return data.scripts(module) if module else []


def complete_style(_: CompletionContext) -> list[str]:
    return data.styles()


def complete_palette(_: CompletionContext) -> list[str]:
    return data.palettes()


def complete_tag(_: CompletionContext) -> list[str]:
    return data.tags()


# --- parameter types ---

GLOBAL = Group("Global options", sort_key=100)

ThemeName = Annotated[str, Parameter(completer=complete_theme)]
ThemeNames = Annotated[list[str], Parameter(completer=complete_more_themes)]
ModeName = Annotated[str, Parameter(completer=complete_mode)]
ModuleName = Annotated[str, Parameter(completer=complete_module)]
ModuleNames = Annotated[list[str], Parameter(completer=complete_more_modules)]

MODE_OPTION = Parameter(completer=complete_mode, help="Mode to apply.")
PALETTE_OPTION = Parameter(
    completer=complete_palette, help="Global palette to use instead of the mode's."
)
STYLE_OPTION = Parameter(
    name="--style",
    completer=complete_style,
    help="Global style to merge over the theme's. Repeat for more.",
)
MODULE_OPTION = Parameter(
    name="--module",
    completer=complete_module,
    help="Run only this module. Repeat for more.",
)
EXCLUDE_MODULE_OPTION = Parameter(
    name="--exclude-module",
    completer=complete_module,
    help="Skip this module. Repeat for more.",
)
TAG_OPTION = Parameter(
    name="--tag", completer=complete_tag, help="A tag. Repeat for more."
)
EXCLUDE_TAG_OPTION = Parameter(
    name="--exclude-tag",
    completer=complete_tag,
    help="Skip themes with this tag. Repeat for more.",
)
PRINT_OPTION = Parameter(help="Log the theme_dict the modules get.")
IMAGE_ARGUMENTS = Parameter(help="Image files or http(s) URLs.")


def _content_file(_type: object, value: str | Path) -> None:
    if str(value).startswith("-") and str(value) != "-":
        raise ValueError(f"unknown option {value}")


# a lone - is stdin, not an option
CONTENT_FILE = Parameter(allow_leading_hyphen=True, validator=_content_file)
UNLINK_OPTION = Parameter(
    help="First give each theme that links it a copy, instead of refusing."
)


def _version() -> str:
    from importlib.metadata import version

    return version("pimpmyrice")


app = App(
    name="pimp",
    help="""The overkill theme manager.

A theme holds a wallpaper, tags and modes, and each mode has a palette.
Applying a theme renders it into the config of every enabled module.

Results go to stdout and logs to stderr. Add --json to any command to get
its result as JSON. See https://pimpmyrice.vercel.app/docs for more.""",
    version=_version,
    help_format="plaintext",
    default_parameter=Parameter(negative=(), show_default=False),
    exit_on_error=False,
    print_error=False,
    result_action="return_value",
)

theme_app = App(
    name="theme",
    help="Apply, generate and manage themes.\n\nFor example: pimp theme set nord",
)
mode_app = App(
    name="mode",
    help="Switch the mode of the current theme.\n\nFor example: pimp mode toggle",
)
style_app = App(
    name="style",
    help="List and edit global styles.\n\nFor example: pimp style list",
)
palette_app = App(
    name="palette",
    help="List and edit global palettes.\n\nFor example: pimp palette list",
)
tags_app = App(
    name="tags",
    help="Tag themes.\n\nFor example: pimp tags add nord --tag dark",
)
module_app = App(
    name="module",
    help="Install and manage modules.\n\nFor example: pimp module install kitty",
)
filters_app = App(
    name="filters",
    help="Read and replace the saved theme filters.\n\nFor example: pimp filters get",
)
daemon_app = App(
    name="daemon",
    help="Start, stop, inspect and pair the daemon, and start it at login.\n\n"
    "For example: pimp daemon start --detach",
)
completions_app = App(
    name="completions",
    help="Shell completion scripts.\n\nFor example: pimp completions install",
)

for sub_app in (
    theme_app,
    mode_app,
    style_app,
    palette_app,
    tags_app,
    module_app,
    filters_app,
    daemon_app,
    completions_app,
):
    app.command(sub_app)


def _read_content(file: str | Path) -> dict[str, Any]:
    """The mapping in a YAML or JSON file, or on stdin for "-"."""
    import json
    import sys

    import yaml

    from pimpmyrice.files import YAML_LOADER, same_data

    stdin = str(file) == "-"
    where = "stdin" if stdin else f'"{file}"'
    data = sys.stdin.buffer.read() if stdin else Path(file).read_bytes()
    try:
        # YAML 1.1 would read a JSON number such as 1e-3 as text
        content = json.loads(data)
    except ValueError:
        content = yaml.load(data, Loader=YAML_LOADER)
    # also when it is empty, as after a failed command in a pipe
    if not isinstance(content, dict):
        raise Exception(f"no YAML or JSON mapping in {where}")

    # a style takes any key, so it would save the envelope as the style
    error = content.get("error")
    failed = isinstance(error, dict) and error.keys() == {"message"}
    if (failed and content.keys() <= {"error", "result"}) or any(
        content.get("kind") == kind and key in content for kind, key in JSON_RESULTS
    ):
        raise Exception(f"{where} holds the output of --json: get it without --json")

    try:
        # the daemon gets it as JSON
        sent = json.loads(json.dumps(content, allow_nan=False))
    except (TypeError, ValueError):
        sent = None
    if not same_data(sent, content):
        raise Exception(
            f"{where} has something JSON cannot hold, such as a date, .inf or a "
            "number as a key: put it in quotes"
        )
    return content


# --- theme ---


@theme_app.command(name="set")
def theme_set(
    theme: ThemeName,
    mode: ModeName | None = None,
    /,
    *,
    palette: Annotated[str | None, PALETTE_OPTION] = None,
    styles: Annotated[list[str] | None, STYLE_OPTION] = None,
    modules: Annotated[list[str] | None, MODULE_OPTION] = None,
    exclude_modules: Annotated[list[str] | None, EXCLUDE_MODULE_OPTION] = None,
    print_theme_dict: Annotated[bool, PRINT_OPTION] = False,
) -> object:
    """Apply a theme.

    Applies THEME to every enabled module, in MODE or in the current mode.

    For example:

        pimp theme set nord
        pimp theme set nord light
        pimp theme set nord --module kitty --module waybar

    Parameters
    ----------
    theme
        Theme to apply.
    mode
        Mode to apply. Defaults to the current mode.
    """
    from pimpmyrice import commands as c

    return c.ThemeSet(
        theme=theme,
        mode=mode,
        palette=palette,
        styles=styles or [],
        modules=modules or [],
        exclude_modules=exclude_modules or [],
        print_theme_dict=print_theme_dict,
    )


@theme_app.command(name="show")
def theme_show(
    theme: ThemeName | None = None, mode: ModeName | None = None, /
) -> object:
    """Show a theme's wallpaper, palette, tags, modes and styles.

    Draws the wallpaper with the kitty graphics protocol or sixel when the
    terminal supports one, and with half blocks otherwise.

    For example:

        pimp theme show
        pimp theme show nord light --no-image

    Parameters
    ----------
    theme
        Theme to show. Defaults to the current theme.
    mode
        Mode to show. Defaults to the current mode.
    """
    from pimpmyrice import commands as c

    return c.ThemeShow(theme=theme, mode=mode)


@theme_app.command(name="list")
def theme_list() -> object:
    """List the themes with their modes and tags.

    Prints one name per line when stdout is not a terminal.

    For example:

        pimp theme list
        pimp theme list | fzf --preview 'pimp theme show {}'
    """
    from pimpmyrice import commands as c

    return c.ThemeList()


@theme_app.command(name="rename")
def theme_rename(theme: ThemeName, new_name: str, /) -> object:
    """Rename a theme.

    For example:

        pimp theme rename nord nord-frost

    Parameters
    ----------
    theme
        Theme to rename.
    new_name
        New name.
    """
    from pimpmyrice import commands as c

    return c.ThemeRename(theme=theme, new_name=new_name)


@theme_app.command(name="delete")
def theme_delete(theme: ThemeName, /) -> object:
    """Delete a theme and its wallpapers.

    Asks first in a terminal. Without a terminal, needs --yes.

    For example:

        pimp theme delete nord
        pimp theme delete nord --yes

    Parameters
    ----------
    theme
        Theme to delete.
    """
    from pimpmyrice import commands as c

    return c.ThemeDelete(theme=theme)


@theme_app.command(name="edit")
def theme_edit(theme: ThemeName | None = None, /) -> object:
    """Open a theme's theme.yaml in $EDITOR.

    For example:

        pimp theme edit
        pimp theme edit nord

    Parameters
    ----------
    theme
        Theme to edit. Defaults to the current theme.
    """
    from pimpmyrice.cli import local

    return local.Edit(kind="theme", name=theme)


@theme_app.command(name="get")
def theme_get(theme: ThemeName, /) -> object:
    """Print a theme's theme.yaml content, which theme replace reads.

    Leaves out the comments. theme replace keeps those in theme.yaml.

    For example:

        pimp theme get nord
        pimp theme get nord > nord.yaml

    Parameters
    ----------
    theme
        Theme to print.
    """
    from pimpmyrice import commands as c

    return c.ThemeFileGet(theme=theme)


@theme_app.command(name="replace")
def theme_replace(
    theme: ThemeName,
    file: Annotated[str | Path, CONTENT_FILE],
    /,
    *,
    apply: Annotated[bool, Parameter(help="Apply the theme once saved.")] = False,
) -> object:
    """Replace all of a theme's theme.yaml content.

    What the file leaves out is gone from the theme. Relative wallpaper paths
    name files in the theme's folder, and an image elsewhere is copied in.

    Asks first in a terminal. Without a terminal, needs --yes.

    For example:

        pimp theme replace nord nord.yaml
        pimp theme replace nord - --yes --apply < nord.yaml

    Parameters
    ----------
    theme
        Theme to replace.
    file
        YAML or JSON file with its content, or - for stdin.
    """
    from pimpmyrice import commands as c

    return c.ThemeUpdate(theme=theme, file=_read_content(file), apply=apply)


@theme_app.command(name="regen")
def theme_regen(themes: ThemeNames | None = None, /) -> object:
    """Generate the palettes of themes again from their wallpapers.

    For example:

        pimp theme regen nord gruvbox

    Parameters
    ----------
    themes
        Themes to regenerate. Defaults to every theme.
    """
    from pimpmyrice import commands as c

    return c.ThemeRegen(themes=themes or [])


@theme_app.command(name="rewrite")
def theme_rewrite(
    themes: ThemeNames | None = None,
    /,
    *,
    name: Annotated[
        str | None, Parameter(help="Only themes whose name contains this.")
    ] = None,
) -> object:
    """Save themes again in the current file format.

    For example:

        pimp theme rewrite --name nord

    Parameters
    ----------
    themes
        Themes to rewrite. Defaults to every theme.
    """
    from pimpmyrice import commands as c

    return c.ThemeRewrite(themes=themes or [], name=name)


@theme_app.command(name="export")
def theme_export(
    theme: ThemeName,
    out_dir: str | Path,
    /,
    *,
    mode: Annotated[str | None, MODE_OPTION] = None,
    palette: Annotated[str | None, PALETTE_OPTION] = None,
    styles: Annotated[list[str] | None, STYLE_OPTION] = None,
    modules: Annotated[list[str] | None, MODULE_OPTION] = None,
    exclude_modules: Annotated[list[str] | None, EXCLUDE_MODULE_OPTION] = None,
    print_theme_dict: Annotated[bool, PRINT_OPTION] = False,
) -> object:
    """Write the files a theme renders into a new folder, without applying it.

    For example:

        pimp theme export nord ~/dotfiles --mode light

    Parameters
    ----------
    theme
        Theme to export.
    out_dir
        Folder to create THEME_MODE in.
    """
    from pimpmyrice import commands as c

    return c.ThemeExport(
        theme=theme,
        out_dir=str(out_dir),
        mode=mode,
        palette=palette,
        styles=styles or [],
        modules=modules or [],
        exclude_modules=exclude_modules or [],
        print_theme_dict=print_theme_dict,
    )


def gen(
    images: Annotated[list[str | Path], IMAGE_ARGUMENTS],
    /,
    *,
    apply: Annotated[bool, Parameter(help="Apply the last generated theme.")] = False,
    name: Annotated[str | None, Parameter(help="Name for the new theme.")] = None,
    tags: Annotated[list[str] | None, TAG_OPTION] = None,
) -> object:
    """Generate themes from images.

    For example:

        pimp gen ~/Pictures/wall.jpg --apply
        pimp gen https://example.com/wall.png --name sunset --tag warm

    Parameters
    ----------
    images
        Image files or http(s) URLs.
    """
    from pimpmyrice import commands as c

    return c.Gen(
        images=[str(image) for image in images],
        apply=apply,
        name=name,
        tags=tags or [],
    )


def random(
    *,
    mode: Annotated[str | None, Parameter(completer=complete_current_mode)] = None,
    name: Annotated[
        str | None, Parameter(help="Only themes whose name contains this.")
    ] = None,
    tags: Annotated[
        list[str] | None,
        Parameter(
            name="--tag",
            completer=complete_tag,
            help="Only themes with this tag. Repeat for more.",
        ),
    ] = None,
    exclude_tags: Annotated[list[str] | None, EXCLUDE_TAG_OPTION] = None,
    palette: Annotated[str | None, PALETTE_OPTION] = None,
    styles: Annotated[list[str] | None, STYLE_OPTION] = None,
    modules: Annotated[list[str] | None, MODULE_OPTION] = None,
    exclude_modules: Annotated[list[str] | None, EXCLUDE_MODULE_OPTION] = None,
    print_theme_dict: Annotated[bool, PRINT_OPTION] = False,
) -> object:
    """Apply a random theme other than the current one.

    For example:

        pimp random
        pimp random --tag dark --exclude-tag minimal

    Parameters
    ----------
    mode
        Mode to apply. Defaults to the current mode.
    """
    from pimpmyrice import commands as c

    return c.Random(
        mode=mode,
        name=name,
        tags=tags or [],
        exclude_tags=exclude_tags or [],
        palette=palette,
        styles=styles or [],
        modules=modules or [],
        exclude_modules=exclude_modules or [],
        print_theme_dict=print_theme_dict,
    )


def refresh(
    *,
    mode: Annotated[str | None, Parameter(completer=complete_current_mode)] = None,
    palette: Annotated[str | None, PALETTE_OPTION] = None,
    styles: Annotated[list[str] | None, STYLE_OPTION] = None,
    modules: Annotated[list[str] | None, MODULE_OPTION] = None,
    exclude_modules: Annotated[list[str] | None, EXCLUDE_MODULE_OPTION] = None,
    print_theme_dict: Annotated[bool, PRINT_OPTION] = False,
) -> object:
    """Apply the current theme again.

    For example:

        pimp refresh
        pimp refresh --module kitty

    Parameters
    ----------
    mode
        Mode to apply. Defaults to the current mode.
    """
    from pimpmyrice import commands as c

    return c.Refresh(
        mode=mode,
        palette=palette,
        styles=styles or [],
        modules=modules or [],
        exclude_modules=exclude_modules or [],
        print_theme_dict=print_theme_dict,
    )


# gen, random and refresh work at the top level and under theme
for command in (gen, random, refresh):
    app.command(command)
    theme_app.command(command)


# --- mode ---


@mode_app.command(name="set")
def mode_set(
    mode: Annotated[str, Parameter(completer=complete_current_mode)], /
) -> object:
    """Apply the current theme in another mode.

    For example:

        pimp mode set light

    Parameters
    ----------
    mode
        Mode to apply.
    """
    from pimpmyrice import commands as c

    return c.ModeSet(mode=mode)


@mode_app.command(name="toggle")
def mode_toggle() -> object:
    """Switch the current theme between dark and light.

    For example:

        pimp mode toggle
    """
    from pimpmyrice import commands as c

    return c.ModeToggle()


@mode_app.command(name="list")
def mode_list() -> object:
    """List the modes of the current theme.

    For example:

        pimp mode list
    """
    from pimpmyrice import commands as c

    return c.ModeList()


# --- style and palette ---


@style_app.command(name="list")
def style_list() -> object:
    """List the global styles.

    For example:

        pimp style list
    """
    from pimpmyrice import commands as c

    return c.StyleList()


@style_app.command(name="edit")
def style_edit(
    style: Annotated[str | None, Parameter(completer=complete_style)] = None, /
) -> object:
    """Open a global style, or the base style, in $EDITOR.

    For example:

        pimp style edit
        pimp style edit rounded

    Parameters
    ----------
    style
        Style to edit. Defaults to the base style.
    """
    from pimpmyrice.cli import local

    return local.Edit(kind="style", name=style)


@style_app.command(name="get")
def style_get(style: Annotated[str, Parameter(completer=complete_style)], /) -> object:
    """Print a global style as YAML, which style set reads.

    For example:

        pimp style get rounded
        pimp style get rounded | pimp style set square -

    Parameters
    ----------
    style
        Style to print.
    """
    from pimpmyrice import commands as c

    return c.StyleGet(names=[style])


@style_app.command(name="set")
def style_set(
    style: Annotated[str, Parameter(completer=complete_style)],
    file: Annotated[str | Path, CONTENT_FILE],
    /,
) -> object:
    """Write a global style, and apply the current theme when it links it.

    Asks before it replaces all of a style that exists. Without a terminal,
    that needs --yes.

    For example:

        pimp style set rounded rounded.yaml
        echo '{"border": {"radius": 10}}' | pimp style set rounded - --yes

    Parameters
    ----------
    style
        Style to write.
    file
        YAML or JSON file with its content, or - for stdin.
    """
    from pimpmyrice import commands as c

    return c.StyleSet(name=style, style=_read_content(file))


@style_app.command(name="get-base")
def style_get_base() -> object:
    """Print the base style as YAML, which style set-base reads.

    For example:

        pimp style get-base > base.yaml
    """
    from pimpmyrice import commands as c

    return c.BaseStyleGet()


@style_app.command(name="set-base")
def style_set_base(file: Annotated[str | Path, CONTENT_FILE], /) -> object:
    """Replace all of the base style, and apply the current theme.

    What the file leaves out is gone from the base style.

    Asks first in a terminal. Without a terminal, needs --yes.

    For example:

        pimp style set-base base.yaml
        pimp style set-base - --yes < base.yaml

    Parameters
    ----------
    file
        YAML or JSON file with its content, or - for stdin.
    """
    from pimpmyrice import commands as c

    return c.BaseStyleSet(style=_read_content(file))


@style_app.command(name="delete")
def style_delete(
    style: Annotated[str, Parameter(completer=complete_style)],
    /,
    *,
    unlink: Annotated[bool, UNLINK_OPTION] = False,
) -> object:
    """Delete a global style that no theme links.

    Asks first in a terminal. Without a terminal, needs --yes.

    For example:

        pimp style delete rounded
        pimp style delete rounded --unlink --yes

    Parameters
    ----------
    style
        Style to delete.
    """
    from pimpmyrice import commands as c

    return c.StyleDelete(name=style, unlink=unlink)


@palette_app.command(name="list")
def palette_list() -> object:
    """List the global palettes.

    For example:

        pimp palette list
    """
    from pimpmyrice import commands as c

    return c.PaletteList()


@palette_app.command(name="edit")
def palette_edit(
    palette: Annotated[str, Parameter(completer=complete_palette)], /
) -> object:
    """Open a global palette in $EDITOR.

    For example:

        pimp palette edit gruvbox

    Parameters
    ----------
    palette
        Palette to edit.
    """
    from pimpmyrice.cli import local

    return local.Edit(kind="palette", name=palette)


@palette_app.command(name="get")
def palette_get(
    palette: Annotated[str, Parameter(completer=complete_palette)], /
) -> object:
    """Print a global palette as YAML, which palette set reads.

    For example:

        pimp palette get nord
        pimp palette get nord | pimp palette set nord-soft -

    Parameters
    ----------
    palette
        Palette to print.
    """
    from pimpmyrice import commands as c

    return c.PaletteGet(names=[palette])


@palette_app.command(name="set")
def palette_set(
    palette: Annotated[str, Parameter(completer=complete_palette)],
    file: Annotated[str | Path, CONTENT_FILE],
    /,
) -> object:
    """Write a global palette, and apply the current theme when it links it.

    It needs every color. Asks before it replaces a palette that exists.
    Without a terminal, that needs --yes.

    For example:

        pimp palette set nord nord.yaml
        pimp palette get gruvbox | pimp palette set my-gruvbox -

    Parameters
    ----------
    palette
        Palette to write.
    file
        YAML or JSON file with its content, or - for stdin.
    """
    from pimpmyrice import commands as c

    return c.PaletteSet(name=palette, palette=_read_content(file))


@palette_app.command(name="delete")
def palette_delete(
    palette: Annotated[str, Parameter(completer=complete_palette)],
    /,
    *,
    unlink: Annotated[bool, UNLINK_OPTION] = False,
) -> object:
    """Delete a global palette that no theme links.

    Asks first in a terminal. Without a terminal, needs --yes.

    For example:

        pimp palette delete nord
        pimp palette delete nord --unlink --yes

    Parameters
    ----------
    palette
        Palette to delete.
    """
    from pimpmyrice import commands as c

    return c.PaletteDelete(name=palette, unlink=unlink)


# --- tags ---


@tags_app.command(name="add")
def tags_add(
    themes: ThemeNames, /, *, tags: Annotated[list[str], TAG_OPTION]
) -> object:
    """Add tags to themes.

    For example:

        pimp tags add nord gruvbox --tag dark --tag cozy

    Parameters
    ----------
    themes
        Themes to tag.
    """
    from pimpmyrice import commands as c

    return c.TagsAdd(themes=themes, tags=tags)


@tags_app.command(name="remove")
def tags_remove(
    themes: ThemeNames | None = None,
    /,
    *,
    tags: Annotated[list[str], TAG_OPTION],
) -> object:
    """Remove tags from themes.

    For example:

        pimp tags remove nord --tag cozy
        pimp tags remove --tag old

    Parameters
    ----------
    themes
        Themes to untag. Defaults to every theme.
    """
    from pimpmyrice import commands as c

    return c.TagsRemove(themes=themes or [], tags=tags)


@tags_app.command(name="list")
def tags_list() -> object:
    """List the tags the themes use.

    For example:

        pimp tags list
    """
    from pimpmyrice import commands as c

    return c.TagsList()


# --- module ---


@module_app.command(name="install")
def module_install(sources: list[str], /) -> object:
    """Install modules and apply the current theme to them.

    A short name installs from the pimpmyrice-modules organization. A module
    from another repository is cloned disabled, for you to review it.

    For example:

        pimp module install kitty waybar
        pimp module install https://github.com/someone/module

    Parameters
    ----------
    sources
        Module names or git URLs.
    """
    from pimpmyrice import commands as c

    return c.ModuleInstall(sources=sources)


@module_app.command(name="clone")
def module_clone(
    sources: list[str],
    /,
    *,
    out: Annotated[
        str | Path | None,
        Parameter(help="Folder to clone into. Defaults to the modules folder."),
    ] = None,
) -> object:
    """Clone modules without running their install actions.

    For example:

        pimp module clone kitty --out ~/src

    Parameters
    ----------
    sources
        Module names or git URLs.
    """
    from pimpmyrice import commands as c

    return c.ModuleClone(sources=sources, out=str(out) if out else None)


@module_app.command(name="init")
def module_init(module: ModuleName, /) -> object:
    """Run a module's install actions.

    For example:

        pimp module init kitty

    Parameters
    ----------
    module
        Module to initialize.
    """
    from pimpmyrice import commands as c

    return c.ModuleInit(module=module)


@module_app.command(name="script")
def module_script(
    module: ModuleName,
    script: Annotated[str, Parameter(completer=complete_script)],
    /,
    *args: Annotated[str, Parameter(allow_leading_hyphen=True)],
) -> object:
    """Run a script a module provides.

    For example:

        pimp module script kitty reload

    Parameters
    ----------
    module
        Module that provides the script.
    script
        Script to run.
    args
        Arguments for the script.
    """
    from pimpmyrice import commands as c

    return c.ModuleScript(module=module, script=script, args=list(args))


@module_app.command(name="create")
def module_create(name: str, /) -> object:
    """Create a disabled module with example actions.

    For example:

        pimp module create mybar

    Parameters
    ----------
    name
        Name of the new module.
    """
    from pimpmyrice import commands as c

    return c.ModuleCreate(module=name)


@module_app.command(name="delete")
def module_delete(modules: ModuleNames, /) -> object:
    """Delete modules.

    Asks first in a terminal. Without a terminal, needs --yes.

    For example:

        pimp module delete kitty --yes

    Parameters
    ----------
    modules
        Modules to delete.
    """
    from pimpmyrice import commands as c

    return c.ModuleDelete(modules=modules)


@module_app.command(name="enable")
def module_enable(
    modules: Annotated[list[str], Parameter(completer=complete_disabled_module)], /
) -> object:
    """Enable modules, so that applying a theme runs them.

    For example:

        pimp module enable kitty waybar

    Parameters
    ----------
    modules
        Modules to enable.
    """
    from pimpmyrice import commands as c

    return c.ModuleEnable(modules=modules)


@module_app.command(name="disable")
def module_disable(
    modules: Annotated[list[str], Parameter(completer=complete_enabled_module)], /
) -> object:
    """Disable modules, so that applying a theme skips them.

    For example:

        pimp module disable dunst

    Parameters
    ----------
    modules
        Modules to disable.
    """
    from pimpmyrice import commands as c

    return c.ModuleDisable(modules=modules)


@module_app.command(name="list")
def module_list() -> object:
    """List the modules, whether each is enabled, and where it came from.

    For example:

        pimp module list
        pimp module list --json
    """
    from pimpmyrice import commands as c

    return c.ModuleList()


@module_app.command(name="edit")
def module_edit(module: ModuleName, /) -> object:
    """Open a module's folder in $EDITOR.

    For example:

        pimp module edit kitty

    Parameters
    ----------
    module
        Module to edit.
    """
    from pimpmyrice.cli import local

    return local.Edit(kind="module", name=module)


@module_app.command(name="rewrite")
def module_rewrite(
    modules: ModuleNames | None = None,
    /,
    *,
    name: Annotated[
        str | None, Parameter(help="Only modules whose name contains this.")
    ] = None,
) -> object:
    """Save modules' module.yaml again in the current format.

    For example:

        pimp module rewrite kitty

    Parameters
    ----------
    modules
        Modules to rewrite. Defaults to every module.
    """
    from pimpmyrice import commands as c

    return c.ModuleRewrite(modules=modules or [], name=name)


# --- filters ---


@filters_app.command(name="get")
def filters_get() -> object:
    """Print the saved theme filters as YAML, which filters set reads.

    For example:

        pimp filters get
    """
    from pimpmyrice import commands as c

    return c.FiltersGet()


@filters_app.command(name="set")
def filters_set(file: Annotated[str | Path, CONTENT_FILE], /) -> object:
    """Replace every saved theme filter.

    A filter the file leaves out is gone.

    Asks first in a terminal. Without a terminal, needs --yes.

    For example:

        pimp filters get > filters.yaml
        pimp filters set filters.yaml

    Parameters
    ----------
    file
        YAML or JSON file with the filters, or - for stdin.
    """
    from pydantic import ValidationError

    from pimpmyrice import commands as c
    from pimpmyrice.utils import validation_message

    content = _read_content(file)
    try:
        return c.FiltersSet.model_validate(content)
    except ValidationError as e:
        raise Exception(f"invalid filters: {validation_message(e)}") from e


# --- info ---


@app.command(name="info")
def info() -> object:
    """Show the current theme and mode, its palette, counts and the daemon.

    For example:

        pimp info
        pimp info --json
    """
    from pimpmyrice import commands as c

    return c.Info()


# --- daemon ---

HOST_OPTION = Parameter(
    help="Address to listen on, instead of daemon.host in config.yaml "
    "(127.0.0.1 by default)."
)


def _port(_type: object, value: int | None) -> None:
    # cyclopts.validators.Number would cost every completion its import
    if value is not None and not 1 <= value <= 65535:
        raise ValueError("Must be between 1 and 65535.")


PORT_OPTION = Parameter(
    help="Port to listen on, instead of daemon.port in config.yaml (5123 by default).",
    validator=_port,
)
NO_TRAY_OPTION = Parameter(help="Run without the tray icon.")
DETACH_OPTION = Parameter(
    help="Run in the background, with the log in the cache folder, logs/daemon.log."
)


@daemon_app.command(name="start")
def daemon_start(
    *,
    host: Annotated[str | None, HOST_OPTION] = None,
    port: Annotated[int | None, PORT_OPTION] = None,
    no_tray: Annotated[bool, NO_TRAY_OPTION] = False,
    detach: Annotated[bool, DETACH_OPTION] = False,
) -> object:
    """Start the daemon, which keeps themes loaded and serves the app.

    Runs in this terminal until stopped, unless --detach. The daemon installs
    with the daemon extra, and takes its address and tray setting from the
    daemon section of config.yaml. Once it runs, pimp sends every command to
    it. When the pimpmyrice systemd user unit is enabled, systemd starts it.

    For example:

        pimp daemon start --detach
        pimp daemon start -v
    """
    from pimpmyrice.cli import local

    return local.Daemon(
        action="start", host=host, port=port, no_tray=no_tray, detach=detach
    )


@daemon_app.command(name="stop")
def daemon_stop() -> object:
    """Stop the daemon. While its systemd unit runs, systemd stops it.

    For example:

        pimp daemon stop
    """
    from pimpmyrice.cli import local

    return local.Daemon(action="stop")


@daemon_app.command(name="restart")
def daemon_restart(
    *,
    host: Annotated[str | None, HOST_OPTION] = None,
    port: Annotated[int | None, PORT_OPTION] = None,
    no_tray: Annotated[bool, NO_TRAY_OPTION] = False,
    detach: Annotated[bool, DETACH_OPTION] = False,
) -> object:
    """Stop the daemon and start it the way start does.

    It then runs the code installed now, with the settings in config.yaml
    read again. pimp also restarts an idle daemon of another version by
    itself before it sends a command.

    For example:

        pimp daemon restart --detach
        pimp daemon restart --port 5001
    """
    from pimpmyrice.cli import local

    return local.Daemon(
        action="restart", host=host, port=port, no_tray=no_tray, detach=detach
    )


@daemon_app.command(name="status")
def daemon_status() -> object:
    """Show whether the daemon runs, with its PID, address, uptime and version.

    For example:

        pimp daemon status --json
    """
    from pimpmyrice.cli import local

    return local.Daemon(action="status")


@daemon_app.command(name="enable")
def daemon_enable() -> object:
    """Start the daemon at login, and now unless it runs.

    On Linux it writes a systemd user unit that runs this pimp, in
    ~/.config/systemd/user, enables it and starts it. A package's unit is
    left to systemctl. On Windows it adds the PimpMyRice value to the Run
    key of the current user, which starts the daemon without a console
    window. On macOS it writes the LaunchAgent
    ~/Library/LaunchAgents/com.pimpmyrice.daemon.plist with this pimp and
    your PATH, and loads it. launchd restarts the daemon if it crashes. The
    daemon takes its settings from config.yaml.

    For example:

        pimp daemon enable
    """
    from pimpmyrice.cli import local

    return local.Daemon(action="enable")


@daemon_app.command(name="disable")
def daemon_disable() -> object:
    """Stop starting the daemon at login, and stop it if it runs.

    It removes the systemd unit, the Run value or the LaunchAgent that
    `pimp daemon enable` wrote.

    For example:

        pimp daemon disable
    """
    from pimpmyrice.cli import local

    return local.Daemon(action="disable")


@daemon_app.command(name="pair")
def daemon_pair(
    *,
    url: Annotated[
        str | None,
        Parameter(
            help="URL the device reaches the daemon at, such as "
            "http://192.168.1.20:5123. Defaults to this machine's address on "
            "the network and the daemon's port."
        ),
    ] = None,
    reset: Annotated[
        bool,
        Parameter(
            help="Replace the token first, which unpairs every device, and "
            "restart the daemon."
        ),
    ] = False,
) -> object:
    """Show the link and QR code that pair the app on a phone with the daemon.

    The link holds the daemon's token. The daemon has to listen on the
    network: set host: 0.0.0.0 under daemon: in config.yaml and restart it.

    For example:

        pimp daemon pair
        pimp daemon pair --reset
    """
    from pimpmyrice.cli import local

    return local.Pair(url=url, reset=reset)


# --- completions ---


@completions_app.command(name="print")
def completions_print(shell: Shell, /) -> object:
    """Print the completion script for a shell.

    For example:

        pimp completions print fish > ~/.config/fish/completions/pimp.fish

    Parameters
    ----------
    shell
        Shell to print the script for.
    """
    from pimpmyrice.cli import local

    return local.Completions(action="print", shell=shell)


@completions_app.command(name="install")
def completions_install(shell: Shell | None = None, /) -> object:
    """Write the completion script where the shell loads it from.

    Edits no rc file: prints the line to add when the shell needs one. Also
    removes the zsh script older versions wrote to the oh-my-zsh cache.

    For example:

        pimp completions install
        pimp completions install fish

    Parameters
    ----------
    shell
        Shell to install for. Defaults to the shell in $SHELL.
    """
    from pimpmyrice.cli import local

    return local.Completions(action="install", shell=shell)


# --- global options ---


@app.meta.default
def launcher(
    *tokens: Annotated[str, Parameter(show=False, allow_leading_hyphen=True)],
    json: Annotated[
        bool, Parameter(group=GLOBAL, help="Print the result as JSON on stdout.")
    ] = False,
    verbose: Annotated[
        bool,
        Parameter(
            name=["--verbose", "-v"], group=GLOBAL, help="Log debug messages too."
        ),
    ] = False,
    no_image: Annotated[
        bool, Parameter(group=GLOBAL, help="Draw no images in the terminal.")
    ] = False,
    yes: Annotated[
        bool,
        Parameter(
            name=["--yes", "-y"], group=GLOBAL, help="Delete or replace without asking."
        ),
    ] = False,
) -> int:
    from rich.console import Console

    from pimpmyrice.cli.render import Output
    from pimpmyrice.cli.run import launch

    output = Output(
        json=json,
        verbose=verbose,
        images=not no_image,
        yes=yes,
        out=Console(),
        err=Console(stderr=True),
    )
    return launch(app, tokens, output)


def main(argv: list[str] | None = None) -> int:
    """
    Run `pimp` with these arguments.

    Args:
        argv (list[str] | None): Arguments after the program name. Defaults
            to `sys.argv[1:]`.

    Returns:
        int: The exit code.
    """
    import sys

    from cyclopts.exceptions import CycloptsError

    args = sys.argv[1:] if argv is None else argv
    try:
        code = app.meta(args)
    except CycloptsError as e:
        from pimpmyrice.cli.run import usage_error

        return usage_error(e, "--json" in args)
    return code if isinstance(code, int) else 0

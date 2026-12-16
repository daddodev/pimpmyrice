from __future__ import annotations

import logging
import string
import unicodedata
from collections import Counter
from copy import deepcopy
from enum import Enum
from pathlib import Path, PurePath
from typing import Annotated, Any, Awaitable, Callable, Mapping

from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError
from jinja2 import nodes as jinja_nodes
from jinja2.exceptions import SecurityError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    validator,
)
from pydantic.json_schema import SkipJsonSchema

from pimpmyrice.colors import Color, LinkPalette, Palette
from pimpmyrice.config_paths import PALETTE_GENERATORS_DIR
from pimpmyrice.exceptions import ReferenceNotFound
from pimpmyrice.files import WINDOWS_RESERVED_NAMES
from pimpmyrice.module_utils import get_func_from_py_file
from pimpmyrice.palette_generators.dark import gen_palette as dark_generator
from pimpmyrice.palette_generators.light import gen_palette as light_generator
from pimpmyrice.template import (
    MAX_TOTAL_RESULT_SIZE,
    KeywordPath,
    check_result,
    keyword_data,
    keyword_references,
    parse_keyword_template,
    process_keyword_template,
)
from pimpmyrice.utils import (
    AttrDict,
    DictOrAttrDict,
    closest_name,
    get_thumbnail,
    not_found,
)

log = logging.getLogger(__name__)


def parse_colors_in_style(style: dict[str, Any]) -> dict[str, Any]:
    """
    Recursively parse color strings to Color objects in a style dictionary.

    Args:
        style (dict[str, Any]): Style dictionary with potential color strings.

    Returns:
        dict[str, Any]: Style dictionary with color strings parsed to Color objects.
    """

    def is_color_string(value: str) -> bool:
        """Check if a string looks like a color."""
        if not isinstance(value, str):
            return False

        value = value.strip()
        if _has_template(value):
            return False
        return (
            value.startswith("#")
            or value.startswith("rgb")
            or value.startswith("hsl")
            or value.startswith("hsv")
        )

    def parse_value(value: Any) -> Any:
        """Parse a single value, converting color strings to Color objects."""
        if isinstance(value, dict):
            return {k: parse_value(v) for k, v in value.items()}
        elif isinstance(value, list):
            return [parse_value(item) for item in value]
        elif is_color_string(value):
            try:
                return Color(value)
            except Exception as e:
                log.warning(f'Failed to parse color "{value}": {e}')
                return value
        else:
            return value

    parsed: dict[str, Any] = parse_value(style)

    return parsed


Style = dict[str, Any]


def dump_style(style: Style) -> dict[str, Any]:
    """
    Return a JSON-safe copy of a style.

    Colors become the strings the pydantic serializer writes: hexa when the
    alpha is below 1, else hex. Paths become strings, and models such as
    `Wallpaper` their JSON form.

    Args:
        style (Style): Style with Color objects.

    Returns:
        dict[str, Any]: Copy with only JSON types.
    """
    dumped: dict[str, Any] = _json_safe(style)
    return dumped


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, Color):
        return Color._serialize(value)
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


PaletteGeneratorType = Callable[[Path], Awaitable[Palette]]


def get_palette_generators() -> dict[str, PaletteGeneratorType]:
    """
    Discover built-in and user-provided palette generators.

    Returns:
        dict[str, PaletteGeneratorType]: Map of generator name to async function.
    """
    generators: dict[str, PaletteGeneratorType] = {
        "dark": dark_generator,
        "light": light_generator,
    }

    for gen_path in PALETTE_GENERATORS_DIR.iterdir():
        if gen_path.is_file() and gen_path.suffix == ".py":
            try:
                gen_fn = get_func_from_py_file(gen_path, "gen_palette")
            except Exception as e:
                log.debug("exception:", exc_info=e)
                log.error(f'error loading palette generator at "{gen_path}": {e}')
                continue

            generators[gen_path.stem] = gen_fn

    return generators


class Mode(BaseModel):
    """Theme mode configuration (palette, wallpaper, and style)."""

    name: SkipJsonSchema[str] = Field(exclude=True)
    palette: LinkPalette | Palette
    wallpaper: Wallpaper | None = None
    style: Style = {}

    @field_serializer("style", when_used="json")
    def _style_to_json(self, style: Style) -> Style:
        return dump_style(style)


class WallpaperMode(str, Enum):
    """Wallpaper fit behavior for the display."""

    FILL = "fill"
    FIT = "fit"

    def __str__(self) -> str:
        """Return string value (for serialization/logging)."""
        return self.value


FocusCoordinate = Annotated[str, Field(pattern=r"^\d+(\.\d+)?(px|%)$")]


class WallpaperFocus(BaseModel):
    """
    Point of the original image to keep in view when cropping.

    Each coordinate needs a unit: "%" of the image size (0-100%) or "px"
    of the original file, not of a resized copy.
    """

    x: FocusCoordinate = "50%"
    y: FocusCoordinate = "50%"

    @field_validator("x", "y")
    @classmethod
    def percent_in_range(cls, value: str) -> str:
        """Reject percentages above 100%."""
        if value.endswith("%") and float(value[:-1]) > 100:
            raise ValueError(f'"{value}" is above 100%')
        return value


class Wallpaper(BaseModel):
    """Wallpaper resource and display mode."""

    path: Path
    mode: WallpaperMode = WallpaperMode.FILL
    focus: WallpaperFocus = WallpaperFocus()

    # a property, not a computed field: computing it writes a thumbnail, so
    # serializing a theme would write one per wallpaper
    @property
    def thumb(self) -> Path:
        """
        Thumbnail path for the wallpaper, for module templates.

        Returns:
            Path: Path to generated thumbnail image.
        """
        return get_thumbnail(self.path)


class Theme(BaseModel):
    """Theme definition: composition of modes, style and metadata."""

    path: Path = Field()
    name: str = Field()
    wallpaper: Wallpaper
    modes: dict[str, Mode] = {}
    style: Style = {}
    tags: set[str] = set()
    last_modified: float = 0

    @field_serializer("style", when_used="json")
    def _style_to_json(self, style: Style) -> Style:
        return dump_style(style)

    @validator("tags", pre=True)
    def coerce_to_set(cls, value: Any) -> Any:  # pylint: disable=no-self-argument
        """Ensure tags are stored as a set when parsing from JSON/YAML."""
        if isinstance(value, list):
            return set(value)
        return value


class ThemeFile(BaseModel):
    """
    The content of a theme.yaml, as `dump_theme` writes it: a `Theme`
    without its name, folder and mtime, with paths relative to the folder.

    Only the JSON Schema uses it, to describe the dicts the app reads with
    `theme file` and sends with `theme update` and `theme preview`.
    `theme_store.theme_from_file` reads such a dict.
    """

    # theme.yaml leaves defaults out, so readers get the schema of what a
    # file may hold, not of what pydantic would dump
    model_config = ConfigDict(json_schema_mode_override="validation")

    wallpaper: Wallpaper
    modes: dict[str, Mode] = {}
    style: Style = {}
    tags: list[str] = []


async def gen_from_img(
    image: Path,
    themes: dict[str, Theme],
    generators: dict[str, PaletteGeneratorType],
    name: str | None = None,
) -> Theme:
    """
    Generate a theme by running all palette generators on an image.

    Args:
        image (Path): Source image path.
        themes (dict[str, Theme]): Existing themes (for name de-duplication).
        generators (dict[str, PaletteGeneratorType]): Palette generator functions.
        name (str | None): Optional theme name override.

    Returns:
        Theme: Newly generated theme with modes and palettes.
    """
    if not image.is_file():
        raise FileNotFoundError(f'image not found at "{image}"')

    theme_modes: dict[str, Mode] = {}
    for gen_name, gen_fn in generators.items():
        try:
            palette = await gen_fn(image)
        except Exception as e:
            log.debug("exception:", exc_info=e)
            log.error(f'error generating palette for "{gen_name}" mode: {e}')
            continue

        mode = Mode(name=gen_name, wallpaper=Wallpaper(path=image), palette=palette)
        theme_modes[gen_name] = mode

    if not theme_modes:
        raise Exception(f'no palette generator succeeded for "{image}"')

    theme_name = valid_theme_name(name or image.stem, themes)
    theme = Theme(
        name=theme_name, path=Path(), wallpaper=Wallpaper(path=image), modes=theme_modes
    )

    return theme


def resolve_refs(data: DictOrAttrDict) -> list[str]:
    """
    Evaluate, in place, every string in the dict tree that holds Jinja2 syntax.

    A value is evaluated once every path its expression reads is resolved,
    including every value inside a referenced dict. Its result is final, even
    if it contains Jinja2 syntax. List items stay as they are.

    Args:
        data (DictOrAttrDict): Data with "{{...}}" references.

    Returns:
        list[str]: "key.path: value" for each value left unresolved, because
        it is part of a cycle or uses an undefined name.
    """
    pending: dict[KeywordPath, tuple[str, jinja_nodes.Template, set[KeywordPath]]]
    pending = {}

    def collect(d: dict[str, Any], prefix: KeywordPath) -> None:
        for key, value in d.items():
            path = (*prefix, key)
            if isinstance(value, dict):
                collect(value, path)
            elif _has_template(value):
                try:
                    ast = parse_keyword_template(value)
                except TemplateSyntaxError as e:
                    raise Exception(
                        f'invalid expression in "{_dotted(path)}: {value}": {e.message}'
                    )
                pending[path] = (value, ast, keyword_references(ast))

    collect(data, ())

    # how many pending values sit at or inside each path
    pending_prefixes = Counter(p[:i] for p in pending for i in range(1, len(p) + 1))

    def waits(ref: KeywordPath, own: KeywordPath) -> bool:
        # A reference waits on a pending value at, inside or above its path,
        # other than the value it belongs to. "font.selected: {{ font[k] }}"
        # reads ("font",) and must not wait on itself. A value that does read
        # itself still sees Undefined there, fails and stays unresolved.
        inside = pending_prefixes[ref] - (own[: len(ref)] == ref)
        return inside > 0 or any(
            ref[:i] in pending and ref[:i] != own for i in range(1, len(ref))
        )

    # built once and updated as each value resolves
    context = _pending_as_undefined(data, pending)
    context_data = keyword_data(context)
    total_size = 0
    failed: set[KeywordPath] = set()
    while True:
        ready = [
            path
            for path, (_, _, refs) in pending.items()
            if path not in failed and not any(waits(r, path) for r in refs)
        ]
        if not ready:
            break

        for path in ready:
            _, ast, _ = pending[path]
            try:
                result = process_keyword_template(ast, context, context_data)
                # the original objects "{{ wallpaper }}" returns count as data
                plain = keyword_data(result)
                total_size += check_result(plain)
                if total_size > MAX_TOTAL_RESULT_SIZE:
                    raise SecurityError("the style values are too large in total")
                result = deepcopy(result)
            except (ReferenceNotFound, UndefinedError):
                failed.add(path)
                continue
            except Exception as e:
                raise Exception(f'error in style key "{_dotted(path)}": {e}') from e

            for tree, value in (
                (data, result),
                (context, result),
                (context_data, plain),
            ):
                for key in path[:-1]:
                    tree = tree[key]
                tree[path[-1]] = value
            del pending[path]
            pending_prefixes.subtract(path[:i] for i in range(1, len(path) + 1))

    return [f"{_dotted(path)}: {value}" for path, (value, _, _) in pending.items()]


def _dotted(path: KeywordPath) -> str:
    return ".".join(str(k) for k in path)


def _has_template(value: Any) -> bool:
    return isinstance(value, str) and ("{{" in value or "{%" in value)


def _pending_as_undefined(
    data: DictOrAttrDict, pending: dict[KeywordPath, Any], prefix: KeywordPath = ()
) -> DictOrAttrDict:
    """
    Copy the dict tree, replacing pending values with StrictUndefined.

    An expression that reads a pending value its references did not reveal
    then fails instead of using the raw template text.
    """
    copy: dict[str, Any] = {}
    for key, value in data.items():
        path = (*prefix, key)
        if path in pending:
            copy[key] = StrictUndefined(hint=f'"{_dotted(path)}" is not resolved')
        elif isinstance(value, dict):
            copy[key] = _pending_as_undefined(value, pending, path)
        else:
            copy[key] = value
    return type(data)(copy)


def style_layers(
    theme: Theme,
    mode_name: str,
    styles: Mapping[str, Style],
    styles_names: list[str] | None = None,
) -> list[Style]:
    """
    The styles `gen_theme_dict` merges over the base style, in order: the
    theme style's `from_global`, the theme style, the mode style's
    `from_global`, the mode style, then each style in `styles_names`.

    Raises:
        Exception: If the mode or a global style is missing.
    """
    if mode_name not in theme.modes:
        raise not_found("mode", mode_name, theme.modes, where=f'theme "{theme.name}"')

    def global_style(name: str) -> Style:
        if name not in styles:
            raise not_found("style", name, styles)
        return styles[name]

    layers: list[Style] = []
    for style in (theme.style, theme.modes[mode_name].style):
        if from_global := style.get("from_global"):
            layers.append(global_style(from_global))
        layers.append({k: v for k, v in style.items() if k != "from_global"})
    for name in styles_names or []:
        layers.append(global_style(name))
    return layers


def gen_theme_dict(
    theme: Theme,
    mode_name: str,
    base_style: Style,
    styles: Mapping[str, Style],
    palettes: Mapping[str, Palette],
    palette_name: str | None = None,
    styles_names: list[str] | None = None,
) -> AttrDict:
    """
    Build the theme_dict that modules get.

    It starts from the palette, `theme_name`, `wallpaper` and `mode`. Merged
    over it in order: the base style, the theme style's `from_global`, the
    theme style, the mode style's `from_global`, the mode style, then each
    style in `styles_names`. References between keys resolve last.

    Args:
        theme (Theme): Theme to apply.
        mode_name (str): A mode of `theme`, as `resolve_mode_name` returns it.
        base_style (Style): The base style.
        styles (Mapping[str, Style]): Global styles, by name.
        palettes (Mapping[str, Palette]): Global palettes, by name.
        palette_name (str | None): Global palette to use instead of the
            mode's. Defaults to None.
        styles_names (list[str] | None): Global styles to merge last.

    Returns:
        AttrDict: Theme data including palette, wallpaper, mode, and styles.

    Raises:
        Exception: If the mode, a global style or a global palette is
            missing, or a reference does not resolve.
    """
    layers = style_layers(theme, mode_name, styles, styles_names)

    palette = resolve_palette(theme, mode_name, palettes, palette_name)

    theme = deepcopy(theme)
    layers = deepcopy(layers)
    palette = palette.model_copy()
    base_style = deepcopy(base_style)

    theme_dict = AttrDict(palette.model_dump())

    theme_dict["theme_name"] = theme.name
    theme_dict["wallpaper"] = theme.modes[mode_name].wallpaper
    theme_dict["mode"] = mode_name

    theme_dict += base_style

    for layer in layers:
        theme_dict += layer

    pending = resolve_refs(theme_dict)
    if pending:
        p_string = ", ".join(f'"{p}"' for p in pending)
        raise Exception(f"keyword reference for {p_string} not found")

    # style keywords holding a wallpaper dict (e.g. wallpaper_portrait) become
    # Wallpaper objects, with paths relative to the theme directory
    for key, value in list(theme_dict.items()):
        if key.startswith("wallpaper_") and isinstance(value, dict) and "path" in value:
            path = Path(value["path"]).expanduser()
            if not path.is_absolute():
                path = theme.path / path
            theme_dict[key] = Wallpaper(**{**dict(value), "path": path})

    return theme_dict


def resolve_palette(
    theme: Theme,
    mode_name: str,
    palettes: Mapping[str, Palette],
    palette_name: str | None = None,
) -> Palette:
    """
    Return the palette an apply uses: the global palette `palette_name`, or
    the mode's own, following a link to a global palette.

    Args:
        theme (Theme): Theme to apply.
        mode_name (str): A mode of `theme`, as `resolve_mode_name` returns it.
        palettes (Mapping[str, Palette]): Global palettes, by name.
        palette_name (str | None): Global palette to use instead of the
            mode's. Defaults to None.

    Returns:
        Palette: The palette.

    Raises:
        Exception: If the named or linked global palette is missing.
    """
    if palette_name:
        if palette_name not in palettes:
            raise not_found("palette", palette_name, palettes)
        return palettes[palette_name]
    palette = theme.modes[mode_name].palette
    if isinstance(palette, LinkPalette):
        if palette.from_global not in palettes:
            raise not_found("palette", palette.from_global, palettes)
        return palettes[palette.from_global]
    return palette


def resolve_mode_name(theme: Theme, mode_name: str, warn: bool = True) -> str:
    """
    Return the mode to apply: `mode_name`, or the theme's first mode.

    Args:
        theme (Theme): Theme to look in.
        mode_name (str): Requested mode.
        warn (bool): Log a warning when falling back. Defaults to True.

    Returns:
        str: A mode present in the theme.
    """
    if mode_name in theme.modes:
        return mode_name
    if not theme.modes:
        raise Exception(f'theme "{theme.name}" has no modes')
    new_mode = next(iter(theme.modes))
    if not warn:
        return new_mode
    hint = ""
    if suggestion := closest_name(mode_name, theme.modes):
        hint = f' (did you mean "{suggestion}"?)'
    log.warning(
        f'theme "{theme.name}" has no "{mode_name}" mode{hint}, applying "{new_mode}"'
    )
    return new_mode


def valid_theme_name(name: str, themes: dict[str, Theme]) -> str:
    """
    Sanitize and de-duplicate a string for use as a theme name.

    Args:
        name (str): Desired theme name.
        themes (dict[str, Theme]): Existing themes to avoid collisions.

    Returns:
        str: Safe, unique theme name.
    """
    whitelist = "-_.() %s%s" % (string.ascii_letters, string.digits)
    char_limit = 30
    cleaned_filename = (
        unicodedata.normalize("NFKD", name).encode("ASCII", "ignore").decode()
    )
    cleaned_filename = "".join(c for c in cleaned_filename if c in whitelist)
    name = cleaned_filename[:char_limit].replace(" ", "_").lower().strip()
    # Windows reserves these names before the first dot, whatever follows
    if name.split(".")[0].upper() in WINDOWS_RESERVED_NAMES:
        name = f"_{name}"[:char_limit]
    # Windows drops trailing dots and spaces, so "a." would name the same
    # directory as "a"
    name = name.rstrip(". ")
    if not name:
        name = "theme"

    tries = 1
    n = name
    while n in themes:
        tries += 1
        suffix = f"_{tries}"
        n = f"{name[: char_limit - len(suffix)]}{suffix}"
    return n

from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import Iterator
from copy import deepcopy
from typing import TYPE_CHECKING, Any, TypeGuard

from pydantic import BaseModel, create_model

from pimpmyrice.config_paths import CLIENT_OS, JSON_SCHEMA_DIR, PIMP_CACHE_DIR, Os
from pimpmyrice.files import save_json, write_atomic
from pimpmyrice.module_utils import Module
from pimpmyrice.theme_utils import Theme

if TYPE_CHECKING:
    from pimpmyrice.theme import ThemeManager

log = logging.getLogger(__name__)


def create_dynamic_model(name: str, source: dict[str, Any]) -> BaseModel:
    """
    Create a Pydantic model from a nested dict of example values.

    Args:
        name (str): Base model name.
        source (dict[str, Any]): Example data used to define fields.

    Returns:
        BaseModel: Generated model class instance.
    """
    fields: dict[str, Any] = {}
    for key, value in source.items():
        if isinstance(value, dict):
            nested_model = create_dynamic_model(f"{name}_{key}", value)
            fields[key] = (nested_model, {})
        else:
            fields[key] = (type(value), value)

    model: BaseModel = create_model(name, **fields)

    return model


def schema_nodes(node: Any) -> Iterator[dict[str, Any]]:
    """
    Every object in a JSON Schema, depth first.

    Args:
        node (Any): A schema, or any value inside one.

    Returns:
        Iterator[dict[str, Any]]: The objects.
    """
    if isinstance(node, list):
        for item in node:
            yield from schema_nodes(item)
    elif isinstance(node, dict):
        yield node
        for value in node.values():
            yield from schema_nodes(value)


def _union_models(
    union: dict[str, Any], definitions: dict[str, Any]
) -> Iterator[dict[str, Any]]:
    """The models of a tagged union, through the unions it holds."""
    for choice in union["oneOf"]:
        model = definitions[choice["$ref"].removeprefix("#/$defs/")]
        if "oneOf" in model:
            yield from _union_models(model, definitions)
        else:
            yield model


def require_tags(schema: dict[str, Any]) -> None:
    """
    Mark the tag of each tagged union as required in its models.

    A model gives its tag a default, as `ShellAction().action` and
    `ThemeSet().command` do, so pydantic leaves it out of `required`. A
    file or request still needs it: pydantic picks the model by it.

    Args:
        schema (dict[str, Any]): A schema with its `$defs`, changed in place.

    Returns:
        None
    """
    definitions = schema.get("$defs", {})
    for node in schema_nodes(schema):
        if "oneOf" in node and "discriminator" in node:
            tag = node["discriminator"]["propertyName"]
            for model in _union_models(node, definitions):
                required = {tag, *model.get("required", [])}
                model["required"] = [k for k in model["properties"] if k in required]


FONTS_CACHE_FILE = PIMP_CACHE_DIR / "fonts.json"
FONTS_CACHE_MAX_AGE = 24 * 60 * 60


def _is_str_list(value: Any) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def get_fonts() -> tuple[list[str], list[str]]:
    """
    Return installed font families and monospaced families.

    The lists are cached in PIMP_CACHE_DIR for a day.

    Returns:
        tuple[list[str], list[str]]: (all families, monospace families).
    """
    try:
        if time.time() - FONTS_CACHE_FILE.stat().st_mtime < FONTS_CACHE_MAX_AGE:
            cached = json.loads(FONTS_CACHE_FILE.read_text(encoding="utf-8"))
            all_cached = cached["all"]
            mono_cached = cached["mono"]
            if _is_str_list(all_cached) and _is_str_list(mono_cached):
                return all_cached, mono_cached
    except (OSError, ValueError, KeyError, TypeError):
        pass

    all_families, mono_families = list_fonts()
    if all_families:
        try:
            FONTS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(
                FONTS_CACHE_FILE,
                json.dumps({"all": all_families, "mono": mono_families}),
            )
        except Exception as e:  # write_atomic raises Exception on a symlink loop
            log.debug(f"failed to cache fonts: {e!r}")
    return all_families, mono_families


def list_fonts() -> tuple[list[str], list[str]]:
    """
    Enumerate installed font families and monospaced families.

    Returns:
        tuple[list[str], list[str]]: (all families, monospace families).
    """
    all_families: set[str] = set()
    mono_families: set[str] = set()

    try:
        if CLIENT_OS == Os.WINDOWS:
            ps_script = (
                "$ErrorActionPreference='SilentlyContinue';"
                "$f=(New-Object System.Drawing.Text.InstalledFontCollection).Families;"
                "$f | ForEach-Object { $_.Name } | Sort-Object -Unique"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                check=False,
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0 or not proc.stdout:
                raise Exception("PowerShell font enumeration failed")

            for name in proc.stdout.splitlines():
                name = name.strip()
                if not name:
                    continue
                all_families.add(name)
                lowered = name.lower()
                if any(
                    tok in lowered for tok in ["mono", "code", "console", "courier"]
                ):
                    mono_families.add(name)
        else:
            proc = subprocess.run(
                ["fc-list", "-f", "%{family}\t%{spacing}\n"],
                check=False,
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0 or not proc.stdout:
                raise Exception("fc-list not available or failed")

            for line in proc.stdout.splitlines():
                if not line.strip():
                    continue
                # family part can be comma-separated aliases
                try:
                    family_part, spacing_part = line.split("\t", 1)
                except ValueError:
                    family_part, spacing_part = line, "0"
                families = [f.strip() for f in family_part.split(",") if f.strip()]
                try:
                    spacing_val = int(str(spacing_part).strip())
                except ValueError:
                    spacing_val = 0
                for fam in families:
                    all_families.add(fam)
                    if spacing_val >= 100:
                        mono_families.add(fam)
    except Exception as e:
        log.debug(f"Font enumeration failed with error: {e!r}")

    log.debug(f"found {len(all_families)} fonts")
    return list(all_families), list(mono_families)


def style_json_schema(tm: ThemeManager) -> dict[str, Any]:
    """
    The JSON Schema of a style: the base style's keys, each optional, plus
    an entry per installed module under `modules_styles` when the base style
    has that dict.

    Args:
        tm (ThemeManager): Theme manager with the base style and modules.

    Returns:
        dict[str, Any]: The schema.
    """
    base_style = deepcopy(tm.base_style)

    modules_styles = base_style.get("modules_styles")
    if isinstance(modules_styles, dict):
        for module in tm.mm.modules:
            modules_styles.setdefault(module, {})

    style_model = create_dynamic_model("Style", base_style)
    style_schema = style_model.model_json_schema()
    style_schema["required"] = []
    return style_schema


def theme_json_schema(tm: ThemeManager) -> dict[str, Any]:
    """
    The JSON Schema of theme.yaml: the `Theme` model with the style schema,
    the known tags and, when the base style has `font.normal` or
    `font.mono`, the installed font families.

    Args:
        tm (ThemeManager): Theme manager to gather tags and module styles.

    Returns:
        dict[str, Any]: The schema.
    """
    style_schema = style_json_schema(tm)
    theme_schema = Theme.model_json_schema()

    tags_schema = {
        "default": [],
        "items": {
            "anyOf": [
                {"type": "string"},
                {
                    "const": "",
                    "enum": list(tm.tags),
                    "type": "string",
                },
            ]
        },
        "title": "Tags",
        "type": "array",
        "uniqueItems": True,
    }

    theme_schema["properties"]["tags"] = tags_schema

    theme_schema["$defs"] = {**theme_schema["$defs"], **style_schema.pop("$defs", {})}
    theme_schema["$defs"]["Style"] = style_schema

    theme_schema["$defs"]["Mode"]["properties"]["style"] = {"$ref": "#/$defs/Style"}

    theme_schema["properties"]["style"] = {"$ref": "#/$defs/Style"}

    # font.normal and font.mono are present only if the base style has them
    font_defs = {
        "Style_font_normal": "Normal font",
        "Style_font_mono": "Mono font",
    }
    if any(name in theme_schema["$defs"] for name in font_defs):
        sans_fonts, mono_fonts = get_fonts()
        fonts = {"Style_font_normal": sans_fonts, "Style_font_mono": mono_fonts}
        for def_name, title in font_defs.items():
            font_def = theme_schema["$defs"].get(def_name)
            if font_def is None:
                continue
            font_def.setdefault("properties", {})["family"] = {
                "anyOf": [
                    {"type": "string"},
                    {"const": "", "enum": fonts[def_name], "type": "string"},
                ],
                "title": title,
                "default": "",
            }

    # the folder gives these, and theme.yaml never holds them
    for key in ("name", "path", "last_modified"):
        theme_schema["properties"].pop(key)
    theme_schema["required"].remove("name")
    theme_schema["required"].remove("path")
    return theme_schema


def generate_theme_json_schema(tm: ThemeManager) -> None:
    """
    Generate and save the JSON Schema for Theme files.

    Args:
        tm (ThemeManager): Theme manager to gather tags and module styles.

    Returns:
        None
    """
    theme_schema = theme_json_schema(tm)
    schema_path = JSON_SCHEMA_DIR / "theme.json"
    save_json(schema_path, theme_schema)

    log.debug(f'theme schema saved to "{schema_path}"')


def generate_module_json_schema() -> None:
    """
    Generate and save the JSON Schema for Module files.

    Returns:
        None
    """
    module_schema = Module.model_json_schema()
    require_tags(module_schema)

    schema_path = JSON_SCHEMA_DIR / "module.json"
    save_json(schema_path, module_schema)

    log.debug(f'module schema saved to "{schema_path}"')

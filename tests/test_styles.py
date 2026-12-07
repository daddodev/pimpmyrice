import json
import os
from pathlib import Path, PurePath
from typing import Any

import jinja2

# Keep every pimpmyrice path in tests/files: XDG variables take precedence
# over PIMP_TESTING, and XDG_RUNTIME_DIR would reach a running daemon.
# pimpmyrice reads them once, on import; the XDG config and cache variables
# come back afterwards so git keeps its own config.
_xdg = {
    k: os.environ.pop(k)
    for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME")
    if k in os.environ
}
os.environ["PIMP_TESTING"] = "True"
os.environ["XDG_RUNTIME_DIR"] = str(Path("./tests/files/.run").resolve())
from pimpmyrice.colors import Color
from pimpmyrice.parsers import parse_theme
from pimpmyrice.template import keyword_references, parse_keyword_template
from pimpmyrice.theme_utils import dump_style, resolve_refs

os.environ.update(_xdg)


def test_from_global_that_looks_like_a_color_stays_a_string(tmp_path: Path) -> None:
    theme_dir = tmp_path / "theme"
    theme_dir.mkdir()
    theme = {
        "wallpaper": "wall.png",
        "style": {"from_global": "#abc", "accent": "#ff0000"},
        "modes": {
            "dark": {
                "palette": {"from_global": "base"},
                "style": {"from_global": "rgb(1, 2, 3)", "accent": "#00ff00"},
            }
        },
    }
    (theme_dir / "theme.json").write_text(json.dumps(theme))

    parsed = parse_theme(theme_dir)

    assert parsed.style["from_global"] == "#abc"
    assert parsed.modes["dark"].style["from_global"] == "rgb(1, 2, 3)"
    assert isinstance(parsed.style["accent"], Color)
    assert isinstance(parsed.modes["dark"].style["accent"], Color)


def test_method_call_references_its_object() -> None:
    ast = parse_keyword_template("{{ group.items() | list }}")
    assert keyword_references(ast) == {("group",)}

    ast = parse_keyword_template("{{ group.get(key.name) }}")
    assert keyword_references(ast) == {("group",), ("key", "name")}


def test_method_call_waits_for_values_inside_its_object() -> None:
    summary = "{{ group.items() | list }}"
    before: dict[str, Any] = {
        "summary": summary,
        "group": {"leaf": "{{ base }}"},
        "base": "dark",
    }
    after: dict[str, Any] = {
        "group": {"leaf": "{{ base }}"},
        "base": "dark",
        "summary": summary,
    }

    assert resolve_refs(before) == []
    assert resolve_refs(after) == []
    assert before["summary"] == after["summary"] == [("leaf", "dark")]


def test_value_does_not_wait_on_itself() -> None:
    data: dict[str, Any] = {
        "choice": "normal",
        "font": {"normal": {"size": 11}, "selected": "{{ font[choice].size }}"},
    }
    assert resolve_refs(data) == []
    assert data["font"]["selected"] == 11

    data = {
        "field": "title",
        "panel": {"title": "Welcome", "selected": "{{ panel[field] }}"},
    }
    assert resolve_refs(data) == []
    assert data["panel"]["selected"] == "Welcome"


def test_value_that_reads_itself_stays_unresolved() -> None:
    assert resolve_refs({"a": "{{ a }}"}) == ["a: {{ a }}"]

    data: dict[str, Any] = {
        "choice": "selected",
        "font": {"normal": {"size": 11}, "selected": "{{ font[choice].size }}"},
    }
    assert resolve_refs(data) == ["font.selected: {{ font[choice].size }}"]


def test_dump_style_converts_paths() -> None:
    style = {"image": PurePath("/a/b.png"), "list": [Path("c.png")]}

    dumped = dump_style(style)

    assert dumped == {"image": "/a/b.png", "list": ["c.png"]}
    json.dumps(dumped)


def test_bracket_method_call_references_its_object() -> None:
    ast = parse_keyword_template('{{ group["items"]() | list }}')
    assert keyword_references(ast) == {("group",)}

    ast = parse_keyword_template("{{ group[name]() }}")
    assert keyword_references(ast) == {("group",), ("name",)}


def test_str_of_a_color_keeps_alpha_only_when_translucent() -> None:
    assert str(Color("#ff000080")) == "#ff000080"
    assert str(Color("#ff0000")) == "#ff0000"
    # alpha is written with 8 bits, so 0.999 is opaque
    assert str(Color("rgba(255, 0, 0, 0.999)")) == "#ff0000"
    assert jinja2.Template("{{ c }}").render(c=Color("#00ff0040")) == "#00ff0040"

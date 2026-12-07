from typing import Any

import pytest

from pimpmyrice.colors import Color, LinkPalette
from pimpmyrice.theme_utils import Style, gen_theme_dict
from tests.helpers import EXAMPLE, example_theme, palette

LAYERS = ["base", "theme_global", "theme", "mode_global", "mode", "extra"]


def layer(name: str) -> Style:
    """Set the keys of this layer and every later one to this layer's name."""
    return {f"set_by_{key}": name for key in LAYERS[LAYERS.index(name) :]}


def build_styles() -> dict[str, Style]:
    return {name: layer(name) for name in ("theme_global", "mode_global", "extra")}


def build(**overrides: Any) -> Any:
    sources: dict[str, Any] = {
        "theme": example_theme(
            "layered",
            style={"from_global": "theme_global", **layer("theme")},
            mode_style={"from_global": "mode_global", **layer("mode")},
        ),
        "mode_name": "dark",
        "base_style": layer("base"),
        "styles": build_styles(),
        "palettes": {"other": palette("#ff0000")},
        **overrides,
    }
    return gen_theme_dict(**sources)


def test_layers_merge_in_order() -> None:
    theme_dict = build(styles_names=["extra"])

    # each key holds the name of the last layer that sets it
    assert {k: theme_dict[f"set_by_{k}"] for k in LAYERS} == {k: k for k in LAYERS}
    assert "from_global" not in theme_dict
    assert theme_dict.theme_name == "layered"
    assert theme_dict.mode == "dark"
    assert theme_dict.wallpaper.path == EXAMPLE


def test_base_style_overrides_the_metadata_and_later_styles_win() -> None:
    theme_dict = build(
        base_style={"mode": "from the base style"},
        styles={**build_styles(), "first": {"k": 1}, "second": {"k": 2}},
        styles_names=["first", "second"],
    )

    assert theme_dict.mode == "from the base style"
    assert theme_dict.k == 2


def test_palette_comes_from_the_mode_a_link_or_the_override() -> None:
    assert build().primary.bg == Color("#000000")

    linked = example_theme("linked", mode_palette=LinkPalette(from_global="other"))
    assert build(theme=linked).primary.bg == Color("#ff0000")

    assert build(palette_name="other").primary.bg == Color("#ff0000")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"mode_name": "light"}, 'mode "light" not found in theme "layered"'),
        ({"styles_names": ["missing"]}, 'global style "missing" not found'),
        ({"palette_name": "missing"}, 'palette "missing" not found'),
        (
            {"theme": example_theme("t", mode_palette=LinkPalette(from_global="x"))},
            'global palette "x" not found',
        ),
    ],
)
def test_missing_sources_raise(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(Exception, match=message):
        build(**overrides)


def test_references_resolve_across_layers() -> None:
    theme_dict = build(
        base_style={"accent": "{{ primary.bg }}", "border": "{{ accent }}"},
        styles={"theme_global": {}, "mode_global": {"accent": "#00ff00"}},
    )

    # global styles here skip the color parsing that loading does
    assert theme_dict.border == "#00ff00"

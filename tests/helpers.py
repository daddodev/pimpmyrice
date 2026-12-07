from pathlib import Path
from typing import Any

from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.theme_utils import Mode, Theme, Wallpaper

EXAMPLE = Path(__file__).parent / "example.jpg"


def palette(bg: str = "#000000") -> Palette:
    """A palette with every color the base style reads."""
    pair = {"bg": bg, "fg": "#ffffff"}
    return Palette.model_validate(
        {
            "term": {f"color{i}": "#808080" for i in range(16)},
            "normal": pair,
            "primary": pair,
            "secondary": pair,
        }
    )


def example_theme(
    name: str,
    mode_name: str = "dark",
    mode_palette: Palette | LinkPalette | None = None,
    **fields: Any,
) -> Theme:
    """A theme with one mode, `example.jpg` as wallpaper and `fields` on top."""
    wallpaper = Wallpaper(path=EXAMPLE)
    mode_style = fields.pop("mode_style", {})
    return Theme(
        path=Path(),
        name=name,
        wallpaper=wallpaper,
        modes={
            mode_name: Mode(
                name=mode_name,
                palette=mode_palette or palette(),
                wallpaper=wallpaper,
                style=mode_style,
            )
        },
        **fields,
    )

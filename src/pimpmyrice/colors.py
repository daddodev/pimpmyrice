from __future__ import annotations

import colorsys
import logging
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue, SkipJsonSchema
from pydantic_core import CoreSchema, core_schema

from pimpmyrice.results import PaletteColor

log = logging.getLogger(__name__)


class Color:
    """
    Color with normalized RGBA components.

    Construct from hex/rgb(a)/hsl(a)/hsv(a) strings, 3- or 4-int tuples (0–255),
    or another Color. `_rgba` is internal; use public APIs.
    """

    _rgba: tuple[float, float, float, float]

    def __init__(self, value: str | tuple[int, ...] | "Color") -> None:
        """
        Initialize from a color string, RGB(A) 0–255 tuple, or `Color`.

        Args:
            value (str | tuple[int, ...] | Color): Input color value.

        Returns:
            None
        """
        if isinstance(value, tuple):
            self._rgba = self._parse_rgb_tuple(value)
        elif isinstance(value, str):
            self._rgba = self._parse_str(value.strip())
        elif isinstance(value, Color):
            self._rgba = value._rgba
        else:
            raise ValueError(
                "value is not a valid color: value must be a string or Color()"
            )

    @staticmethod
    def _parse_rgb_tuple(value: tuple[int, ...]) -> tuple[float, float, float, float]:
        """
        Convert (r, g, b[, a]) 0–255 ints to normalized floats.

        Args:
            value (tuple[int, ...]): (r, g, b) or (r, g, b, a) with 0–255 ints.

        Returns:
            tuple[float, float, float, float]: (r, g, b, a) in [0.0, 1.0].
        """
        r = value[0] / 255
        g = value[1] / 255
        b = value[2] / 255
        a = value[3] / 255 if len(value) > 3 else 1.0

        return r, g, b, a

    @staticmethod
    def _parse_str(value: str) -> tuple[float, float, float, float]:
        """
        Dispatch parser for hex/rgb(a)/hsl(a)/hsv(a) strings.

        Args:
            value (str): Color string.

        Returns:
            tuple[float, float, float, float]: Normalized RGBA.
        """
        if value.startswith("#"):
            return Color._parse_hex(value)
        elif value.startswith("rgb"):
            return Color._parse_rgb(value)
        elif value.startswith("hsl"):
            return Color._parse_hsl(value)
        elif value.startswith("hsv"):
            return Color._parse_hsv(value)
        raise ValueError(f'Invalid color string format: "{value}"')

    @staticmethod
    def _parse_rgb(value: str) -> tuple[float, float, float, float]:
        """
        Parse an "rgb(...)" or "rgba(...)" string.

        Args:
            value (str): RGB(A) string.

        Returns:
            tuple[float, float, float, float]: Normalized RGBA.
        """
        value_string = value.split("(")[1][:-1]
        values = value_string.split(",")

        r = int(values[0]) / 255
        g = int(values[1]) / 255
        b = int(values[2]) / 255
        a = (float(values[3])) if len(values) > 3 else 1.0

        return r, g, b, a

    @staticmethod
    def _parse_hex(value: str) -> tuple[float, float, float, float]:
        """
        Parse "#RGB", "#RGBA", "#RRGGBB" or "#RRGGBBAA".

        Args:
            value (str): Hex string.

        Returns:
            tuple[float, float, float, float]: Normalized RGBA.
        """
        digits = value[1:]
        if len(digits) in (3, 4):
            digits = "".join(d * 2 for d in digits)
        if len(digits) not in (6, 8):
            raise ValueError(f'invalid hex string format: "{value}"')

        channels = [int(digits[i : i + 2], 16) / 255 for i in range(0, len(digits), 2)]
        if len(channels) == 3:
            channels.append(1.0)
        r, g, b, a = channels
        return r, g, b, a

    @staticmethod
    def _parse_hsl(value: str) -> tuple[float, float, float, float]:
        """
        Parse "hsl(...)"/"hsla(...)".

        Args:
            value (str): HSL(A) string.

        Returns:
            tuple[float, float, float, float]: Normalized RGBA.
        """
        value_string = value.split("(")[1][:-1]
        values = [x.strip("% ") for x in value_string.split(",")]

        h = int(values[0])
        s = int(values[1])
        l = int(values[2])

        r, g, b = colorsys.hls_to_rgb(h / 360, l / 100, s / 100)
        a = (float(values[3])) if len(values) > 3 else 1.0

        return r, g, b, a

    @staticmethod
    def _parse_hsv(value: str) -> tuple[float, float, float, float]:
        """
        Parse "hsv(...)"/"hsva(...)".

        Args:
            value (str): HSV(A) string.

        Returns:
            tuple[float, float, float, float]: Normalized RGBA.
        """
        value_string = value.split("(")[1][:-1]
        values = [x.strip("% ") for x in value_string.split(",")]

        h = int(values[0])
        s = int(values[1])
        v = int(values[2])

        r, g, b = colorsys.hsv_to_rgb(h / 360, s / 100, v / 100)
        a = (float(values[3])) if len(values) > 3 else 1.0

        return r, g, b, a

    @property
    def alpha(self) -> float:
        """
        Alpha channel.

        Returns:
            float: Value in [0.0, 1.0].
        """
        return self._rgba[3]

    @property
    def hex(self) -> str:
        """
        Hex string without alpha.

        Returns:
            str: "#RRGGBB".
        """
        return f"#{''.join(self.hex_tuple())}"

    @property
    def hexa(self) -> str:
        """
        Hex string with alpha.

        Returns:
            str: "#RRGGBBAA".
        """
        return f"#{''.join(self.hex_tuple(alpha=True))}"

    @property
    def nohash(self) -> str:
        """
        Hex without leading '#'.

        Returns:
            str: "RRGGBB".
        """
        return self.hex[1:]

    @property
    def nohasha(self) -> str:
        """
        Hex without '#', with alpha.

        Returns:
            str: "RRGGBBAA".
        """
        return self.hexa[1:]

    def hex_tuple(self, alpha: bool = False) -> tuple[str, ...]:
        """
        Two-digit lowercase hex components.

        Args:
            alpha (bool): Include alpha. Defaults to False.

        Returns:
            tuple[str, ...]: ("rr", "gg", "bb"[, "aa"]).
        """
        return tuple(
            f"{round(x * 255):02x}" for x in (self._rgba if alpha else self._rgba[:3])
        )

    @property
    def rgb(self) -> str:
        """
        RGB string with 0–255 components.

        Returns:
            str: "rgb(r, g, b)".
        """
        return f"rgb({', '.join([str(round(v * 255)) for v in self._rgba[:3]])})"

    @property
    def rgba(self) -> str:
        """
        RGBA string with 0–255 color components and alpha in [0, 1].

        Returns:
            str: "rgba(r, g, b, a)", alpha rounded to 3 decimals, which
            keeps every 8-bit alpha distinct, without trailing zeros.
        """
        rgb = ", ".join(str(round(v * 255)) for v in self._rgba[:3])
        return f"rgba({rgb}, {round(self._rgba[3], 3):g})"

    def rgb_tuple(self, alpha: bool = False) -> tuple[float, ...]:
        """
        Normalized RGB(A) tuple.

        Args:
            alpha (bool): Include alpha. Defaults to False.

        Returns:
            tuple[float, ...]: (r, g, b[, a]) in [0.0, 1.0].
        """
        return self._rgba if alpha else self._rgba[:3]

    @property
    def hsl(self) -> str:
        """
        HSL string.

        Returns:
            str: "hsl(h, s%, l%)".
        """
        h, s, l = self.hsl_tuple()
        return f"hsl({int(h * 360)}, {int(s * 100)}%, {int(l * 100)}%)"

    @property
    def hsla(self) -> str:
        """
        HSLA string (alpha rounded to 2 decimals).

        Returns:
            str: "hsla(h, s%, l%, a)".
        """
        h, s, l, a = self.hsl_tuple(alpha=True)
        return f"hsla({int(h * 360)}, {int(s * 100)}%, {int(l * 100)}%, {round(a, 2)})"

    def hsl_tuple(self, alpha: bool = False) -> tuple[float, ...]:
        """
        Normalized HSL(A) tuple.

        Args:
            alpha (bool): Include alpha. Defaults to False.

        Returns:
            tuple[float, ...]: (h, s, l[, a]) in [0.0, 1.0].
        """
        h, l, s = colorsys.rgb_to_hls(*self._rgba[:3])
        return (h, s, l, self._rgba[3]) if alpha else (h, s, l)

    @property
    def hsv(self) -> str:
        """
        HSV string.

        Returns:
            str: "hsv(h, s%, v%)".
        """
        h, s, v = self.hsv_tuple()
        return f"hsv({int(h * 360)}, {int(s * 100)}%, {int(v * 100)}%)"

    @property
    def hsva(self) -> str:
        """
        HSVA string (alpha rounded to 2 decimals).

        Returns:
            str: "hsva(h, s%, v%, a)".
        """
        h, s, v, a = self.hsv_tuple(alpha=True)
        return f"hsva({int(h * 360)}, {int(s * 100)}%, {int(v * 100)}%, {round(a, 2)})"

    def hsv_tuple(self, alpha: bool = False) -> tuple[float, ...]:
        """
        Normalized HSV(A) tuple.

        Args:
            alpha (bool): Include alpha. Defaults to False.

        Returns:
            tuple[float, ...]: (h, s, v[, a]) in [0.0, 1.0].
        """
        h, s, v = colorsys.rgb_to_hsv(*self._rgba[:3])
        return (h, s, v, self._rgba[3]) if alpha else (h, s, v)

    def contrasting(self, base: Color | None = None, val_delta: int = 75) -> Color:
        """
        Improve contrast by adjusting V; relative to `base` if provided.

        Args:
            base (Color | None): Reference color. Defaults to None.
            val_delta (int): Value (V) delta percent. Defaults to 75.

        Returns:
            Color: Contrasting color.
        """
        h, s, v, a = self.hsv_tuple(alpha=True)
        delta = val_delta / 100

        if base:
            base_v = base.hsv_tuple()[2]
            if base_v < 0.5:
                v = min(base_v + delta, 1.0)
            else:
                v = max(base_v - delta, 0.0)
        else:
            if v < 0.5:
                v = min(v + delta, 1.0)
            else:
                v = max(v - delta, 0.0)

        r, g, b = colorsys.hsv_to_rgb(h, s, v)
        return Color._from_rgba((r, g, b, a))

    def adjusted(
        self,
        hue: int | str | None = None,  # example: "+10", "-10", 30, None
        min_hue: int | None = None,
        max_hue: int | None = None,
        sat: int | str | None = None,
        min_sat: int | None = None,
        max_sat: int | None = None,
        val: int | str | None = None,
        min_val: int | None = None,
        max_val: int | None = None,
        alpha: int | str | None = None,
        min_alpha: int | None = None,
        max_alpha: int | None = None,
    ) -> "Color":
        """
        Return a new color with HSV(A) channels adjusted.

        Args:
            hue (int | str | None): Absolute or "+N"/"-N". Range [0, 360).
            min_hue (int | None): Minimum hue after adjustment.
            max_hue (int | None): Maximum hue after adjustment.
            sat (int | str | None): Absolute or "+N"/"-N". Range [0, 100].
            min_sat (int | None): Minimum saturation.
            max_sat (int | None): Maximum saturation.
            val (int | str | None): Absolute or "+N"/"-N". Range [0, 100].
            min_val (int | None): Minimum value.
            max_val (int | None): Maximum value.
            alpha (int | str | None): Absolute or "+N"/"-N". Range [0, 100].
            min_alpha (int | None): Minimum alpha.
            max_alpha (int | None): Maximum alpha.

        Returns:
            Color: Adjusted color.
        """

        def _adjust(
            value: float,
            adjustment: int | str | None,
            min_val: int | None,
            max_val: int | None,
            wrap_basis: int | None = None,
        ) -> float:
            if isinstance(adjustment, str):
                if adjustment.startswith("+"):
                    value += float(adjustment[1:])
                elif adjustment.startswith("-"):
                    value -= float(adjustment[1:])
                else:
                    raise ValueError(f'invalid adjustment format: "{adjustment}"')
            elif isinstance(adjustment, int):
                value = adjustment

            if min_val is not None:
                value = max(min_val, value)
            if max_val is not None:
                value = min(max_val, value)

            if wrap_basis:
                return value % wrap_basis
            return max(0.0, min(100.0, value))

        # Work in floats and keep the original channels when nothing changed,
        # so that only the adjusted channels move.
        h, s, v, a = self.hsv_tuple(alpha=True)
        old_hsv = (h * 360, s * 100, v * 100)
        new_hsv = (
            _adjust(old_hsv[0], hue, min_hue, max_hue, 360),
            _adjust(old_hsv[1], sat, min_sat, max_sat),
            _adjust(old_hsv[2], val, min_val, max_val),
        )
        new_a = _adjust(a * 100, alpha, min_alpha, max_alpha)

        r, g, b, _ = self._rgba
        if new_hsv != old_hsv:
            r, g, b = colorsys.hsv_to_rgb(
                new_hsv[0] / 360, new_hsv[1] / 100, new_hsv[2] / 100
            )
        if new_a != a * 100:
            a = new_a / 100

        return Color._from_rgba((r, g, b, a))

    @staticmethod
    def _from_rgba(rgba: tuple[float, float, float, float]) -> "Color":
        color = Color.__new__(Color)
        color._rgba = rgba
        return color

    def copy(self) -> "Color":
        return Color(self)

    def __str__(self) -> str:
        # the form theme files save: alpha only when the color is translucent
        return self.hexa if round(self.alpha * 255) < 255 else self.hex

    def __repr__(self) -> str:
        return f"Color({self})"

    def __eq__(self, other: Any) -> bool:
        return isinstance(other, Color) and self._rgba == other._rgba

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: core_schema.CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        field_schema: dict[str, Any] = {}
        field_schema.update(type="string", format="color")
        return field_schema

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: type[Any], handler: Callable[[Any], CoreSchema]
    ) -> core_schema.CoreSchema:
        return core_schema.with_info_plain_validator_function(
            cls._validate,
            serialization=core_schema.plain_serializer_function_ser_schema(
                cls._serialize, when_used="json-unless-none"
            ),
        )

    @staticmethod
    def _serialize(color: Color) -> str:
        """Hex with alpha only when the color is not opaque."""
        return str(color)

    @classmethod
    def _validate(cls, __input_value: Any, _: Any) -> Color:
        return cls(__input_value)


class TermColors(BaseModel):
    color0: Color
    color1: Color
    color2: Color
    color3: Color
    color4: Color
    color5: Color
    color6: Color
    color7: Color
    color8: Color
    color9: Color
    color10: Color
    color11: Color
    color12: Color
    color13: Color
    color14: Color
    color15: Color


class BgFgColors(BaseModel):
    bg: Color
    fg: Color


class Palette(BaseModel):
    term: TermColors
    normal: BgFgColors
    primary: BgFgColors
    secondary: BgFgColors

    def named_colors(self) -> list[PaletteColor]:
        """
        The colors in a fixed order: the normal, primary and secondary pairs,
        then the 16 terminal colors.

        Returns:
            list[PaletteColor]: The colors with their names, such as "normal.bg".
        """
        colors = [
            PaletteColor(
                name=f"{pair}.{side}", hex=getattr(getattr(self, pair), side).hex
            )
            for pair in ("normal", "primary", "secondary")
            for side in ("bg", "fg")
        ]
        colors += [
            PaletteColor(name=f"term.color{i}", hex=getattr(self.term, f"color{i}").hex)
            for i in range(16)
        ]
        return colors


class LinkPalette(BaseModel):
    from_global: str


class GlobalPalette(Palette):
    name: str
    path: SkipJsonSchema[Path | None] = Field(default=None, exclude=True)


def adjust_palette(
    palette: Palette,
    hue: float = 0,
    saturation: float = 0,
    lightness: float = 0,
    contrast: float = 0,
) -> Palette:
    """
    Shift every color of a palette, for the app's palette sliders.

    The shifts work in HSL, in this order: `hue` turns the hue by that many
    degrees, `saturation` scales the saturation by that many percent, so
    -100 makes every color grey and a grey stays grey, `lightness` adds that
    many points to the lightness, and `contrast` scales the distance of the
    lightness from 50 by that many percent, so -100 gives every color the
    same lightness. Alpha stays.

    Args:
        palette (Palette): The palette.
        hue (float): Degrees, -180 to 180.
        saturation (float): Percent, -100 to 100.
        lightness (float): Points, -100 to 100.
        contrast (float): Percent, -100 to 100.

    Returns:
        Palette: A new palette.
    """
    if not (hue or saturation or lightness or contrast):
        return palette.model_copy(deep=True)

    def clamp(value: float) -> float:
        return max(0.0, min(1.0, value))

    def adjust(color: Color) -> Color:
        r, g, b, a = color.rgb_tuple(alpha=True)
        h, light, s = colorsys.rgb_to_hls(r, g, b)
        h = (h + hue / 360) % 1
        s = clamp(s * (1 + saturation / 100))
        light = clamp(light + lightness / 100)
        light = clamp(0.5 + (light - 0.5) * (1 + contrast / 100))
        return Color._from_rgba((*colorsys.hls_to_rgb(h, light, s), a))

    return Palette(
        **{
            group: type(colors)(**{name: adjust(c) for name, c in colors})
            for group, colors in palette
        }
    )

# Colors and palettes

Code: `colors.py` (`Color`, palette models), `style_files.py` (reads global palettes), `palette_generators/` (the built-in `dark` and `light`), `color_extract.py` (k-means), `get_palette_generators` in `theme_utils.py`. User docs in the website repository: `content/docs/reference/color-api.mdx` and `config/palette.mdx`.

## Color

`Color` stores RGBA as four floats from 0 to 1. It parses `#rgb`, `#rgba`, `#rrggbb`, `#rrggbbaa`, `rgb()`, `rgba()`, `hsl()`, `hsla()`, `hsv()`, `hsva()`, tuples of three or four 0-255 ints and another `Color`. Other hex lengths raise. In `rgba()`, `hsla()` and `hsva()` strings alpha is 0 to 1; in a tuple it is 0-255 like the other channels.

`base_style.yaml`, user styles and module templates call its public names inside `{{ }}`, so each one is a contract (`AGENTS.md`).

- Formats: the properties `hex`, `hexa`, `nohash`, `nohasha`, `rgb`, `rgba`, `hsl`, `hsla`, `hsv`, `hsva` and `alpha`, and the methods `hex_tuple()`, `rgb_tuple()`, `hsl_tuple()` and `hsv_tuple()`. `rgba`, `hsla` and `hsva` print alpha from 0 to 1, as CSS expects.
- `str(color)` returns `hexa` when alpha is below 1 and `hex` otherwise, the form theme files save, so `{{primary.bg}}` keeps the alpha in a template. Alpha has 8 bits there, so one that rounds to 255 prints as opaque. A template that needs `#rrggbb` calls `.hex`, and one that needs CSS's 0 to 1 alpha calls `.rgba`.
- Pydantic validates a `Color` from a string and serializes it as `hexa` when `round(alpha * 255) < 255`, else as `hex`. Saving a theme therefore quantizes alpha to 8 bits, and an alpha that rounds to 255 saves as opaque.
- `adjusted(hue=, sat=, val=, alpha=, min_*=, max_*=)` returns a new color. An int sets the channel, and a string `"+N"` or `"-N"` shifts it. Hue wraps at 360. Saturation, value and alpha clamp to 0-100. The `min_` and `max_` bounds apply after the change. Channels that do not change keep their exact value, so `adjusted()` with no arguments returns an equal color.
- `contrasting(base=None, val_delta=75)` moves the HSV value 75 points from its own value, or from `base`'s, toward the farther end of the scale.

## Palettes

- `Palette` has `term` (`color0` to `color15`) and `normal`, `primary` and `secondary`, each with `bg` and `fg`. These become the first theme_dict keys.
- A global palette is `palettes/<name>.yaml` with the same shape, loaded as `GlobalPalette`. A mode uses one with `{from_global: <name>}` (`LinkPalette`), and `--palette=<name>` replaces the mode palette for one apply.

## Generators

A palette generator is `async def gen_palette(image_path: Path) -> Palette`. `get_palette_generators` returns the built-in `dark` and `light`, then every `palette_generators/<name>.py` in the config directory, keyed by file stem. A user file named `dark.py` replaces the built-in.

`pimp gen` runs every generator on the image and makes one mode per generator that succeeds, and fails when none does. A new generator adds a mode to every theme generated after it.

`palette generate` (`ThemeManager.generate_palettes`) runs every generator on a theme's wallpaper for the app's editor and saves nothing. It runs `extract_colors` in a thread first, so the built-ins find the colors cached and the event loop stays free. A generator that fails logs a warning; none succeeding raises.

Both built-ins start from `extract_colors(image_path)`. It scales the image to 300 px on its longest side, runs k-means and returns six colors with their pixel counts. `functools.cache` memoizes it by path, so in the long-running daemon an image edited in place keeps its first colors until the daemon restarts.

## Adjusting a palette

`adjust_palette` (`palette adjust`, for the app's sliders) shifts every color of a palette in HSL: the hue turns by degrees, the saturation scales by a percent, so a grey stays grey, the lightness moves by points, and the contrast scales the lightness's distance from 50 by a percent. Alpha stays. The app sends the palette from before the sliders moved each time, so 8-bit rounding does not add up.

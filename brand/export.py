"""Export the onigiri logo for the repositories that ship it.

Writes lockup-dark.svg and lockup-light.svg next to this file, for the core
README, and everything else to out/. See README.md for what goes where.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageChops, ImageColor, ImageDraw

HERE = Path(__file__).parent
SOURCE = (HERE / "onigiri.svg").read_text()
SPRITES = {n: (HERE / f"sprite{n}.txt").read_text().split() for n in (48, 24, 16)}

# colors as they appear in onigiri.svg, which are also the default colors for
# places no theme reaches. They are the same on light and dark backgrounds.
SRC = {"rice": "#F3E9D2", "ink": "#1B1F23", "blush": "#FF6F7D"}
DEFAULT = {"bg": "#2B3A42", **SRC}  # slate, the app icon tile
PAPER = "#F6F0E4"

# outer bounds of the body in onigiri.svg units
BODY = (44.5, 89.0, 467.5, 425.0)
# the square around the body with no margin, so the tray icon fills its slot's width
TRAY_VIEWBOX = "44 45 424 424"


def vector(pal: dict[str, str]) -> str:
    svg = SOURCE
    for region, color in SRC.items():
        svg = svg.replace(f'"{color}"', f'"@{region}@"')
    for region in SRC:
        svg = svg.replace(f'"@{region}@"', f'"{pal[region]}"')
    return svg


def rasterize(svg: str, size: int) -> Image.Image:
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp, "in.svg"), Path(tmp, "out.png")
        src.write_text(svg)
        subprocess.run(["resvg", "-w", str(size), "-h", str(size), str(src), str(dst)], check=True)
        return Image.open(dst).convert("RGBA")


def sprite(n: int, pal: dict[str, str], scale: int = 1, bg: bool = False) -> Image.Image:
    keys = {".": "bg", "r": "rice", "k": "ink", "b": "blush"}
    im = Image.new("RGBA", (n, n))
    for y, row in enumerate(SPRITES[n]):
        for x, ch in enumerate(row):
            if ch != "." or bg:
                im.putpixel((x, y), ImageColor.getrgb(pal[keys[ch]]) + (255,))
    return im.resize((n * scale, n * scale), Image.NEAREST)


def tray_mask(size: int = 256) -> Image.Image:
    """Weights the daemon recolors the vector with: R rice, G blush over ink, A coverage.

    Shapes of one color composite linearly, so every pixel is
    r*rice + b*blush + (1-r-b)*ink. Two renders, one with rice white and one
    with blush white, the rest black, give r and b. G stores b/(1-r), so two
    blends give the exact pixel: ink toward blush by G, then toward rice by R.
    """

    def weight(region: str) -> Image.Image:
        pal = {name: "#FFFFFF" if name == region else "#000000" for name in SRC}
        svg = vector(pal).replace('viewBox="0 0 512 512"', f'viewBox="{TRAY_VIEWBOX}"')
        return rasterize(svg, size)

    rice, blush = weight("rice").getchannel("R"), weight("blush")
    to_blush = Image.frombytes("L", (size, size), bytes(
        0 if r == 255 else min(255, round(255 * b / (255 - r)))
        for r, b in zip(rice.tobytes(), blush.getchannel("R").tobytes())
    ))
    return Image.merge("RGBA", (rice, to_blush, Image.new("L", (size, size)), blush.getchannel("A")))


def rounded(im: Image.Image, radius: float) -> Image.Image:
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, im.width - 1, im.height - 1), radius=radius, fill=255)
    out = Image.new("RGBA", im.size)
    out.paste(im, (0, 0), mask)
    return out


def shrink(im: Image.Image, size: int) -> Image.Image:
    """Resize with premultiplied alpha, so transparent corners don't leave dark fringes."""
    return im.convert("RGBa").resize((size, size), Image.LANCZOS).convert("RGBA")


def tile(size: int, round_mask: bool = False) -> Image.Image:
    """App icon: the vector on a slate tile, art at 78% of the tile."""
    big = size * 4
    body = Image.new("RGBA", (big, big), DEFAULT["bg"])
    art_size = round(big * 0.78)
    art = rasterize(SOURCE, art_size)
    body.alpha_composite(art, ((big - art_size) // 2, (big - art_size) // 2 + big // 64))
    if round_mask:
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, big - 1, big - 1), fill=255)
        out = Image.new("RGBA", (big, big))
        out.paste(body, (0, 0), mask)
        body = out
    else:
        body = rounded(body, big / 4.5)
    return shrink(body, size)


def small_tile(size: int) -> Image.Image:
    """Icon sizes up to 48 px: a pixel sprite on a rounded slate tile."""
    n, scale = {16: (16, 1), 24: (24, 1), 32: (16, 2), 48: (48, 1)}[size]
    return rounded(sprite(n, DEFAULT, scale, bg=True), size / 5)


def android_layers(px: int) -> dict[str, Image.Image]:
    """Adaptive icon layers, 108 dp. The art spans 70 dp so the body stays in the 66 dp safe circle."""
    art_size = round(px * 70 / 108)
    off = (px - art_size) // 2

    def place(svg: str) -> Image.Image:
        layer = Image.new("RGBA", (px, px))
        layer.alpha_composite(rasterize(svg, art_size), (off, off))
        return layer

    # monochrome uses alpha only: body and outline opaque, nori at half, face cut out
    mono = vector({"rice": "#FFFFFF", "ink": "#000000", "blush": "#FFFFFF"})
    mono = re.sub(r'(<rect id="nori"[^>]*fill=)"#000000"', r'\1"#808080"', mono)
    mono = re.sub(r'(<use id="outline"[^>]*fill=)"#000000"', r'\1"#FFFFFF"', mono)
    gray = place(mono)
    alpha = ImageChops.multiply(gray.convert("L"), gray.getchannel("A"))
    monochrome = Image.new("RGBA", (px, px), "#FFFFFF")
    monochrome.putalpha(alpha)

    return {
        "ic_launcher_background": Image.new("RGBA", (px, px), DEFAULT["bg"]),
        "ic_launcher_foreground": place(SOURCE),
        "ic_launcher_monochrome": monochrome,
    }


def wordmark(font_path: Path, size: float, x: float, mid: float) -> tuple[str, tuple[float, float, float, float]]:
    """'pimpmyrice' as one SVG path, vertically centred on `mid` like PIL's "lm" anchor."""
    font = TTFont(font_path)
    glyphs, cmap = font.getGlyphSet(), font.getBestCmap()
    scale = size / font["head"].unitsPerEm
    hhea = font["hhea"]
    baseline = mid + (hhea.ascent + hhea.descent) / 2 * scale
    pen = SVGPathPen(glyphs, ntos=lambda v: f"{v:.1f}".rstrip("0").rstrip("."))
    bounds = BoundsPen(glyphs)
    for ch in "pimpmyrice":
        glyph = glyphs[cmap[ord(ch)]]
        t = (scale, 0, 0, -scale, x, baseline)
        glyph.draw(TransformPen(pen, t))
        glyph.draw(TransformPen(bounds, t))
        x += glyph.width * scale
    assert bounds.bounds is not None
    return pen.getCommands(), bounds.bounds


def lockup(text_color: str, font_path: Path) -> str:
    inner = SOURCE
    inner = inner[inner.index(">") + 1 : inner.rindex("</svg>")]
    path, (_, ty0, tx1, ty1) = wordmark(font_path, 175, BODY[2] + 28, 247)
    pad = 8
    x0, y0 = BODY[0] - pad, min(BODY[1], ty0) - pad
    w, h = tx1 + pad - x0, max(BODY[3], ty1) + pad - y0
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0:.1f} {y0:.1f} {w:.1f} {h:.1f}" '
        f'width="{w:.0f}" height="{h:.0f}">\n'
        f'<title>pimpmyrice</title>{inner}'
        f'  <path id="wordmark" d="{path}" fill="{text_color}"/>\n</svg>\n'
    )


def fastfetch_logo() -> str:
    """Jinja template for the fastfetch module: the 48 sprite as half-blocks, colored from the palette."""
    rows = [r for r in SPRITES[48] if r.strip(".")]
    rows += ["." * 48] * (len(rows) % 2)
    grid = ",\n".join(f'    "{r}"' for r in rows)
    return (
        """{#- Generated by export.py in the brand folder of the pimpmyrice core repository.
    The onigiri as half-block characters: each cell is two pixels, the top one
    in the foreground color and the bottom one in the background color. -#}
{%- from "colors.j2" import rice, ink, blush with context -%}
{%- set color = {"r": rice(), "k": ink(), "b": blush()} -%}
{%- set E = "\\x1b[" -%}
{%- set grid = [
"""
        + grid
        + """
] -%}
{%- for i in range(0, grid | length, 2) -%}
    {%- for x in range(grid[i] | length) -%}
        {%- set t, b = grid[i][x], grid[i + 1][x] -%}
        {%- if t == "." and b == "." -%}{{ E ~ "0m " }}
        {%- elif b == "." -%}{{ E ~ "0m" ~ E ~ "38;2;" ~ color[t] ~ "m\u2580" }}
        {%- elif t == "." -%}{{ E ~ "0m" ~ E ~ "38;2;" ~ color[b] ~ "m\u2584" }}
        {%- else -%}{{ E ~ "38;2;" ~ color[t] ~ "m" ~ E ~ "48;2;" ~ color[b] ~ "m\u2580" }}
        {%- endif -%}
    {%- endfor -%}
    {{ E ~ "0m\\n" }}
{%- endfor -%}
"""
    )


ADAPTIVE_ICON = """<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
  <foreground android:drawable="@mipmap/ic_launcher_foreground"/>
  <background android:drawable="@mipmap/ic_launcher_background"/>
  <monochrome android:drawable="@mipmap/ic_launcher_monochrome"/>
</adaptive-icon>"""


def website_logo() -> str:
    """React component for the website: onigiri.svg inline, colored from the --logo-* CSS variables."""
    body = re.search(r'<path id="body" d="([^"]+)"', SOURCE)
    mask_stroke = re.search(r'<mask[^>]*>.*?stroke-width="([\d.]+)"', SOURCE, re.S)
    assert body and mask_stroke
    start = SOURCE.index('<g clip-path="url(#inside)">\n') + len('<g clip-path="url(#inside)">\n')
    lines = []
    for line in SOURCE[start : SOURCE.rindex("  </g>")].splitlines():
        depth = len(line) - len(line.lstrip())
        jsx = re.sub(r' id="[^"]*"', "", line.strip())
        for region, color in SRC.items():
            jsx = jsx.replace(f'"{color}"', f'"var(--logo-{region})"')
        for attr in ("width", "linecap", "linejoin"):
            jsx = jsx.replace(f"stroke-{attr}=", f"stroke{attr.capitalize()}=")
        jsx = jsx.replace('"/>', '" />')
        lines.append(" " * (16 + (depth - 4) * 2) + jsx)
    shapes = "\n".join(lines)
    return f"""import {{ cn }} from '@/lib/utils';

// Generated by export.py in the brand folder of the core repository, from onigiri.svg.
// Colors come from the --logo-* variables in app/global.css.
const BODY =
    '{body[1]}';

// `id` names the clip path and the rice mask, so it must be unique on the page.
export default function PimpLogo({{ id, className }}: {{ id: string; className?: string }}) {{
    return (
        <svg
            viewBox="40 84 432 346"
            width="432"
            height="346"
            aria-hidden="true"
            className={{cn('inline-block h-10 w-auto', className)}}
        >
            <clipPath id={{`${{id}}-clip`}}>
                <path d={{BODY}} />
            </clipPath>
            {{/* rice stops inside the edge, so no rice seam shows outside the outline */}}
            <mask id={{`${{id}}-rice`}} maskUnits="userSpaceOnUse" x="0" y="0" width="512" height="512">
                <path d={{BODY}} fill="#fff" />
                <path d={{BODY}} fill="none" stroke="#000" strokeWidth="{mask_stroke[1]}" />
            </mask>
            <path d={{BODY}} fill="var(--logo-ink)" />
            <path d={{BODY}} fill="var(--logo-rice)" mask={{`url(#${{id}}-rice)`}} />
            <g clipPath={{`url(#${{id}}-clip)`}}>
{shapes}
            </g>
        </svg>
    );
}}
"""


def save_ico(path: Path, images: list[Image.Image]) -> None:
    largest = images[-1]
    largest.save(path, format="ICO", sizes=[im.size for im in images], append_images=images[:-1])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True, help="MapleMono-ExtraBold.ttf")
    args = parser.parse_args()

    out = HERE / "out"
    shutil.rmtree(out, ignore_errors=True)

    # core README
    # the mascot is the same in both, only the wordmark changes color
    (HERE / "lockup-dark.svg").write_text(lockup(SRC["rice"], args.font))
    (HERE / "lockup-light.svg").write_text(lockup(SRC["ink"], args.font))

    # website: favicon from the pixel sprites
    web = out / "website"
    web.mkdir(parents=True)
    save_ico(web / "favicon.ico", [sprite(16, DEFAULT), sprite(16, DEFAULT, 2), sprite(48, DEFAULT)])
    (web / "PimpLogo.tsx").write_text(website_logo())

    # Tauri app: same file names and sizes as `tauri icon` writes
    icons = out / "app" / "src-tauri" / "icons"
    (icons / "ios").mkdir(parents=True)
    big = {s: tile(s) for s in (64, 128, 256, 512, 1024)}
    for name, size in {"32x32": 32, "64x64": 64, "128x128": 128, "128x128@2x": 256, "icon": 512}.items():
        (small_tile(size) if size <= 48 else big[size]).save(icons / f"{name}.png")
    for s in (30, 44, 71, 89, 107, 142, 150, 284, 310):
        tile(s).save(icons / f"Square{s}x{s}Logo.png")
    tile(50).save(icons / "StoreLogo.png")
    save_ico(icons / "icon.ico", [small_tile(16), small_tile(24), small_tile(32), small_tile(48), big[64], big[256]])
    # macOS draws icons on a 1024 grid with an 824 px tile
    mac = Image.new("RGBA", (1024, 1024))
    mac.alpha_composite(tile(824), (100, 100))
    mac.save(icons / "icon.icns")
    # iOS fills the whole square, the system rounds the corners
    ios_bg = Image.new("RGBA", (1024, 1024), DEFAULT["bg"])
    ios_bg.alpha_composite(rasterize(SOURCE, 800), (112, 120))
    ios = {"20x20@1x": 20, "20x20@2x": 40, "20x20@2x-1": 40, "20x20@3x": 60, "29x29@1x": 29,
           "29x29@2x": 58, "29x29@2x-1": 58, "29x29@3x": 87, "40x40@1x": 40, "40x40@2x": 80,
           "40x40@2x-1": 80, "40x40@3x": 120, "512@2x": 1024, "60x60@2x": 120, "60x60@3x": 180,
           "76x76@1x": 76, "76x76@2x": 152, "83.5x83.5@2x": 167}
    for name, size in ios.items():
        ios_bg.convert("RGB").resize((size, size), Image.LANCZOS).save(icons / "ios" / f"AppIcon-{name}.png")

    # Android launcher icons
    res = out / "app" / "src-tauri" / "gen" / "android" / "app" / "src" / "main" / "res"
    for density, scale in {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4}.items():
        d = res / f"mipmap-{density}"
        d.mkdir(parents=True)
        for name, im in android_layers(round(108 * scale)).items():
            im.save(d / f"{name}.png")
        tile(round(48 * scale)).save(d / "ic_launcher.png")
        tile(round(48 * scale), round_mask=True).save(d / "ic_launcher_round.png")
    # the manifest names both icons, and launchers that pick the round one need it adaptive too
    adaptive = res / "mipmap-anydpi-v26"
    adaptive.mkdir()
    for name in ("ic_launcher", "ic_launcher_round"):
        (adaptive / f"{name}.xml").write_text(ADAPTIVE_ICON)

    # fastfetch module: the logo template
    ff = out / "fastfetch" / "templates"
    ff.mkdir(parents=True)
    (ff / "pimp-logo.txt.j2").write_text(fastfetch_logo())

    # daemon tray: the vector as weights, recolored at runtime. Tray hosts scale
    # the image to their icon size, which a pixel sprite rarely matches.
    daemon = out / "daemon"
    daemon.mkdir()
    tray_mask().save(daemon / "tray-mask.png")

    # previews in the default colors
    preview = out / "preview"
    preview.mkdir()
    for name, color in (("slate", DEFAULT["bg"]), ("paper", PAPER)):
        bg = Image.new("RGBA", (512, 512), color)
        bg.alpha_composite(rasterize(SOURCE, 512))
        bg.save(preview / f"onigiri-{name}.png")
        for n in SPRITES:
            sprite(n, {**SRC, "bg": color}, 8, bg=True).save(preview / f"sprite{n}-{name}.png")


if __name__ == "__main__":
    main()

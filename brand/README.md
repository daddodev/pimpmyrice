# Brand

Sources for the onigiri logo. `export.py` renders every logo file the PimpMyRice repositories ship.

## Files

- `onigiri.svg` is the vector logo, 512 units square, with no background. It uses rice `#F3E9D2`, ink `#1B1F23` and blush `#FF6F7D`. `export.py` recolors it by swapping those three hex values, so keep them exact.
- `sprite48.txt`, `sprite24.txt` and `sprite16.txt` are the pixel sprites, one character per pixel: `.` background, `r` rice, `k` ink (outline, nori and face), `b` blush. Each size is drawn by hand, because downscaling the 48 breaks the face.
- The daemon's tray icon is the vector, not a sprite. Tray hosts scale icons to their own slot size, 23 px on a 14 px slot at 1.67 scale, and a pixel sprite resampled to an odd size blurs. `export.py` renders `tray-mask.png`, 256 px and cropped to the body's width. Its red channel holds the rice weight, green the blush weight over ink, and alpha the coverage. The daemon recolors it per palette.
- `lockup-dark.svg` and `lockup-light.svg` are the logo next to the `pimpmyrice` wordmark, set in Maple Mono ExtraBold and converted to paths. The core README shows them. `export.py` writes them.

## Colors

The logo takes its colors from the active palette, with the same rule in light and dark themes. "Lighter" means higher relative luminance.

| Region | From the palette | Default |
| --- | --- | --- |
| background | `normal.bg` | the page or panel behind it |
| rice | the lighter of `primary.bg` and `primary.fg` | `#F3E9D2` |
| ink | the darker of `primary.bg` and `primary.fg` | `#1B1F23` |
| blush | the lighter of `secondary.bg` and `secondary.fg` | `#FF6F7D` |

Light and dark modes swap the `bg` and `fg` of the primary and secondary pairs, so picking by luminance keeps the logo's look in both. The defaults are the colors in `onigiri.svg`. They apply where no theme reaches: the README, the website, the favicon and the tray before the first apply. The app icon puts them on a slate `#2B3A42` tile, because on an ink tile the outline and the nori disappear.

## Export

From the repository root:

```sh
nix shell --impure --expr 'with import (builtins.getFlake "nixpkgs") {}; [ resvg (python3.withPackages (p: [p.pillow p.fonttools])) ]' -c \
  python3 brand/export.py --font "$(nix build --no-link --print-out-paths nixpkgs#maple-mono.truetype)/share/fonts/truetype/MapleMono-ExtraBold.ttf"
```

The script rewrites the two lockups and recreates `out/`, which git ignores. Copy each part of `out/` to the repository that ships it:

| In `out/` | Copy to |
| --- | --- |
| `website/favicon.ico` | `app/favicon.ico` in the website repository |
| `website/PimpLogo.tsx` | `components/icons/PimpLogo.tsx` in the website repository |
| `app/` | the app repository, at the same paths |
| `daemon/tray-mask.png` | `src/pimpmyrice_daemon/assets/tray-mask.png` in the daemon |
| `fastfetch/templates/pimp-logo.txt.j2` | `templates/` in the `fastfetch` starter module |
| `preview/` | nowhere. These are default-palette renders for checking the art. |

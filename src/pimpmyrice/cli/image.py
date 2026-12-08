"""
Draw an image in the terminal.

textual-image picks the protocol: sixel where the terminal reports it (foot,
WezTerm), the kitty graphics protocol where it answers that query (kitty,
Ghostty), and half blocks in any other terminal (Alacritty).
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from rich.console import RenderableType

log = logging.getLogger(__name__)

# the largest side, in pixels, of the copy that gets drawn
_MAX_PIXELS = 1024


def terminal_image(path: Path, width: int) -> RenderableType | None:
    """
    A renderable that draws an image, or None where none can be drawn.

    Importing textual-image queries the terminal and reads its answer from
    stdin, so this draws nothing unless stdin and stdout are both terminals.

    Args:
        path (Path): Image file.
        width (int): Width in terminal cells.

    Returns:
        RenderableType | None: The image, or None.
    """
    if not (sys.stdout.isatty() and sys.stdin.isatty()):
        return None
    try:
        from PIL import Image as PILImage
        from textual_image.renderable import Image

        with PILImage.open(path) as image:
            image.thumbnail((_MAX_PIXELS, _MAX_PIXELS))
            image.load()
            return Image(image.convert("RGB"), width=width, height="auto")
    except Exception as e:
        log.debug(f'cannot draw "{path}"', exc_info=e)
        return None

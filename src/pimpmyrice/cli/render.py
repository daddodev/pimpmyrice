"""
Print a command's result: Rich in a terminal, plain text when piped, JSON
with --json. Only results go to stdout.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from rich.console import Console, Group, RenderableType
from rich.table import Table
from rich.text import Text

from pimpmyrice.cli.local import CompletionsInstalled, DaemonPairing
from pimpmyrice.results import (
    ApplyResult,
    BaseStyleResult,
    DaemonStatus,
    ExportResult,
    GenResult,
    InfoResult,
    ModuleListResult,
    NameListResult,
    PaletteColor,
    PalettesResult,
    StylesResult,
    ThemeFileResult,
    ThemeFiltersResult,
    ThemeListResult,
    ThemeShowResult,
    ThemeUpdateResult,
)

Renderable = BaseModel | str | None


@dataclass
class Output:
    """How to print: the global options and the two consoles."""

    json: bool
    verbose: bool
    images: bool
    yes: bool
    out: Console
    err: Console

    @property
    def rich(self) -> bool:
        """Whether stdout gets Rich output rather than plain text."""
        return self.out.is_terminal and not self.json


def render(result: Renderable, output: Output) -> None:
    """
    Print a result to stdout.

    Args:
        result (Renderable): A result model, text, or None.
        output (Output): Where and how to print.

    Returns:
        None
    """
    if output.json:
        if isinstance(result, BaseModel):
            text = result.model_dump_json(indent=2)
        else:
            text = json.dumps(result)
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        return

    lines = _render(result, output)
    if isinstance(lines, str):
        sys.stdout.write(lines)
        sys.stdout.flush()
    elif lines is not None:
        output.out.print(lines)


def _plain(*lines: str) -> str:
    return "".join(f"{line}\n" for line in lines)


def _render(result: Renderable, output: Output) -> RenderableType | str | None:
    rich = output.rich
    match result:
        case None | ApplyResult() | ThemeUpdateResult():
            # a save and an apply report on stderr, with the progress
            return None
        case str():
            return result
        case GenResult():
            return _plain(*result.themes)
        case ExportResult():
            return _plain(result.path)
        case ThemeListResult():
            return (
                _theme_list(result)
                if rich
                else _plain(*(t.name for t in result.themes))
            )
        case NameListResult():
            return _name_list(result) if rich else _plain(*result.names)
        # `pimp` asks for one style or palette
        case StylesResult(styles=named) | PalettesResult(palettes=named):
            [content] = named.values()
            return _yaml(content)
        case BaseStyleResult():
            return _yaml(result.style)
        case ThemeFileResult():
            return _yaml(result.file)
        case ThemeFiltersResult():
            return _yaml(result.model_dump(exclude={"kind"}))
        case ModuleListResult():
            return _module_list(result, rich)
        case ThemeShowResult():
            return _theme_show(result, output) if rich else _theme_show_plain(result)
        case InfoResult():
            return _info(result) if rich else _info_plain(result)
        case DaemonStatus():
            return _daemon(result) if rich else _daemon_plain(result)
        case DaemonPairing():
            return _pairing(result, output.out.width) if rich else _plain(result.link)
        case CompletionsInstalled():
            lines = [f"wrote {result.path}"]
            if result.rc_line:
                lines.append(f"add this line to your rc file:\n    {result.rc_line}")
            if result.removed_old:
                lines.append("removed the old script in the oh-my-zsh cache")
            return _plain(*lines)
    return _plain(str(result))


def _yaml(content: dict[str, Any]) -> str:
    """YAML that the command which writes the content reads back."""
    import yaml

    # a Windows pipe has the code page's encoding, which nothing reads back as
    # YAML: escapes keep the text ASCII there
    utf8 = sys.stdout.encoding.lower().replace("-", "") == "utf8"
    return yaml.safe_dump(
        content, sort_keys=False, allow_unicode=utf8, width=float("inf")
    )


def _theme_list(result: ThemeListResult) -> RenderableType:
    table = Table(box=None, pad_edge=False, header_style="bold dim")
    table.add_column("theme")
    table.add_column("modes", style="cyan")
    table.add_column("tags", style="dim")
    for theme in result.themes:
        current = theme.name == result.current
        table.add_row(
            Text(
                f"{theme.name} *" if current else theme.name,
                style="bold" if current else "",
            ),
            " ".join(theme.modes),
            ", ".join(theme.tags),
        )
    count = len(result.themes)
    return Group(table, Text(f"{count} theme{'' if count == 1 else 's'}", style="dim"))


def _name_list(result: NameListResult) -> RenderableType:
    if not result.names:
        return Text(f"no {result.of}s", style="dim")
    return Text("\n").join(
        Text(f"{name} *", style="bold") if name == result.current else Text(name)
        for name in result.names
    )


def _module_list(result: ModuleListResult, rich: bool) -> RenderableType | str:
    def status(enabled: bool, compatible: bool) -> str:
        state = "enabled" if enabled else "disabled"
        return state if compatible else f"{state}, incompatible"

    if not rich:
        return _plain(
            *(
                f"{m.name}\t{status(m.enabled, m.compatible)}\t{m.origin}"
                for m in result.modules
            )
        )

    table = Table(box=None, pad_edge=False, header_style="bold dim")
    table.add_column("module")
    table.add_column("status")
    table.add_column("origin", style="dim")
    for module in result.modules:
        style = "green" if module.enabled else "dim"
        if not module.compatible:
            style = "yellow"
        state = status(module.enabled, module.compatible)
        table.add_row(module.name, Text(state, style=style), module.origin)
    enabled = sum(m.enabled for m in result.modules)
    return Group(
        table, Text(f"{len(result.modules)} modules, {enabled} enabled", style="dim")
    )


def palette_table(colors: list[PaletteColor]) -> RenderableType:
    """
    The palette's bg and fg pairs, then its 16 terminal colors, each block
    above its hex value. Fits in 80 columns.

    Args:
        colors (list[PaletteColor]): Colors from `palette_colors`.

    Returns:
        RenderableType: The swatches.
    """
    by_name = {color.name: color for color in colors}

    pairs = Table.grid(padding=(0, 1))
    pairs.add_column(style="dim", min_width=9)
    for pair in ("normal", "primary", "secondary"):
        bg, fg = by_name.get(f"{pair}.bg"), by_name.get(f"{pair}.fg")
        if bg and fg:
            sample = Text(" Aa ", style=f"{fg.hex} on {bg.hex}")
            pairs.add_row(pair, sample, f"{bg.hex} bg", f"{fg.hex} fg")

    term = Table.grid(padding=(0, 1))
    term.add_column(style="dim", min_width=9)
    for start in (0, 8):
        row = [
            c for i in range(start, start + 8) if (c := by_name.get(f"term.color{i}"))
        ]
        if len(row) == 8:
            term.add_row(
                f"term {start}-{start + 7}",
                *(Text("       ", style=f"on {color.hex}") for color in row),
            )
            term.add_row("", *(Text(color.hex, style="dim") for color in row))
    return Group(pairs, term)


def _palette_strip(colors: list[PaletteColor]) -> Text:
    return Text("").join(
        Text("  ", style=f"on {c.hex}") for c in colors if c.name.startswith("term.")
    )


def _theme_show(result: ThemeShowResult, output: Output) -> RenderableType:
    parts: list[RenderableType] = []
    if output.images:
        from pimpmyrice.cli.image import terminal_image

        width = min(output.out.width, 60)
        image = terminal_image(Path(result.wallpaper), width)
        if image is not None:
            parts.append(image)

    title = Text(result.name, style="bold")
    title += Text(f" {result.mode}", style="cyan")
    if result.current:
        title += Text("  current", style="dim")
    parts.append(title)

    details = Table(box=None, pad_edge=False, show_header=False)
    details.add_column(style="dim")
    details.add_column(overflow="fold")
    details.add_row("modes", " ".join(result.modes))
    details.add_row("tags", ", ".join(result.tags) or "-")
    details.add_row("styles", ", ".join(result.styles) or "-")
    details.add_row("wallpaper", result.wallpaper)
    parts.append(details)
    if result.palette:
        parts.append(palette_table(result.palette))
    return Group(*parts)


def _theme_show_plain(result: ThemeShowResult) -> str:
    return _plain(
        f"name: {result.name}",
        f"mode: {result.mode}",
        f"modes: {' '.join(result.modes)}",
        f"tags: {' '.join(result.tags)}",
        f"styles: {' '.join(result.styles)}",
        f"wallpaper: {result.wallpaper}",
        *(f"{color.name}: {color.hex}" for color in result.palette),
    )


def _duration(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _daemon_line(status: DaemonStatus) -> str:
    login = ", starts at login" if status.login else ""
    if not status.running:
        return f"not running{login}"
    parts = [f"running, pid {status.pid}" if status.pid else "running"]
    if status.host is not None and status.port is not None:
        parts.append(f"on {status.host}:{status.port}")
    if status.uptime is not None:
        parts.append(f"up {_duration(status.uptime)}")
    if status.version:
        parts.append(f"pimpmyrice {status.version}")
    return ", ".join(parts) + login


def _daemon(status: DaemonStatus) -> RenderableType:
    return Text(_daemon_line(status), style="green" if status.running else "dim")


def _daemon_plain(status: DaemonStatus) -> str:
    return _plain(
        f"running: {str(status.running).lower()}",
        f"login: {str(status.login).lower()}",
        *(
            f"{field}: {value}"
            for field, value in (
                ("pid", status.pid),
                ("host", status.host),
                ("port", status.port),
                ("version", status.version),
                ("uptime", None if status.uptime is None else round(status.uptime)),
            )
            if value is not None
        ),
    )


def _pairing(result: DaemonPairing, width: int) -> RenderableType:
    try:
        code = qr_code(result.link)
        hint = "scan it in the app, or paste the link"
    except ImportError:
        # segno comes with the daemon extra; some packages leave it out
        code = Text()
        hint = "paste the link in the app, or install segno for a QR code"
    columns = len(code.plain.split("\n", 1)[0])
    if columns > width:
        # a wrapped code does not scan
        code = Text()
        hint = (
            "paste the link in the app, or widen the terminal to "
            f"{columns} columns for a QR code"
        )
    return Group(code, Text(result.link), Text(hint, style="dim"))


def qr_code(data: str) -> Text:
    """
    A QR code in half blocks, two modules to a character.

    Its colors are fixed, black on white, because scanners need dark modules
    on a light ground and a terminal's colors can be anything.

    Args:
        data (str): What the code holds.

    Returns:
        Text: The code, with its quiet zone.

    Raises:
        ImportError: Without segno, from the daemon extra.
    """
    import segno

    rows = [list(row) for row in segno.make_qr(data).matrix_iter(border=4)]
    if len(rows) % 2:
        rows.append([0] * len(rows[0]))
    blocks = {(1, 1): "█", (1, 0): "▀", (0, 1): "▄", (0, 0): " "}
    lines = [
        "".join(blocks[(top, bottom)] for top, bottom in zip(upper, lower))
        for upper, lower in zip(rows[::2], rows[1::2])
    ]
    return Text("\n".join(lines), style="#000000 on #ffffff")


def _info(result: InfoResult) -> RenderableType:
    table = Table(box=None, pad_edge=False, show_header=False)
    table.add_column(style="dim")
    # a long config path wraps instead of ending in an ellipsis
    table.add_column(overflow="fold")
    table.add_row("theme", Text(result.theme or "none", style="bold"))
    table.add_row("mode", result.mode)
    if result.palette:
        table.add_row("palette", _palette_strip(result.palette))
    table.add_row("themes", str(result.themes))
    table.add_row("modules", f"{result.modules}, {result.enabled_modules} enabled")
    table.add_row("daemon", _daemon(result.daemon))
    table.add_row("config", result.config_dir)
    table.add_row("version", f"pimpmyrice {result.version}")
    return table


def _info_plain(result: InfoResult) -> str:
    return _plain(
        f"theme: {result.theme or ''}",
        f"mode: {result.mode}",
        f"themes: {result.themes}",
        f"modules: {result.modules}",
        f"enabled_modules: {result.enabled_modules}",
        f"daemon: {_daemon_line(result.daemon)}",
        f"config_dir: {result.config_dir}",
        f"version: {result.version}",
    )

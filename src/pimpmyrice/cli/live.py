"""
Show the modules of an apply as they run, then one summary line.

The display reads progress events, wherever the apply runs, and takes over
the log records of modules while it shows: they appear under their module
with -v, and after the summary for modules that failed.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from rich.console import Console, ConsoleOptions, RenderResult
from rich.live import Live
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from pimpmyrice.progress import ModuleProgress
from pimpmyrice.results import ApplyResult

_ICONS = {"finished": ("✓", "green"), "failed": ("✗", "red"), "skipped": ("-", "dim")}


@dataclass
class _Row:
    started: float
    status: str = "started"
    elapsed: float = 0.0
    logs: list[tuple[int, str]] = field(default_factory=list)

    def seconds(self) -> float:
        if self.status == "started":
            return time.monotonic() - self.started
        return self.elapsed


class _CaptureModuleLogs(logging.Filter):
    """Keep module records off the console, in their module's row."""

    def __init__(self, display: ApplyDisplay) -> None:
        super().__init__()
        self._display = display

    def filter(self, record: logging.LogRecord) -> bool:
        module = getattr(record, "module_name", None)
        if not module:
            return True
        row = self._display.rows.get(module)
        if row is None:
            return True
        row.logs.append((record.levelno, record.getMessage()))
        return False


class ApplyDisplay:
    """
    A progress sink that draws a live list of modules on stderr.

    It does nothing until the first event, and nothing at all when stderr is
    not a terminal: then only the summary line prints.
    """

    def __init__(self, err: Console, handler: logging.Handler, verbose: bool) -> None:
        self.rows: dict[str, _Row] = {}
        self._err = err
        self._handler = handler
        self._verbose = verbose
        self._interactive = err.is_terminal
        self._filter = _CaptureModuleLogs(self)
        self._live: Live | None = None

    def __call__(self, event: ModuleProgress) -> None:
        if event.status == "started":
            self.rows[event.module] = _Row(started=time.monotonic())
        else:
            row = self.rows.setdefault(event.module, _Row(started=time.monotonic()))
            row.status = event.status
            row.elapsed = event.elapsed

        if self._interactive and self._live is None:
            self._handler.addFilter(self._filter)
            self._live = Live(
                self,
                console=self._err,
                refresh_per_second=10,
                transient=not self._verbose,
                # pimp moves stdout while a command runs; Live would restore
                # the moved one when it stops, after pimp put stdout back
                redirect_stdout=False,
            )
            self._live.start()

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        done = sum(row.status != "started" for row in self.rows.values())
        yield Text(f"applying: {done}/{len(self.rows)} modules", style="dim")

        # running modules first, so a slow one stays in view
        order = {"started": 0, "failed": 1, "skipped": 2, "finished": 3}
        rows = sorted(
            self.rows.items(), key=lambda item: (order[item[1].status], item[0])
        )
        room = max(1, (options.height or console.height) - 2)
        table = Table.grid(padding=(0, 1))
        shown = 0
        for name, row in rows:
            if shown >= room and not self._verbose:
                break
            icon = (
                Spinner("dots", style="cyan")
                if row.status == "started"
                else Text(*_ICONS[row.status])
            )
            table.add_row(icon, name, Text(f"{row.seconds():.1f}s", style="dim"))
            if self._verbose:
                for _, message in row.logs:
                    table.add_row("", Text(message, style="dim"), "")
            shown += 1
        yield table
        if shown < len(rows):
            yield Text(f"... {len(rows) - shown} more", style="dim")

    def finish(self, result: ApplyResult | None) -> None:
        """
        Replace the list with a summary line, then the failed modules' logs.

        Args:
            result (ApplyResult | None): The apply, or None when it raised.

        Returns:
            None
        """
        if self._live is not None:
            self._live.stop()
            self._live = None
            self._handler.removeFilter(self._filter)

        if result is not None:
            self._err.print(summary(result))

        for name, row in sorted(self.rows.items()):
            if row.status != "failed" or not row.logs:
                continue
            self._err.print(Text(f"{name}:", style="bold red"))
            for level, message in row.logs:
                if level >= logging.WARNING or self._verbose:
                    self._err.print(Text(f"  {message}"))


def summary(result: ApplyResult) -> Text:
    """
    One line for an apply: the theme, the module count, the time, failures.

    Args:
        result (ApplyResult): The apply.

    Returns:
        Text: The line.
    """
    failed = [m.name for m in result.failed]
    skipped = sum(m.status == "skipped" for m in result.modules)
    count = len(result.modules)
    # apply_theme keeps the current theme when no module finished
    applied = not failed or any(m.status == "finished" for m in result.modules)
    line = Text("✗ " if failed else "✓ ", style="red" if failed else "green")
    line += Text(f"{result.theme} {result.mode}", style="bold")
    line += Text(
        f" {'applied' if applied else 'not applied'}: "
        f"{count} module{'' if count == 1 else 's'} in {result.elapsed:.2f}s"
    )
    if skipped:
        line += Text(f", {skipped} skipped", style="dim")
    if failed:
        line += Text(f", {len(failed)} failed: {', '.join(failed)}", style="red")
    return line

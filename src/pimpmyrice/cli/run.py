"""
Run what the command line asked for, render its result, pick the exit code.

Exit codes: 0 for success, 1 for a command that failed or logged an error,
2 for a usage error.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

from cyclopts.exceptions import CycloptsError
from rich.console import Console

from pimpmyrice import commands as c
from pimpmyrice.cli.live import ApplyDisplay
from pimpmyrice.cli.local import Local, run_local
from pimpmyrice.cli.render import Output, Renderable, render
from pimpmyrice.dispatch import dispatch
from pimpmyrice.logger import set_up_logging
from pimpmyrice.results import ApplyResult, GenResult

log = logging.getLogger(__name__)

EXIT_FAILED = 1
EXIT_USAGE = 2


class ErrorCounter(logging.Handler):
    """Count ERROR and higher records, replayed ones included."""

    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.ERROR:
            self.count += 1


def usage_error(error: CycloptsError, as_json: bool) -> int:
    """
    Report a usage error.

    Args:
        error (CycloptsError): The parse error.
        as_json (bool): Whether to print it as a JSON error on stdout.

    Returns:
        int: The usage error exit code.
    """
    if as_json:
        _print_json_error(str(error))
    else:
        from cyclopts.panel import CycloptsPanel

        Console(stderr=True).print(CycloptsPanel(error))
    return EXIT_USAGE


def _print_json_error(message: str) -> None:
    sys.stdout.write(json.dumps({"error": {"message": message}}) + "\n")
    sys.stdout.flush()


def confirm_delete(command: c.Command, output: Output) -> None:
    """
    Ask before a delete. Without a terminal, a delete needs --yes.

    Args:
        command (Command): The command about to run.
        output (Output): The global options and consoles.

    Raises:
        Exception: If the user declines, or there is no terminal to ask in.
    """
    match command:
        case c.ThemeDelete():
            what = f'theme "{command.theme}"'
        case c.ModuleDelete():
            plural = "module" if len(command.modules) == 1 else "modules"
            what = f"{plural} " + ", ".join(f'"{m}"' for m in command.modules)
        case _:
            return
    if output.yes:
        return
    if not sys.stdin.isatty():
        raise Exception(f"not deleting {what}: pass --yes to delete without a terminal")
    answer = output.err.input(f"delete {what}? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        raise Exception("cancelled")


def _applied(result: Renderable) -> ApplyResult | None:
    if isinstance(result, ApplyResult):
        return result
    if isinstance(result, GenResult):
        return result.applied
    return None


def launch(app: Any, tokens: tuple[str, ...], output: Output) -> int:
    """
    Parse a command line, run it and render its result.

    Args:
        app (App): The cyclopts app.
        tokens (tuple[str, ...]): The arguments after the global options.
        output (Output): The global options and consoles.

    Returns:
        int: The exit code.
    """
    handler = set_up_logging(
        output.err, logging.DEBUG if output.verbose else logging.INFO
    )
    try:
        planned = app(tokens)
    except CycloptsError as e:
        return usage_error(e, output.json)
    if planned is None:
        # help or the version
        return 0

    errors = ErrorCounter()
    logging.getLogger().addHandler(errors)
    display: ApplyDisplay | None = None
    try:
        result: Renderable
        if isinstance(planned, Local):
            result = run_local(planned, output.verbose)
        else:
            confirm_delete(planned, output)
            if not output.json:
                display = ApplyDisplay(output.err, handler, output.verbose)
            result = asyncio.run(dispatch(planned, display or (lambda _: None)))
            if display is not None:
                display.finish(_applied(result))
                display = None
        render(result, output)
    except Exception as e:
        if display is not None:
            display.finish(None)
        log.debug("exception:", exc_info=e)
        log.error(str(e))
        if output.json:
            _print_json_error(str(e))
        return EXIT_FAILED
    except BaseException:
        if display is not None:
            display.finish(None)
        raise
    finally:
        logging.getLogger().removeHandler(errors)

    return EXIT_FAILED if errors.count else 0

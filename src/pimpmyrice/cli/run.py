"""
Run what the command line asked for, render its result, pick the exit code.

Exit codes: 0 for success, 1 for a command that failed or logged an error,
2 for a usage error.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import sys
from contextlib import contextmanager, redirect_stdout
from typing import Any, Iterator

from cyclopts.exceptions import CycloptsError
from pydantic import BaseModel
from rich.console import Console

from pimpmyrice import commands as c
from pimpmyrice.cli.live import ApplyDisplay
from pimpmyrice.cli.local import Local, run_local
from pimpmyrice.cli.render import Output, Renderable, render
from pimpmyrice.dispatch import dispatch
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.logger import set_up_logging
from pimpmyrice.results import ApplyResult, GenResult

log = logging.getLogger(__name__)

EXIT_FAILED = 1
EXIT_USAGE = 2


class ErrorLog(logging.Handler):
    """Keep the ERROR and higher records, replayed ones included."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        module = getattr(record, "module_name", None)
        message = record.getMessage()
        self.messages.append(f"[{module}] {message}" if module else message)


class _CurrentStderr(io.TextIOBase):
    """Writes to sys.stderr as it is at each write, such as Rich Live's proxy."""

    def write(self, text: str) -> int:
        return sys.stderr.write(text)

    def flush(self) -> None:
        sys.stderr.flush()


@contextmanager
def stdout_to_stderr() -> Iterator[None]:
    """
    Send what a running command writes to stdout to stderr instead.

    Module actions run in this process when no daemon runs, and their
    print() calls and child processes would mix with the result. The file
    descriptor moves too, for the child processes.
    """
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)
    try:
        # print() goes above the live display, which replaces sys.stderr
        with redirect_stdout(_CurrentStderr()):
            yield
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)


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


def _print_json_error(message: str, result: Renderable = None) -> None:
    data: dict[str, Any] = {"error": {"message": message}}
    if isinstance(result, BaseModel):
        # what the command produced before it failed, such as an apply report
        data["result"] = result.model_dump(mode="json")
    sys.stdout.write(json.dumps(data, indent=2) + "\n")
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
        case c.StyleDelete():
            what = f'style "{command.name}"'
        case c.PaletteDelete():
            what = f'palette "{command.name}"'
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
    errors = ErrorLog()
    logging.getLogger().addHandler(errors)
    display: ApplyDisplay | None = None
    try:
        # inside the try: a command function can fail to read a file
        planned = app(tokens)
        if planned is None:
            # help or the version
            return 0
        result: Renderable
        if isinstance(planned, Local):
            result = run_local(planned, output.verbose)
        else:
            confirm_delete(planned, output)
            if not output.json:
                display = ApplyDisplay(output.err, handler, output.verbose)
            with stdout_to_stderr():
                result = asyncio.run(dispatch(planned, display or (lambda _: None)))
            if display is not None:
                display.finish(_applied(result))
                display = None
        if output.json and errors.messages:
            # the command logged errors on the way, such as an unknown theme
            # among several, or modules that failed in an apply
            _print_json_error("\n".join(errors.messages), result)
            return EXIT_FAILED
        render(result, output)
    except CycloptsError as e:
        return usage_error(e, output.json)
    except Exception as e:
        failed = e.result if isinstance(e, CommandFailed) else None
        if display is not None:
            display.finish(_applied(failed))
        log.debug("exception:", exc_info=e)
        log.error(str(e))
        if output.json:
            _print_json_error(str(e), failed)
        return EXIT_FAILED
    except BaseException:
        if display is not None:
            display.finish(None)
        raise
    finally:
        logging.getLogger().removeHandler(errors)

    return EXIT_FAILED if errors.messages else 0

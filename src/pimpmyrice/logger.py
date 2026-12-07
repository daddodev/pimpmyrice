import logging
from contextvars import ContextVar
from typing import Any

from rich.console import Console
from rich.logging import RichHandler

request_id: ContextVar[str] = ContextVar("request_id", default="request-none")
current_module: ContextVar[str] = ContextVar("current_module", default="")


class ContextFilter(logging.Filter):
    """Inject request and module context into log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        if not hasattr(record, "module_name"):
            record.module_name = current_module.get()
        return True


class ModuleFormatter(logging.Formatter):
    """Formatter that prefixes messages with module name when available."""

    def format(self, record: logging.LogRecord) -> str:
        base_format = "%(message)s"
        if hasattr(record, "module_name") and record.module_name:
            base_format = f"[%(module_name)s] {base_format}"
        formatter = logging.Formatter(base_format)
        return formatter.format(record)


def logrecord_to_dict(log_record: logging.LogRecord) -> dict[str, Any]:
    """
    Turn a LogRecord into JSON-safe data for transport.

    Args:
        log_record (logging.LogRecord): Record to serialize.

    Returns:
        dict[str, Any]: The record's fields, for `logrecord_from_dict`.
    """
    msg = log_record.getMessage()
    if log_record.exc_info:
        msg += "\r\ncheck server logs for more information"

    log_dict = {
        "name": log_record.name,
        "level": log_record.levelno,
        "pathname": log_record.pathname,
        "lineno": log_record.lineno,
        "msg": msg,
        "func": log_record.funcName,
        "sinfo": log_record.stack_info,
        "module_name": log_record.module_name
        if hasattr(log_record, "module_name")
        else None,
    }

    return log_dict


def logrecord_from_dict(log_dict: dict[str, Any]) -> logging.LogRecord:
    """
    Build a LogRecord from a dict made by `logrecord_to_dict`.

    Args:
        log_dict (dict[str, Any]): Decoded LogRecord data.

    Returns:
        logging.LogRecord: Reconstructed record.
    """
    log_record = logging.LogRecord(
        name=str(log_dict.get("name", "")),
        level=int(log_dict.get("level", logging.INFO)),
        pathname=str(log_dict.get("pathname", "")),
        lineno=int(log_dict.get("lineno", 0)),
        msg=log_dict.get("msg"),
        args=(),
        exc_info=None,
        func=log_dict.get("func"),
        sinfo=log_dict.get("sinfo"),
    )

    log_record.__dict__["module_name"] = log_dict.get("module_name")

    return log_record


def set_up_logging(
    console: Console | None = None, level: int = logging.INFO
) -> RichHandler:
    """
    Log to stderr through Rich, with the request and module context.

    `pimp` and the daemon call this once at start. Importing pimpmyrice
    configures nothing.

    Args:
        console (Console | None): Console to log to. Defaults to a new one on
            stderr.
        level (int): Root logger level. Defaults to INFO.

    Returns:
        RichHandler: The installed handler.
    """
    handler = RichHandler(
        console=console or Console(stderr=True),
        rich_tracebacks=True,
        tracebacks_show_locals=False,
        show_path=False,
        show_time=False,
    )
    handler.setFormatter(ModuleFormatter())
    handler.addFilter(ContextFilter())

    root = logging.getLogger()
    # a second call replaces the first one's handler and keeps any other
    for old in root.handlers[:]:
        if isinstance(old, RichHandler):
            root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)
    return handler

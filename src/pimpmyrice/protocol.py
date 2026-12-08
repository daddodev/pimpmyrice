"""
The events the daemon streams back while it runs a command.

Each event is one JSON object on its own line. A stream starts with `hello`,
carries `log` and `progress` events, and ends with `result` or `error`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, TypeAdapter

from pimpmyrice.progress import ModuleProgress
from pimpmyrice.results import Result


class Hello(BaseModel):
    """The daemon's core version."""

    type: Literal["hello"] = "hello"
    version: str


class LogEvent(BaseModel):
    """A log record, as `logger.logrecord_to_dict` makes it."""

    type: Literal["log"] = "log"
    record: dict[str, Any]


class ProgressEvent(BaseModel):
    """A module's progress during an apply."""

    type: Literal["progress"] = "progress"
    progress: ModuleProgress


class ResultEvent(BaseModel):
    """The command finished. `result` is None for commands without one."""

    type: Literal["result"] = "result"
    result: Result | None


class ErrorEvent(BaseModel):
    """The command failed, with what it produced before failing, if anything."""

    type: Literal["error"] = "error"
    message: str
    result: Result | None = None


Event = Annotated[
    Hello | LogEvent | ProgressEvent | ResultEvent | ErrorEvent,
    Field(discriminator="type"),
]

_event_adapter: TypeAdapter[Event] = TypeAdapter(Event)


def encode(event: Event) -> bytes:
    """
    Encode an event as one line of JSON.

    Args:
        event (Event): The event.

    Returns:
        bytes: The JSON object and a newline.
    """
    return event.model_dump_json().encode() + b"\n"


class EventDecoder:
    """
    Decode a stream of events from chunks of bytes.

    A chunk can end in the middle of an event or hold several. JSON escapes
    newlines inside strings, and UTF-8 never uses the newline byte inside a
    character, so each newline byte ends an event.
    """

    def __init__(self) -> None:
        self._buffer = b""

    def feed(self, chunk: bytes) -> list[Event]:
        """
        Add a chunk and return the events it completes.

        Args:
            chunk (bytes): The next bytes of the stream.

        Returns:
            list[Event]: The complete events, in order.
        """
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        return [_event_adapter.validate_json(line) for line in lines if line.strip()]

    def close(self) -> None:
        """
        Check that the stream did not stop inside an event.

        Raises:
            Exception: If bytes after the last newline remain.
        """
        if self._buffer.strip():
            raise Exception("the daemon sent an incomplete event")

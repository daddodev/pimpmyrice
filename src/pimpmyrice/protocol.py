"""
The bodies of the daemon's `/v1` routes, other than the events of
`GET /v1/events`: a command request, the events the daemon streams back
while it runs the command, the answers of `GET /v1/hello` and
`POST /v1/uploads`, and the error body.

Each event is one JSON object on its own line. A stream starts with `hello`,
carries `queued`, `log` and `progress` events, and ends with `result` or
`error`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, TypeAdapter

from pimpmyrice.commands import Command
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.results import Result


class CommandRequest(BaseModel):
    """
    The body of `POST /v1/command`: a command and who sends it.

    `pimp` sends its core version too, and the daemon refuses a command from
    another one. The command is validated only once the versions match, so
    a command that another version added gets the restart hint, not a 422.
    The app checks `/v1/hello` instead.
    """

    # kept as sent; the JSON Schema says what it holds
    command: Annotated[
        dict[str, Any], BeforeValidator(lambda v: v, json_schema_input_type=Command)
    ]
    source: Literal["cli", "app"] = "app"
    version: str | None = None


class Hello(BaseModel):
    """The daemon's core version."""

    type: Literal["hello"] = "hello"
    version: str


class QueuedEvent(BaseModel):
    """The command waits for these commands, the running one first."""

    type: Literal["queued"] = "queued"
    ahead: list[str]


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


# a type statement, so schemas/api-v1.json names the union
type CommandEvent = Annotated[
    Hello | QueuedEvent | LogEvent | ProgressEvent | ResultEvent | ErrorEvent,
    Field(discriminator="type"),
]

# the prefixes this daemon serves, `/v1`
API_VERSIONS = [1]

# how `gen` names an image sent to `POST /v1/uploads`; the daemon's command
# route replaces it with the file
UPLOAD_PREFIX = "upload:"


class DaemonHello(BaseModel):
    """What `GET /v1/hello` returns."""

    # the core version
    version: str
    api: list[int]
    # nothing runs or waits in the queue
    idle: bool


class Upload(BaseModel):
    """What `POST /v1/uploads` returns: `gen` takes the image as `upload:<id>`."""

    id: str


class ApiError(BaseModel):
    """The body of an error response."""

    error: str
    # the API versions this daemon serves, only on a 404
    api: list[int] | None = Field(default=None, exclude_if=lambda v: v is None)


_event_adapter: TypeAdapter[CommandEvent] = TypeAdapter(CommandEvent)


def encode(event: CommandEvent) -> bytes:
    """
    Encode an event as one line of JSON.

    Args:
        event (CommandEvent): The event.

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

    def feed(self, chunk: bytes) -> list[CommandEvent]:
        """
        Add a chunk and return the events it completes.

        Args:
            chunk (bytes): The next bytes of the stream.

        Returns:
            list[CommandEvent]: The complete events, in order.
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

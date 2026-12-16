"""
The JSON Schema of the daemon's `/v1` API. The app generates its TypeScript
types from it with json-schema-to-typescript.

`schemas/api-v1.json` holds it, and `tests/test_api_schema.py` fails when
the file differs, so each change to the API shows in review. After changing
a command, a result, an event or another body of a route, write it again:

    uv run python -m pimpmyrice.daemon.api_schema > schemas/api-v1.json
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import TypeAdapter
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode
from pydantic_core import core_schema

from pimpmyrice.daemon.api import ApiError, Upload
from pimpmyrice.daemon.event_log import Activity, DaemonEvent
from pimpmyrice.protocol import CommandEvent, CommandRequest, DaemonHello
from pimpmyrice.schemas import require_tags, schema_nodes

DESCRIPTION = """\
The daemon's `/v1` API. Each property of the root names a message and \
where it travels; the root is not a message.

Every route needs the token as `Authorization: Bearer <token>`. \
`GET /v1/events`, the wallpaper route and `GET /v1/uploads/{id}` also take it \
as `?token=`.

- `POST /v1/command` takes a `command_request` and answers with NDJSON, one \
`command_event` per line: `hello` first, then `queued`, `log` and \
`progress`, and `result` or `error` last.
- `GET /v1/events` streams server-sent events. Each has the id \
`<daemon start time>-<n>` and a `daemon_event` as data. A client that \
reconnects with `Last-Event-ID` gets the events it missed, or `resync` when \
the daemon no longer has them.
- `GET /v1/hello` answers with a `hello`.
- `GET /v1/activity` answers with an `activity`: the last 100 \
state-changing commands the daemon ran, previews left out, oldest first, \
with the errors each logged and what each acted on. The daemon keeps them \
in its cache folder across restarts.
- `GET /v1/themes/{name}/wallpaper?mode=<mode>&size=thumb|full` answers \
with the image, its `ETag` and `Last-Modified`, or with 304 and no body when \
`If-None-Match` names its `ETag`.
- `POST /v1/uploads` takes a raw `image/*` or `application/zip` body up to \
50 MB and answers 201 with an `upload`. Commands name it as `upload:<id>`: \
the images of `gen`, the wallpaper paths of `theme update`, \
`theme preview` and the `file` of `theme dict`, the `image` of `palette generate`, and the share file of \
`theme import`. It goes after an hour unused.
- `GET /v1/uploads/{id}` answers with the uploaded file.
- `GET /v1/archives/{id}` answers with the .zip of an `archive` result, as \
an attachment named after its `filename`, for an hour after the command.
- `POST /v1/shutdown` takes no body and answers 202 with none. The daemon \
then exits as it does on SIGTERM: it ends the waiting commands and the \
running one, with its module commands. `pimp daemon stop` sends it on \
Windows, which has no SIGTERM.

A route answers an error with an `error` body. An unknown path gets 404 with \
the API versions the daemon serves. A request from an unknown Origin or \
Host gets 403, and a body whose `Content-Type` is not `application/json`, \
or not `image/*` or `application/zip` on `/v1/uploads`, gets 415, both in plain text. A command \
body that is not valid JSON gets 422 with an `error` body.

New commands, event types and optional fields can appear within `/v1`. \
Clients ignore event types they do not know.\
"""

# the properties of the root, with the type and mode of each
_MESSAGES: list[tuple[str, Any, JsonSchemaMode]] = [
    ("command_request", CommandRequest, "validation"),
    ("command_event", CommandEvent, "serialization"),
    ("daemon_event", DaemonEvent, "serialization"),
    ("hello", DaemonHello, "serialization"),
    ("activity", Activity, "serialization"),
    ("upload", Upload, "serialization"),
    ("error", ApiError, "serialization"),
]


class _Generator(GenerateJsonSchema):
    """
    Marks every field the daemon sends as required, since it sends defaults
    too.
    """

    def field_is_required(
        self,
        field: core_schema.ModelField
        | core_schema.DataclassField
        | core_schema.TypedDictField,
        total: bool,
    ) -> bool:
        if self.mode == "serialization":
            return field.get("serialization_exclude_if") is None
        return super().field_is_required(field, total)


def api_schema() -> dict[str, Any]:
    """
    Build the JSON Schema of the `/v1` API.

    Returns:
        dict[str, Any]: The schema. Its root lists the messages, and
            `$defs` holds every type they use.
    """
    inputs = [(key, mode, TypeAdapter(t)) for key, t, mode in _MESSAGES]
    schemas, definitions = TypeAdapter.json_schemas(inputs, schema_generator=_Generator)
    # json-schema-to-typescript turns each property title into a type alias
    for node in schema_nodes(definitions):
        if node.get("type") == "object":
            for prop in node.get("properties", {}).values():
                prop.pop("title", None)
    require_tags(definitions)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ApiV1",
        "description": DESCRIPTION,
        "type": "object",
        # Only references: json-schema-to-typescript would inline a union
        # whose reference carries a description.
        "properties": {key: schemas[(key, mode)] for key, _, mode in _MESSAGES},
        "required": [key for key, *_ in _MESSAGES],
        **definitions,
    }


def render() -> str:
    """
    The schema as `schemas/api-v1.json` holds it.

    Returns:
        str: Indented JSON with a final newline.
    """
    return json.dumps(api_schema(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    print(render(), end="")

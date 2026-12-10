"""
The JSON Schema of the daemon's `/v1` API. The app generates its TypeScript
types from it with json-schema-to-typescript.

`schemas/api-v1.json` holds it, and `tests/test_api_schema.py` fails when
the file differs, so each change to the API shows in review. After changing
a command, a result, an event or another body of a route, write it again:

    uv run python -m pimpmyrice.api_schema > schemas/api-v1.json
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from pydantic import TypeAdapter
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode
from pydantic_core import core_schema

from pimpmyrice.daemon.event_log import DaemonEvent
from pimpmyrice.protocol import (
    ApiError,
    CommandEvent,
    CommandRequest,
    DaemonHello,
    Upload,
)

DESCRIPTION = """\
The daemon's `/v1` API. Each property of the root names a message and \
where it travels; the root is not a message.

Every route needs the token as `Authorization: Bearer <token>`. \
`GET /v1/events` and the wallpaper route also take it as `?token=`.

- `POST /v1/command` takes a `command_request` and answers with NDJSON, one \
`command_event` per line: `hello` first, then `queued`, `log` and \
`progress`, and `result` or `error` last.
- `GET /v1/events` streams server-sent events. Each has the id \
`<daemon start time>-<n>` and a `daemon_event` as data. A client that \
reconnects with `Last-Event-ID` gets the events it missed, or `resync` when \
the daemon no longer has them.
- `GET /v1/hello` answers with a `hello`.
- `GET /v1/themes/{name}/wallpaper?mode=<mode>&size=thumb|full` answers \
with the image, its `ETag` and `Last-Modified`.
- `POST /v1/uploads` takes a raw `image/*` body up to 50 MB and answers 201 \
with an `upload`.

A route answers an error with an `error` body. An unknown path gets 404 with \
the API versions the daemon serves. A request from an unknown Origin or \
Host gets 403, and a body that is not JSON, or not an image on \
`/v1/uploads`, gets 415, both in plain text.

New commands, event types and optional fields can appear within `/v1`. \
Clients ignore event types they do not know.\
"""

# the properties of the root, with the type and mode of each
_MESSAGES: list[tuple[str, Any, JsonSchemaMode]] = [
    ("command_request", CommandRequest, "validation"),
    ("command_event", CommandEvent, "serialization"),
    ("daemon_event", DaemonEvent, "serialization"),
    ("hello", DaemonHello, "serialization"),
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


def _objects(node: Any) -> Iterator[dict[str, Any]]:
    """Every object schema in a JSON value."""
    if isinstance(node, list):
        for item in node:
            yield from _objects(item)
    elif isinstance(node, dict):
        if node.get("type") == "object" or "oneOf" in node:
            yield node
        for value in node.values():
            yield from _objects(value)


def _union_models(
    union: dict[str, Any], definitions: dict[str, Any]
) -> Iterator[dict[str, Any]]:
    """The models of a tagged union, through the unions it holds."""
    for choice in union["oneOf"]:
        model = definitions[choice["$ref"].removeprefix("#/$defs/")]
        if "oneOf" in model:
            yield from _union_models(model, definitions)
        else:
            yield model


def _tidy(definitions: dict[str, Any]) -> None:
    """
    Fit the definitions to json-schema-to-typescript and to what the daemon
    reads.

    A property keeps no title: json-schema-to-typescript would turn each
    into a type alias. The tag of a tagged union is required in each of its
    models, even where the model has a default for it: pydantic needs it to
    pick the model.
    """
    for node in _objects(definitions):
        for prop in node.get("properties", {}).values():
            prop.pop("title", None)
        if "discriminator" in node:
            tag = node["discriminator"]["propertyName"]
            for model in _union_models(node, definitions):
                required = {tag, *model.get("required", [])}
                model["required"] = [k for k in model["properties"] if k in required]


def api_schema() -> dict[str, Any]:
    """
    Build the JSON Schema of the `/v1` API.

    Returns:
        dict[str, Any]: The schema. Its root lists the messages, and
            `$defs` holds every type they use.
    """
    inputs = [(key, mode, TypeAdapter(t)) for key, t, mode in _MESSAGES]
    schemas, definitions = TypeAdapter.json_schemas(inputs, schema_generator=_Generator)
    _tidy(definitions["$defs"])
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

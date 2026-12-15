"""
Saved theme filters, kept in `theme_filters.yaml` and shared by every client
of the daemon.

A filter's expression is opaque to core: the app parses its own tag
expression language, and core only stores the text.
"""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ValidationError, field_validator, model_validator

from pimpmyrice.utils import not_found


class ThemeFilter(BaseModel):
    """
    A named theme filter. The expression is the app's tag expression, which
    core stores without reading it.
    """

    name: str
    expression: str

    @field_validator("name")
    @classmethod
    def _strip_name(cls, name: str) -> str:
        name = name.strip()
        if not name:
            raise ValueError("filter name is empty")
        return name


class ThemeFilters(BaseModel):
    """Every saved filter, and the one the app selects first."""

    filters: list[ThemeFilter] = []
    default: str | None = None

    @model_validator(mode="after")
    def _check_names(self) -> Self:
        names: list[str] = []
        for theme_filter in self.filters:
            if theme_filter.name in names:
                raise ValueError(f'filter "{theme_filter.name}" is defined twice')
            names.append(theme_filter.name)
        if self.default is not None and self.default not in names:
            raise ValueError(str(not_found("default filter", self.default, names)))
        return self


def validation_message(error: ValidationError) -> str:
    """
    The first error of a `ThemeFilters` validation, without pydantic's
    framing, for a short error line.

    Args:
        error (ValidationError): The error.

    Returns:
        str: Its first message.
    """
    first = error.errors()[0]
    if cause := first.get("ctx", {}).get("error"):
        return str(cause)
    location = ".".join(str(part) for part in first["loc"])
    return f"{location}: {first['msg']}" if location else first["msg"]

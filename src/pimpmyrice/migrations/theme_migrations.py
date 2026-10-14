"""
Theme migration utilities for upgrading old $var syntax to {{var}} syntax.

Migration from pre-0.5.0 to 0.5.0+:
- $variable_name → {{variable_name}}
- $color.primary → {{color.primary}}
"""

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

_REFERENCE_PATTERN = re.compile(
    r"{{.*?}}|{%.*?%}|{\#.*?\#}|"
    r"\$(?P<reference>[a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*)",
    re.DOTALL,
)


def _convert_string(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        reference = match.group("reference")
        # Existing Jinja expressions, statements, and comments stay unchanged.
        return "{{" + reference + "}}" if reference is not None else match.group(0)

    return _REFERENCE_PATTERN.sub(replace, value)


def _has_old_syntax(data: dict[str, Any]) -> bool:
    """Check if data contains $var references (not {{...}})."""

    def contains_old_ref(value: Any) -> bool:
        if isinstance(value, str):
            return _convert_string(value) != value
        elif isinstance(value, dict):
            return any(contains_old_ref(v) for v in value.values())
        elif isinstance(value, list):
            return any(contains_old_ref(v) for v in value)
        return False

    return contains_old_ref(data)


def _convert_refs_recursively(value: Any) -> Any:
    """Convert $var references to {{var}} in values."""
    if isinstance(value, str):
        return _convert_string(value)
    elif isinstance(value, dict):
        return {k: _convert_refs_recursively(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [_convert_refs_recursively(item) for item in value]
    return value


def migrate_theme_dict(data: dict[str, Any]) -> dict[str, Any] | None:
    """
    Migrate theme data from $var to {{var}} syntax.

    Returns migrated data if old syntax detected, None if already current.

    Args:
        data: Theme data with possible $var syntax.

    Returns:
        Migrated dict or None if no migration needed.
    """
    if not _has_old_syntax(data):
        return None

    migrated: dict[str, Any] = {}
    for key, value in data.items():
        if key == "modes":
            migrated[key] = {}
            for mode_name, mode_data in value.items():
                if isinstance(mode_data, dict):
                    migrated[key][mode_name] = {
                        k: _convert_refs_recursively(v) for k, v in mode_data.items()
                    }
                else:
                    migrated[key][mode_name] = mode_data
        else:
            migrated[key] = _convert_refs_recursively(value)
    return migrated


def migrate_style_dict(data: dict[str, Any]) -> dict[str, Any] | None:
    """
    Migrate style data from $var to {{var}} syntax.

    Returns migrated data if old syntax detected, None if already current.

    Args:
        data: Style data with possible $var syntax.

    Returns:
        Migrated dict or None if no migration needed.
    """
    if not _has_old_syntax(data):
        return None

    migrated: dict[str, Any] = {}
    for key, value in data.items():
        migrated[key] = _convert_refs_recursively(value)
    return migrated

"""
Theme and module migration utilities for upgrading old syntax to new format.

Theme Migration (pre-0.5.0 -> 0.5.0+):
- $variable_name → {{variable_name}}

Module Migration (pre-0.5.0 -> 0.5.0+):
- init → on_events.module_install
- pre_run → on_events.before_theme_apply
- run → on_events.theme_apply
- commands → scripts (actions wrapped in lists)
- enabled → disabled_modules in the config file

Config files (pre-0.5.0 -> 0.5.0+):
- theme.json, styles, palettes, config.json, base_style.json and module.json
  → YAML, the old file renamed to <name>.json.bak
"""

from pimpmyrice.migrations.json_migrations import (
    legacy_enabled,
    migrate_json_files,
    migrate_json_to_yaml,
    migrate_module_enabled,
)
from pimpmyrice.migrations.module_migrations import migrate_module_dict
from pimpmyrice.migrations.theme_migrations import (
    migrate_style_dict,
    migrate_theme_dict,
)

__all__ = [
    "migrate_theme_dict",
    "migrate_style_dict",
    "migrate_module_dict",
    "migrate_json_to_yaml",
    "migrate_json_files",
    "migrate_module_enabled",
    "legacy_enabled",
]

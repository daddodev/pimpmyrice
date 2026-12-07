"""
module.yaml, loaded into a `Module` and saved back.

Loading refuses a manifest that links outside its module folder, runs the
migrations (module.json, old keys, wait_for, lowercase path variables and
the legacy `enabled` key) and validates the result. Saving writes only what
differs from the defaults. A module saved and loaded again equals the
original (tests/test_module_manifest.py), except `enabled`: that lives in
config.yaml, and `ModuleManager.load_module` sets it.
"""

import logging
import os
from pathlib import Path
from typing import Any, Callable

from pimpmyrice.config_paths import CLIENT_OS, MODULES_DIR, Os
from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.migrations import (
    legacy_enabled,
    migrate_json_to_yaml,
    migrate_module_dict,
    migrate_module_enabled,
)
from pimpmyrice.module_utils import Module

log = logging.getLogger(__name__)


def load_manifest(
    module_path: Path,
    disable_module: Callable[[str], object],
) -> Module:
    """
    Parse a module directory from its module.yaml into a Module.

    Automatically migrates old syntax (pre-0.5.0) to new format if needed,
    including an `enabled` key, which moves to the config's
    `disabled_modules`. The returned module is enabled; the caller sets it
    from the config.

    Args:
        module_path: Module directory path.
        disable_module: Adds a module name to the config's disabled modules.

    Returns:
        Parsed Module model.
    """
    module_name = module_path.name
    module_yaml = module_path / "module.yaml"
    module_json = module_path / "module.json"

    # Migrations write the manifest, so a cloned symlink to a file elsewhere
    # would let a module rewrite that file. The folder itself may be a link,
    # for example into a dotfiles repository.
    folder = module_path.resolve()
    for manifest in (module_yaml, module_json):
        if os.path.lexists(manifest) and not manifest.resolve().is_relative_to(folder):
            raise Exception(f'"{manifest}" points outside its module folder')

    # an invalid `enabled` stops the load before any migration writes a file
    migrate_json_to_yaml(
        module_yaml, json_wins=False, check=lambda d: legacy_enabled(module_json, d)
    )
    if not module_yaml.exists():
        raise Exception("module.yaml not found")
    data = load_yaml(module_yaml)
    legacy_enabled(module_yaml, data)

    migrated = migrate_module_dict(data)
    if migrated is not None:
        log.info(f"migrating module '{module_name}' to new syntax")
        save_yaml(module_yaml, migrated)
        data = migrated

    migrate_module_enabled(module_yaml, data, disable_module)

    module = Module(**data, name=module_name)

    if not module.compatible:
        log.warning(f'module "{module.name}" skipped: not compatible with {CLIENT_OS}')

    return module


def _clean_dump(data: dict[str, Any]) -> dict[str, Any]:
    """
    Remove empty/default values from a module dump.

    `save_manifest` dumps with `exclude_defaults=True`, which drops action
    defaults. This also removes:
    - enabled, which lives in the config file
    - os with all OS values (default)
    - Empty on_events sub-fields
    - Empty scripts dict
    - Empty lists and dicts, except an explicit `os` list

    Args:
        data: Module dump data.

    Returns:
        Cleaned data.
    """
    cleaned: dict[str, Any] = {}

    for key, value in data.items():
        if key == "name":
            continue

        if key == "enabled":
            continue

        if key == "os":
            # Keep an explicit `os: []`: dropping it would make the module
            # compatible with every OS on reload.
            if not (isinstance(value, list) and set(value) == set(Os)):
                cleaned[key] = value
            continue

        if key == "on_events" and isinstance(value, dict):
            cleaned_on_events: dict[str, Any] = {}
            for event_name, actions in value.items():
                if actions:
                    cleaned_on_events[event_name] = actions
            if cleaned_on_events:
                cleaned[key] = cleaned_on_events
            continue

        if key == "scripts" and not value:
            continue

        if value in ([], {}):
            continue

        cleaned[key] = value

    return cleaned


def save_manifest(module: Module, module_dir: Path | None = None) -> None:
    """
    Write a module's `module.yaml`, leaving out defaults.

    Args:
        module (Module): Module to save.
        module_dir (Path | None): Its folder. Defaults to
            `MODULES_DIR / module.name`.

    Returns:
        None
    """
    dump = module.model_dump(mode="json", exclude_defaults=True)
    save_yaml(
        (module_dir or MODULES_DIR / module.name) / "module.yaml", _clean_dump(dump)
    )

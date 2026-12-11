"""
A module folder: its module.yaml, loaded into a `Module` and saved back,
the hashes of its templates, and the starter folder `pimp module create`
writes.

Loading refuses a manifest that links outside its module folder, runs the
migrations (module.json, old keys, wait_for, lowercase path variables and
the legacy `enabled` key) and validates the result. Saving writes only what
differs from the defaults. A module saved and loaded again equals the
original (tests/test_module_manifest.py), except `enabled`: that lives in
config.yaml, and `ModuleManager.load_module` sets it.
"""

import hashlib
import logging
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Sequence

from pimpmyrice.config_paths import CLIENT_OS, MODULES_DIR, Os
from pimpmyrice.files import load_yaml, save_yaml, write_atomic
from pimpmyrice.migrations import (
    legacy_enabled,
    migrate_json_to_yaml,
    migrate_module_dict,
    migrate_module_enabled,
)
from pimpmyrice.module_utils import (
    BaseAction,
    FileAction,
    IfRunningAction,
    Module,
    OnEvents,
    PythonAction,
    ShellAction,
)

log = logging.getLogger(__name__)


def has_manifest(module_dir: Path) -> bool:
    """
    Whether a folder holds a module.

    Args:
        module_dir (Path): Folder to check.

    Returns:
        bool: Whether it has a module.yaml, or a module.json that loading
            migrates.
    """
    return module_dir.is_dir() and (
        (module_dir / "module.yaml").exists() or (module_dir / "module.json").exists()
    )


def hash_templates(module_dir: Path) -> dict[str, str]:
    """
    Hash each file in a module's `templates/`, so a reload can tell whether
    a template changed.

    Args:
        module_dir (Path): Module folder.

    Returns:
        dict[str, str]: SHA-256 by path relative to `templates/`. Files
            that cannot be read are left out.
    """
    templates = module_dir / "templates"
    hashes: dict[str, str] = {}
    if not templates.is_dir():
        return hashes
    for file in sorted(templates.rglob("*")):
        try:
            if file.is_file():
                digest = hashlib.sha256(file.read_bytes()).hexdigest()
                hashes[file.relative_to(templates).as_posix()] = digest
        except OSError as e:
            log.debug(f'failed to hash "{file}": {e!r}')
    return hashes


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
    defaults, and puts each action's tag back. This also removes:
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


def _dump_actions(actions: Sequence[BaseAction]) -> list[dict[str, Any]]:
    """
    Dump actions without their defaults, except the tag: `action` tells
    module.yaml's actions apart.
    """
    return [
        {
            "action": action.action,
            **action.model_dump(mode="json", exclude_defaults=True),
        }
        for action in actions
    ]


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
    dump["on_events"] = {
        stage: _dump_actions(getattr(module.on_events, stage))
        for stage in OnEvents.model_fields
    }
    dump["scripts"] = {
        name: _dump_actions(actions) for name, actions in module.scripts.items()
    }
    save_yaml(
        (module_dir or MODULES_DIR / module.name) / "module.yaml", _clean_dump(dump)
    )


_STARTER_APPLY = """async def main(theme_dict):
    print(theme_dict.wallpaper.path)
    print(theme_dict["wallpaper"].path)
    print(theme_dict)"""


def create_module_dir(name: str) -> Path:
    """
    Create a starter module in the modules folder: a module.yaml with an
    example of each common action, empty `templates/` and `files/`, and the
    apply.py its python action runs.

    A failure removes the folder. module.yaml is written last, so a folder
    the removal leaves behind holds no module.

    Args:
        name (str): Module name, a valid module name.

    Returns:
        Path: The module folder.

    Raises:
        Exception: If something already exists at that path.
    """
    module = Module(
        name=name,
        on_events=OnEvents(
            theme_apply=[
                IfRunningAction(program_name="someprogram"),
                FileAction(target="{{MODULE_DIR}}/example_output/config"),
                ShellAction(command="somecommand"),
                PythonAction(py_file_path="apply.py", function_name="main"),
            ]
        ),
    )
    module_dir = MODULES_DIR / name
    try:
        module_dir.mkdir()
    except FileExistsError:
        raise Exception(f'"{module_dir}" already exists') from None
    try:
        (module_dir / "templates").mkdir()
        (module_dir / "files").mkdir()
        write_atomic(module_dir / "apply.py", _STARTER_APPLY)
        save_manifest(module, module_dir)
    except BaseException:
        shutil.rmtree(module_dir, ignore_errors=True)
        raise
    return module_dir

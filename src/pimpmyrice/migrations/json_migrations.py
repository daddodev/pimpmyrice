"""
Conversion of the JSON config files used before 0.5.0 to YAML.

Each loader calls `migrate_json_to_yaml` with the YAML path it reads. The
JSON data is written as YAML and the JSON file is renamed to
`<name>.json.bak`.
"""

import itertools
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable

from pimpmyrice.files import save_yaml

log = logging.getLogger(__name__)

_warned: set[Path] = set()


def _backup(file: Path) -> Path | None:
    """Rename a file to a free `<name>.bak[.N]`; None if it is already gone."""
    for n in itertools.count():
        backup = file.with_name(f"{file.name}.bak{f'.{n}' if n else ''}")
        if os.path.lexists(backup):
            continue
        try:
            os.rename(file, backup)
        except FileExistsError:
            continue
        except FileNotFoundError:
            # another pimp process migrated it first
            return None
        return backup
    raise AssertionError("unreachable")


def migrate_json_to_yaml(yaml_file: Path, json_wins: bool = True) -> None:
    """
    Convert the JSON file next to a YAML path to YAML.

    A `$schema` key becomes a yaml-language-server comment on the first line.
    When both files exist, the one pimp read before 0.5.0 wins: the JSON,
    except for modules. A losing YAML is renamed to `<name>.yaml.bak`, a
    losing JSON is left as is.

    Args:
        yaml_file (Path): YAML path the caller reads.
        json_wins (bool): Whether the JSON wins over an existing YAML.
            Defaults to True; module.json loses to module.yaml.

    Returns:
        None

    Raises:
        Exception: If the JSON file cannot be converted. It is left as is.
    """
    json_file = yaml_file.with_suffix(".json")
    if yaml_file.exists() and not json_wins:
        if json_file.exists() and json_file not in _warned:
            _warned.add(json_file)
            log.warning(f'ignoring "{json_file}", "{yaml_file.name}" is used instead')
        return

    # Read the JSON before touching the YAML: when another pimp process has
    # just migrated it, the JSON is gone and its YAML stays.
    try:
        with open(json_file, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        raise Exception(f'failed to migrate "{json_file}" to YAML: {e}') from e

    # the JSON reader before 0.5.0 took null as an empty file
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise Exception(
            f'failed to migrate "{json_file}" to YAML: '
            f"expected type dict, found {type(data).__name__}"
        )

    if os.path.lexists(yaml_file):
        stale = _backup(yaml_file)
        if stale:
            log.warning(
                f'"{yaml_file}" was not read before 0.5.0, moved it to '
                f'"{stale.name}" and migrated "{json_file.name}" instead'
            )

    schema_ref = data.pop("$schema", None)
    try:
        save_yaml(yaml_file, data, schema_ref if isinstance(schema_ref, str) else None)
    except Exception as e:
        raise Exception(f'failed to migrate "{json_file}" to YAML: {e}') from e

    _backup(json_file)
    log.info(f'migrated "{json_file}" to YAML')


def migrate_json_files(directory: Path) -> None:
    """
    Convert every `*.json` file in a directory to YAML.

    A file that fails is logged and skipped.

    Args:
        directory (Path): Directory of styles or palettes.

    Returns:
        None
    """
    for json_file in sorted(directory.glob("*.json")):
        try:
            migrate_json_to_yaml(json_file.with_suffix(".yaml"))
        except Exception as e:
            log.debug("exception:", exc_info=e)
            log.error(str(e))


def migrate_module_enabled(
    module_yaml: Path,
    data: dict[str, Any],
    disabled_modules: list[str],
    save_config: Callable[[], None],
) -> None:
    """
    Move a module's `enabled` key from module.yaml to `disabled_modules`.

    The config is saved before the key leaves module.yaml, so an interrupted
    migration runs again on the next load.

    Args:
        module_yaml (Path): The module's module.yaml.
        data (dict[str, Any]): Its data as on disk; `enabled` is removed.
        disabled_modules (list[str]): The config's list, updated in place.
        save_config (Callable[[], None]): Saves the config file.

    Returns:
        None
    """
    if "enabled" not in data:
        return

    module_name = module_yaml.parent.name
    if data.pop("enabled") is False and module_name not in disabled_modules:
        disabled_modules.append(module_name)
        save_config()

    save_yaml(module_yaml, data)
    log.info(f'moved "enabled" of module "{module_name}" to the config file')

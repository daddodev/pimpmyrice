"""
Conversion of the JSON config files used before 0.5.0 to YAML.

Each loader calls `migrate_json_to_yaml` with the YAML path it reads. The
JSON data is written as YAML and the JSON file is renamed to
`<name>.json.bak`.
"""

import errno
import itertools
import json
import logging
import os
import secrets
import stat
from pathlib import Path
from typing import Any, Callable

from pydantic import TypeAdapter, ValidationError

from pimpmyrice.files import dump_yaml, load_yaml, same_data, save_yaml

log = logging.getLogger(__name__)

_warned: set[Path] = set()
_NO_HARD_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}


def _rename_no_replace(source: Path, target: Path) -> None:
    """
    Rename a file, failing with FileExistsError when the target exists.

    os.rename replaces an existing target on POSIX, so the file is hard
    linked to the new name, which fails when the name is taken, and the old
    name is unlinked. A symlink is linked itself, not its target.
    """
    if os.name == "nt":
        # Windows refuses to rename onto an existing file
        os.rename(source, target)
        return
    try:
        os.link(source, target, follow_symlinks=False)
    except OSError as e:
        if e.errno not in _NO_HARD_LINKS:
            raise
        # the file system has no hard links: check, then rename
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, "file exists", str(target)) from e
        os.rename(source, target)
        return
    try:
        os.unlink(source)
    except FileNotFoundError:
        # Another process backed up the same file meanwhile; the target is
        # a link to it, so the rename is done.
        pass


def _write_new(file: Path, content: str, mode: int) -> None:
    """
    Write a file that must not exist yet, flushed to disk.

    It stays private until written, then gets its mode, so a private
    config never shows up readable.
    """
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    # on Windows the mode is only the read-only flag
    if os.name != "nt":
        os.chmod(file, mode)


def _is_file(path: Path, known: os.stat_result) -> bool:
    """Whether a path still names a file that was opened and stat'ed before."""
    try:
        current = os.stat(path)
    except FileNotFoundError:
        return False
    return (current.st_dev, current.st_ino) == (known.st_dev, known.st_ino)


def _warn_once(file: Path, message: str) -> None:
    if file not in _warned:
        _warned.add(file)
        log.warning(message)


def _backups(file: Path) -> list[Path]:
    """The `<name>.bak` and `<name>.bak.N` files next to a file."""
    prefix = f"{file.name}.bak"
    return [
        p
        for p in file.parent.iterdir()
        if p.name == prefix
        or (p.name.startswith(f"{prefix}.") and p.name[len(prefix) + 1 :].isdigit())
    ]


def _same_link(a: Path, b: Path) -> bool:
    """Whether two names are hard links to one file, or to one symlink."""
    a_stat, b_stat = os.lstat(a), os.lstat(b)
    return (a_stat.st_dev, a_stat.st_ino) == (b_stat.st_dev, b_stat.st_ino)


def _backup(file: Path) -> Path | None:
    """Rename a file to a free `<name>.bak[.N]`; None if it is already gone."""
    for n in itertools.count():
        backup = file.with_name(f"{file.name}.bak{f'.{n}' if n else ''}")
        try:
            _rename_no_replace(file, backup)
        except FileExistsError:
            continue
        except FileNotFoundError:
            # another pimp process migrated it first
            return None
        return backup
    raise AssertionError("unreachable")


def migrate_json_to_yaml(
    yaml_file: Path,
    json_wins: bool = True,
    check: Callable[[dict[str, Any]], object] | None = None,
) -> None:
    """
    Convert the JSON file next to a YAML path to YAML.

    A `$schema` key becomes a yaml-language-server comment on the first line.

    When both files exist:
    - a YAML holding the JSON's data finishes an interrupted migration: the
      JSON becomes a backup;
    - a JSON that has a backup already reappeared after its migration, for
      example recreated by a dotfiles manager: the YAML wins;
    - otherwise the file pimp read before 0.5.0 wins: the JSON, except for
      modules. A losing YAML is renamed to `<name>.yaml.bak`, a losing JSON
      is left as is.

    Args:
        yaml_file (Path): YAML path the caller reads.
        json_wins (bool): Whether the JSON wins over an existing YAML.
            Defaults to True; module.json loses to module.yaml.
        check (Callable[[dict[str, Any]], object] | None): Raises when the
            JSON's data cannot be migrated, before any file changes.

    Returns:
        None

    Raises:
        Exception: If the JSON file cannot be converted. It is left as is.
    """
    json_file = yaml_file.with_suffix(".json")
    yaml_exists = yaml_file.exists()
    backups = _backups(json_file) if yaml_exists and os.path.lexists(json_file) else []
    if any(_same_link(backup, json_file) for backup in backups):
        # a migration stopped between linking the backup and unlinking it
        json_file.unlink(missing_ok=True)
        log.info(f'finished migrating "{json_file}" to YAML')
        return
    if backups:
        _warn_once(
            json_file,
            f'ignoring "{json_file}", which reappeared after its migration '
            f'to "{yaml_file.name}"',
        )
        return

    # Read the JSON before touching the YAML: when another pimp process has
    # just migrated it, the JSON is gone and its YAML stays.
    try:
        with open(json_file, encoding="utf-8") as f:
            data = json.load(f)
            # The YAML keeps the JSON's permissions, so a private config stays
            # private. The owner may write it: a JSON linked from a read-only
            # store still had a writable name.
            json_stat = os.fstat(f.fileno())
            mode = stat.S_IMODE(json_stat.st_mode) | stat.S_IWUSR
    except FileNotFoundError:
        return
    except Exception as e:
        problem: Exception | None = e
    else:
        # the JSON reader before 0.5.0 took null as an empty file
        if data is None:
            data = {}
        problem = (
            None
            if isinstance(data, dict)
            else Exception(f"expected type dict, found {type(data).__name__}")
        )

    if problem is not None:
        if yaml_exists and not json_wins:
            # the YAML is read either way, so a broken JSON stops nothing
            _warn_once(
                json_file, f'ignoring "{json_file}", "{yaml_file.name}" is used instead'
            )
            return
        raise Exception(
            f'failed to migrate "{json_file}" to YAML: {problem}'
        ) from problem

    schema_ref = data.pop("$schema", None)

    if yaml_exists:
        try:
            current = load_yaml(yaml_file)
        except Exception:
            current = None
        if current is not None and same_data(current, data):
            if check:
                check(data)
            _backup(json_file)
            log.info(f'finished migrating "{json_file}" to YAML')
            return
        if not json_wins:
            _warn_once(
                json_file, f'ignoring "{json_file}", "{yaml_file.name}" is used instead'
            )
            return

    if check:
        check(data)

    try:
        dump = dump_yaml(
            yaml_file,
            data,
            schema_ref if isinstance(schema_ref, str) else None,
            keep_comments=False,
        )
    except Exception as e:
        raise Exception(f'failed to migrate "{json_file}" to YAML: {e}') from e

    # Nothing moves until the YAML is written and reads back as the data, so
    # a failure leaves every original file where it was.
    tmp = yaml_file.with_name(f".{yaml_file.name}.{secrets.token_hex(4)}.tmp")
    stale = None
    try:
        _write_new(tmp, dump, mode)
        if not same_data(load_yaml(tmp), data):
            raise Exception("the YAML does not load back the same")
        if not _is_file(json_file, json_stat):
            # Another pimp process migrated it meanwhile; its YAML, maybe
            # edited since, must not be replaced by this older data.
            tmp.unlink()
            return
        if os.path.lexists(yaml_file):
            stale = _backup(yaml_file)
        _rename_no_replace(tmp, yaml_file)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        if stale:
            _rename_no_replace(stale, yaml_file)
        raise Exception(f'failed to migrate "{json_file}" to YAML: {e}') from e

    _backup(json_file)
    if stale:
        log.warning(
            f'"{yaml_file}" was not read before 0.5.0, moved it to '
            f'"{stale.name}" and migrated "{json_file.name}" instead'
        )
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


def legacy_enabled(module_file: Path, data: dict[str, Any]) -> bool | None:
    """
    Read the `enabled` key a module manifest had before 0.5.0.

    Args:
        module_file (Path): The manifest, named in the error.
        data (dict[str, Any]): Its data.

    Returns:
        bool | None: The value, or None when there is no `enabled` key.

    Raises:
        Exception: If the value is not a boolean as pydantic read it.
    """
    if "enabled" not in data:
        return None
    try:
        # pydantic read `enabled` before 0.5.0, so 0, "off" or "no" disabled
        return TypeAdapter(bool).validate_python(data["enabled"])
    except ValidationError as e:
        raise Exception(
            f'invalid "enabled" in "{module_file}": {e.errors()[0]["msg"]}'
        ) from e


def migrate_module_enabled(
    module_yaml: Path,
    data: dict[str, Any],
    disable_module: Callable[[str], object],
) -> None:
    """
    Move a module's `enabled` key from module.yaml to `disabled_modules`.

    The config is saved before the key leaves module.yaml, so an interrupted
    migration runs again on the next load.

    Args:
        module_yaml (Path): The module's module.yaml.
        data (dict[str, Any]): Its data as on disk; `enabled` is removed.
        disable_module (Callable[[str], object]): Adds a module name to the
            config's disabled modules and saves the config.

    Returns:
        None
    """
    enabled = legacy_enabled(module_yaml, data)
    if enabled is None:
        return

    module_name = module_yaml.parent.name
    del data["enabled"]
    if not enabled:
        disable_module(module_name)

    try:
        save_yaml(module_yaml, data)
    except Exception as e:
        # the module still loads, without the key, from a read-only checkout
        log.warning(
            f'could not remove "enabled" from "{module_yaml}", remove it by '
            f"hand, the config file holds it now: {e}"
        )
        return
    log.info(f'moved "enabled" of module "{module_name}" to the config file')

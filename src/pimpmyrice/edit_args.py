import os
import shlex
import subprocess
import sys
from pathlib import Path

from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    CONFIG_FILE,
    MODULES_DIR,
    PALETTES_DIR,
    STYLES_DIR,
    THEMES_DIR,
)
from pimpmyrice.files import load_yaml
from pimpmyrice.migrations import migrate_json_to_yaml
from pimpmyrice.utils import not_found


def child_path(root: Path, name: str, suffix: str = "") -> Path:
    """
    Join a user-given name to a root directory.

    Symlinks are followed on purpose: themes, styles and modules may link
    into a dotfiles repository.

    Args:
        root (Path): Directory the name belongs to.
        name (str): A single path component.
        suffix (str): Appended to the name, such as ".yaml". Defaults to "".

    Returns:
        Path: `root / (name + suffix)`.

    Raises:
        Exception: If the name is not a single path component.
    """
    separators = {"/", os.sep} | ({os.altsep} if os.altsep else set())
    if (
        name in {"", ".", ".."}
        or any(sep in name for sep in separators)
        or Path(name).anchor  # a Windows drive, as in "D:name"
    ):
        raise Exception(f'invalid name "{name}"')

    return root / f"{name}{suffix}"


def open_editor(path: Path) -> None:
    """
    Open a path in $EDITOR, without a shell.

    Args:
        path (Path): File or directory to open.

    Returns:
        None
    """
    editor = os.environ.get("EDITOR", "").strip()
    if not editor:
        raise Exception("EDITOR is not set")
    # an editor would wait for input that never comes
    if not sys.stdin.isatty():
        raise Exception("editing needs a terminal")

    if os.name == "nt":
        # Windows programs parse their own command line, so pass EDITOR as
        # written. CreateProcess runs it without a shell.
        result = subprocess.run(f"{editor} {subprocess.list2cmdline([str(path)])}")
    else:
        result = subprocess.run([*shlex.split(editor), str(path)])
    if result.returncode != 0:
        raise Exception(f"editor exited with status {result.returncode}")


def edit(kind: str, name: str | None) -> None:
    """
    Open a theme, style, palette or module in $EDITOR.

    Runs without a ThemeManager, whether or not the daemon runs. A JSON file
    is migrated to YAML first, so the editor opens the YAML.

    Args:
        kind (str): "theme", "style", "palette" or "module".
        name (str | None): What to edit. A theme defaults to the current
            one, a style to the base style.

    Returns:
        None
    """
    from pimpmyrice import completion_data

    match kind:
        case "theme":
            if not name:
                migrate_json_to_yaml(CONFIG_FILE)
                found = (
                    load_yaml(CONFIG_FILE).get("theme")
                    if CONFIG_FILE.exists()
                    else None
                )
                if not isinstance(found, str) or not found:
                    raise Exception("no theme set")
                name = found
            path = child_path(THEMES_DIR, name) / "theme.yaml"
            migrate_json_to_yaml(path)
            if not path.is_file():
                raise not_found("theme", name, completion_data.themes())
            open_editor(path)

        case "style":
            if not name:
                migrate_json_to_yaml(BASE_STYLE_FILE)
                open_editor(BASE_STYLE_FILE)
                return
            path = child_path(STYLES_DIR, name, ".yaml")
            migrate_json_to_yaml(path)
            if not path.is_file():
                raise not_found("style", name, completion_data.styles())
            open_editor(path)

        case "palette":
            if not name:
                raise Exception("no palette given")
            path = child_path(PALETTES_DIR, name, ".yaml")
            migrate_json_to_yaml(path)
            if not path.is_file():
                raise not_found("palette", name, completion_data.palettes())
            open_editor(path)

        case "module":
            if not name:
                raise Exception("no module given")
            module_path = child_path(MODULES_DIR, name)
            migrate_json_to_yaml(module_path / "module.yaml", json_wins=False)
            if not (module_path / "module.yaml").is_file():
                raise not_found("module", name, completion_data.modules())
            open_editor(module_path)

        case _:
            raise Exception(f'cannot edit "{kind}"')

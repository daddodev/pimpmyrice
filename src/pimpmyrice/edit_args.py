import logging
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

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

log = logging.getLogger(__name__)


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

    if os.name == "nt":
        # Windows programs parse their own command line, so pass EDITOR as
        # written. CreateProcess runs it without a shell.
        result = subprocess.run(f"{editor} {subprocess.list2cmdline([str(path)])}")
    else:
        result = subprocess.run([*shlex.split(editor), str(path)])
    if result.returncode != 0:
        raise Exception(f"editor exited with status {result.returncode}")


async def process_edit_args(args: dict[str, Any]) -> None:
    """
    Open configured resources (theme/style/palette/module) in $EDITOR.

    Args:
        args (dict[str, Any]): Parsed docopt arguments.

    Returns:
        None
    """
    if not args["edit"]:
        return

    elif args["theme"]:
        theme = args["THEME"]

        if not theme:
            migrate_json_to_yaml(CONFIG_FILE)
            theme = (
                load_yaml(CONFIG_FILE).get("theme") if CONFIG_FILE.exists() else None
            )
            if not theme:
                raise Exception("no theme set")

        theme_path = child_path(THEMES_DIR, theme) / "theme.yaml"
        migrate_json_to_yaml(theme_path)
        if not theme_path.is_file():
            log.error(f'theme "{theme}" not found')
            return

        open_editor(theme_path)

    elif args["style"]:
        style = args["STYLE"]

        if not style:
            migrate_json_to_yaml(BASE_STYLE_FILE)
            open_editor(BASE_STYLE_FILE)
            return

        style_path = child_path(STYLES_DIR, style, ".yaml")
        migrate_json_to_yaml(style_path)
        if not style_path.is_file():
            log.error(f'style "{style}" not found')
            return

        open_editor(style_path)

    elif args["palette"]:
        palette = args["PALETTE"]

        palette_path = child_path(PALETTES_DIR, palette, ".yaml")
        migrate_json_to_yaml(palette_path)
        if not palette_path.is_file():
            log.error(f'palette "{palette}" not found')
            return

        open_editor(palette_path)

    elif args["module"]:
        module = args["MODULE"]

        module_path = child_path(MODULES_DIR, module)
        migrate_json_to_yaml(module_path / "module.yaml", json_wins=False)
        if not (module_path / "module.yaml").is_file():
            log.error(f'module "{module}" not found')
            return

        open_editor(module_path)

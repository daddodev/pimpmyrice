import os
import shlex
import sys
from pathlib import Path
from typing import Any

import jinja2

from pimpmyrice.config_paths import (
    HOME_DIR,
    MODULES_DIR,
    OS_CONFIG_DIR,
    PIMP_CONFIG_DIR,
)
from pimpmyrice.exceptions import ReferenceNotFound


def quote_for_shell(value: Any) -> str:
    """
    Quote a value as one argument for the shell that runs shell actions.

    On Windows, cmd.exe still expands % and ! inside quotes, so values
    containing them, or a double quote, raise instead of being quoted.

    Args:
        value (Any): Value to quote, converted with str().

    Returns:
        str: The quoted value, for sh on POSIX and cmd.exe on Windows.
    """
    text = str(value)
    if sys.platform == "win32":
        # Inside double quotes cmd.exe ignores & | < > ^, but a quote ends the
        # quoting and %VAR% and !VAR! still expand, so refuse those.
        if any(c in text for c in '"%!\r\n'):
            raise Exception(f"cannot quote {text!r} safely for cmd.exe")
        # programs read \" as a literal quote, so double trailing backslashes
        trailing = text[len(text.rstrip("\\")) :]
        return '"' + text + trailing + '"'
    return shlex.quote(text)


def process_template(template: str, values: dict[str, Any]) -> str:
    """
    Render a Jinja2 template string with strict undefined.

    The "quote" filter shell-quotes a value: {{ wallpaper.path | quote }}.

    Args:
        template (str): Template string.
        values (dict[str, Any]): Variables to render into the template.

    Returns:
        str: Rendered string.
    """
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["quote"] = quote_for_shell
    templ = env.from_string(template)
    rendered: str = templ.render(**values)
    return rendered


def render_template_file(
    template_path: Path,
    values: dict[str, Any],
    search_paths: list[Path] | None = None,
) -> str:
    """
    Render a Jinja2 template file with optional search paths.

    Args:
        template_path (Path): Template file path.
        values (dict[str, Any]): Variables to render.
        search_paths (list[Path] | None): Additional template search paths.

    Returns:
        str: Rendered output.
    """
    fs_paths: list[Path] = [template_path.parent]
    if search_paths:
        fs_paths.extend(search_paths)

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(searchpath=[str(p) for p in fs_paths]),
        undefined=jinja2.StrictUndefined,
    )
    templ = env.get_template(template_path.name)
    rendered: str = templ.render(**values)
    return rendered


def process_keyword_template(value: str, theme_map: dict[str, Any]) -> Any:
    """
    Evaluate a single Jinja2 expression and return its value.

    Args:
        value (str): Template expression inside "{{ ... }}".
        theme_map (dict[str, Any]): Variables for evaluation.

    Returns:
        Any: Evaluated value.

    Raises:
        ReferenceNotFound: If the result is still an unresolved Jinja2 variable.
    """
    output: list[Any] = []

    def capture_j2_var(v: Any) -> Any:
        if isinstance(v, str) and v.startswith("{{") and v.endswith("}}"):
            raise ReferenceNotFound(f'reference for "{v}" not found')
        output.append(v)

    template_str = "{%- set parsed = " + value[2:-2] + "-%} {{capture_j2_var(parsed)}}"
    templ = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(
        template_str
    )
    templ.render(capture_j2_var=capture_j2_var, **theme_map)

    return output[0]


def parse_string_vars(
    string: str,
    theme_dict: dict[str, Any] | None = None,
    module_name: str | None = None,
) -> str:
    """
    Expand variables and user paths in a string.

    A leading "~" expands to HOME_DIR, so PIMP_TESTING redirects it too.

    Args:
        string (str): Input string possibly containing template vars.
        theme_dict (dict[str, Any] | None): Extra variables. Defaults to None.
        module_name (str | None): Module context for dir paths. Defaults to None.

    Returns:
        str: Expanded string.
    """
    # TODO capitalize

    d = {
        "home_dir": HOME_DIR,
        "config_dir": OS_CONFIG_DIR,
        "pimp_config_dir": PIMP_CONFIG_DIR,
    }
    if module_name:
        d["module_dir"] = MODULES_DIR / module_name
        d["templates_dir"] = MODULES_DIR / module_name / "templates"
        d["files_dir"] = MODULES_DIR / module_name / "files"
    if not theme_dict:
        theme_dict = d
    else:
        theme_dict |= d
    res = process_template(string, theme_dict)
    if res == "~" or res.startswith(("~/", "~" + os.sep)):
        return str(HOME_DIR) + res[1:]
    expanded: str = os.path.expanduser(res)
    return expanded

import os
from pathlib import Path
from typing import Any

import jinja2
from jinja2 import nodes
from jinja2.sandbox import SandboxedEnvironment

from pimpmyrice.config_paths import (
    HOME_DIR,
    MODULES_DIR,
    OS_CONFIG_DIR,
    PIMP_CONFIG_DIR,
)
from pimpmyrice.exceptions import ReferenceNotFound


def process_template(template: str, values: dict[str, Any]) -> str:
    """
    Render a Jinja2 template string with strict undefined.

    Args:
        template (str): Template string.
        values (dict[str, Any]): Variables to render into the template.

    Returns:
        str: Rendered string.
    """
    templ = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(template)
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


# Theme and style values come from shared files, so they are evaluated in a
# sandbox. Module template files are the user's own code and stay unsandboxed.
_keyword_env = SandboxedEnvironment(undefined=jinja2.StrictUndefined)


def process_keyword_template(value: str, theme_map: dict[str, Any]) -> Any:
    """
    Evaluate a style value that contains Jinja2 syntax.

    A value that is exactly one "{{ expr }}" returns the expression's value
    with its Python type. Any other value renders to a string.

    Args:
        value (str): Style value containing Jinja2 syntax.
        theme_map (dict[str, Any]): Variables for evaluation.

    Returns:
        Any: Evaluated value.

    Raises:
        ReferenceNotFound: If the expression yields an undefined value.
        jinja2.UndefinedError: If the expression uses an undefined value.
        jinja2.TemplateSyntaxError: If the value is not valid Jinja2.
    """
    body = _keyword_env.parse(value).body
    is_single_expression = (
        len(body) == 1
        and isinstance(body[0], nodes.Output)
        and len(body[0].nodes) == 1
        and not isinstance(body[0].nodes[0], nodes.TemplateData)
    )

    if not is_single_expression:
        return _keyword_env.from_string(value).render(**theme_map)

    stripped = value.strip()
    expression = _keyword_env.compile_expression(
        stripped[2:-2], undefined_to_none=False
    )
    result = expression(**theme_map)
    if isinstance(result, jinja2.Undefined):
        raise ReferenceNotFound(f'reference for "{value}" not found')
    return result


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

import os
from pathlib import Path, PurePath
from typing import Any

import jinja2
from jinja2 import nodes
from jinja2.environment import TemplateExpression
from jinja2.sandbox import ImmutableSandboxedEnvironment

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
class _KeywordSandbox(ImmutableSandboxedEnvironment):
    """
    Immutable sandbox that also keeps expressions away from the filesystem.

    Wallpaper paths are concrete `Path` objects, whose methods read, write
    and delete files. Only the attributes a `PurePath` also has are allowed.
    """

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        if isinstance(obj, Path) and not hasattr(PurePath, attr):
            return False
        # a style key named like a dict method ("update", "pop") is data
        if (
            isinstance(obj, dict)
            and not attr.startswith("_")
            and attr in obj
            and obj[attr] is value
        ):
            return True
        return super().is_safe_attribute(obj, attr, value)


_keyword_env = _KeywordSandbox(undefined=jinja2.StrictUndefined)

KeywordPath = tuple[Any, ...]


def parse_keyword_template(value: str) -> nodes.Template:
    """
    Parse a style value that contains Jinja2 syntax.

    Args:
        value (str): Style value.

    Returns:
        nodes.Template: The template's syntax tree.

    Raises:
        jinja2.TemplateSyntaxError: If the value is not valid Jinja2.
    """
    return _keyword_env.parse(value)


def keyword_references(ast: nodes.Template) -> set[KeywordPath]:
    """
    List the variable paths a parsed style value reads.

    `primary.bg.hex` gives ("primary", "bg", "hex") and `term["color0"]` gives
    ("term", "color0"). A subscript that is not a constant ends the path.

    Args:
        ast (nodes.Template): Parsed style value.

    Returns:
        set[KeywordPath]: Referenced paths.
    """
    refs: set[KeywordPath] = set()

    def path_of(node: nodes.Node) -> KeywordPath | None:
        if isinstance(node, nodes.Name):
            return (node.name,) if node.ctx == "load" else None
        if isinstance(node, nodes.Getattr):
            base = path_of(node.node)
            return None if base is None else (*base, node.attr)
        if isinstance(node, nodes.Getitem) and isinstance(node.arg, nodes.Const):
            base = path_of(node.node)
            return None if base is None else (*base, node.arg.value)
        return None

    def walk(node: nodes.Node) -> None:
        path = path_of(node)
        if path is not None:
            refs.add(path)
            return
        for child in node.iter_child_nodes():
            walk(child)

    walk(ast)
    return refs


def process_keyword_template(
    value: str | nodes.Template, theme_map: dict[str, Any]
) -> Any:
    """
    Evaluate a style value that contains Jinja2 syntax.

    A value whose only output is one "{{ expr }}" returns the expression's
    value with its Python type. Comments around it do not count as output.
    Any other value renders to a string.

    Args:
        value (str | nodes.Template): Style value, or its parsed tree.
        theme_map (dict[str, Any]): Variables for evaluation.

    Returns:
        Any: Evaluated value.

    Raises:
        ReferenceNotFound: If the expression yields an undefined value.
        jinja2.UndefinedError: If the expression uses an undefined value.
        jinja2.TemplateSyntaxError: If the value is not valid Jinja2.
    """
    ast = parse_keyword_template(value) if isinstance(value, str) else value
    body = ast.body
    if (
        len(body) == 1
        and isinstance(body[0], nodes.Output)
        and len(body[0].nodes) == 1
        and not isinstance(body[0].nodes[0], nodes.TemplateData)
    ):
        # what compile_expression does, from the parsed node
        assign = nodes.Assign(nodes.Name("result", "store"), body[0].nodes[0], lineno=1)
        template = _keyword_env.from_string(nodes.Template([assign], lineno=1))
        result = TemplateExpression(template, undefined_to_none=False)(**theme_map)
        if isinstance(result, jinja2.Undefined):
            raise ReferenceNotFound("the expression is undefined")
        return result

    return _keyword_env.from_string(ast).render(**theme_map)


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

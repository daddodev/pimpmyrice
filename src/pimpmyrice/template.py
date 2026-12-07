import os
import types
from enum import Enum
from pathlib import Path, PurePath
from typing import Any, NoReturn

import jinja2
from jinja2 import meta, nodes
from jinja2.environment import TemplateExpression
from jinja2.exceptions import SecurityError
from jinja2.sandbox import ImmutableSandboxedEnvironment
from pydantic import BaseModel

from pimpmyrice.colors import Color
from pimpmyrice.config_paths import (
    HOME_DIR,
    MODULES_DIR,
    OS_CONFIG_DIR,
    PIMP_CONFIG_DIR,
)
from pimpmyrice.exceptions import ReferenceNotFound
from pimpmyrice.utils import AttrDict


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
# sandbox, against a plain-data copy of the theme_dict (see `keyword_data`).
# Module template files are the user's own code and stay unsandboxed.
_OPAQUE = (types.ModuleType, type)

# Longest string or sequence that * and + may build, so a shared file cannot
# exhaust memory with "{{ 'a' * 10**9 }}"; Jinja already caps range().
MAX_SEQUENCE_LENGTH = 1_000_000
MAX_EXPONENT = 10_000
MAX_INT_BITS = 1_000_000

# Largest value one style key may store, counted as items plus characters,
# and the total for one theme_dict. Later code copies and prints these values.
MAX_RESULT_SIZE = 100_000
MAX_TOTAL_RESULT_SIZE = 1_000_000

_PLAIN_SCALARS = (str, int, float, type(None), Color, PurePath)


class _KeywordSandbox(ImmutableSandboxedEnvironment):
    """
    Immutable sandbox that also keeps expressions away from code and files.

    Attribute and item access fails when the object or the value is a module
    or a class, which would reach functions outside the sandbox. On a concrete
    `Path`, whose methods read, write and delete files, only the attributes a
    `PurePath` also has are allowed.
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

    def getattr(self, obj: Any, attribute: str) -> Any:
        value = super().getattr(obj, attribute)
        if isinstance(obj, _OPAQUE) or isinstance(value, _OPAQUE):
            self.unsafe_undefined(obj, attribute)
        return value

    def getitem(self, obj: Any, argument: Any) -> Any:
        value = super().getitem(obj, argument)
        if isinstance(obj, _OPAQUE) or isinstance(value, _OPAQUE):
            self.unsafe_undefined(obj, str(argument))
        return value

    intercepted_binops = frozenset({"*", "+", "**"})

    def call_binop(
        self, context: jinja2.runtime.Context, operator: str, left: Any, right: Any
    ) -> Any:
        if operator == "**":
            if isinstance(right, int) and abs(right) > MAX_EXPONENT:
                raise SecurityError(f"exponent {right} is too large")
            if (
                isinstance(left, int)
                and isinstance(right, int)
                and left.bit_length() * right > MAX_INT_BITS
            ):
                raise SecurityError("the result would be too large")
        elif operator == "*":
            if (
                isinstance(left, int)
                and isinstance(right, int)
                and left.bit_length() + right.bit_length() > MAX_INT_BITS
            ):
                raise SecurityError("the result would be too large")
            for seq, count in ((left, right), (right, left)):
                if (
                    isinstance(seq, (str, list, tuple))
                    and isinstance(count, int)
                    and len(seq) * count > MAX_SEQUENCE_LENGTH
                ):
                    raise SecurityError("the result would be too long")
        elif operator == "+":
            if (
                isinstance(left, (str, list, tuple))
                and isinstance(right, (str, list, tuple))
                and len(left) + len(right) > MAX_SEQUENCE_LENGTH
            ):
                raise SecurityError("the result would be too long")
        return super().call_binop(context, operator, left, right)

    def unsafe_undefined(self, obj: Any, attribute: str) -> NoReturn:
        # raise at once, so the error names the access instead of a vague
        # undefined value
        raise SecurityError(
            f"access to attribute {attribute!r} of"
            f" {type(obj).__name__!r} object is unsafe"
        )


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
    A method call records the object it is called on, so `group.items()`
    gives ("group",): the method can read every value inside it.
    Names the value binds itself, with {% for %} or {% set %}, are left out.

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
        # group.items() and group["items"]() call the same method
        if isinstance(node, nodes.Call) and isinstance(
            node.node, (nodes.Getattr, nodes.Getitem)
        ):
            base = path_of(node.node.node)
            if base is not None:
                refs.add(base)
                if isinstance(node.node, nodes.Getitem):
                    walk(node.node.arg)
                for child in node.iter_child_nodes(exclude=("node",)):
                    walk(child)
                return
        path = path_of(node)
        if path is not None:
            refs.add(path)
            return
        for child in node.iter_child_nodes():
            walk(child)

    walk(ast)
    # names bound by {% for %} or {% set %} are not theme_dict keys
    undeclared = meta.find_undeclared_variables(ast)
    return {ref for ref in refs if ref[0] in undeclared}


def keyword_data(value: Any) -> Any:
    """
    Copy a theme_dict tree into plain data for sandboxed evaluation.

    Pydantic models become `AttrDict`s of their fields, without computed
    fields, and concrete paths become `PurePath`s. Dicts, lists and tuples
    are copied. Other values, `Color` included, stay as they are.

    Args:
        value (Any): Value or tree to copy.

    Returns:
        Any: Plain-data copy.
    """
    if isinstance(value, BaseModel):
        return AttrDict(
            {
                name: keyword_data(getattr(value, name))
                for name in type(value).model_fields
            }
        )
    if isinstance(value, Enum):
        return keyword_data(value.value)
    if isinstance(value, PurePath):
        return PurePath(value)
    if isinstance(value, dict):
        return AttrDict({k: keyword_data(v) for k, v in value.items()})
    if isinstance(value, list):
        return [keyword_data(v) for v in value]
    if isinstance(value, tuple):
        return tuple(keyword_data(v) for v in value)
    return value


_NOT_FOUND = object()


def _original_value(node: nodes.Node, theme_map: dict[str, Any]) -> Any:
    """
    Follow a plain reference through the real theme_dict.

    Only dict keys and pydantic model fields are followed, never other
    attributes, so the walk cannot reach methods the copy did not have.

    Args:
        node (nodes.Node): Expression node.
        theme_map (dict[str, Any]): The real theme_dict.

    Returns:
        Any: The referenced object, or `_NOT_FOUND`.
    """
    steps: list[Any] = []
    while isinstance(node, (nodes.Getattr, nodes.Getitem)):
        if isinstance(node, nodes.Getattr):
            steps.append(node.attr)
        elif isinstance(node.arg, nodes.Const):
            steps.append(node.arg.value)
        else:
            return _NOT_FOUND
        node = node.node
    if not isinstance(node, nodes.Name) or node.name not in theme_map:
        return _NOT_FOUND

    current = theme_map[node.name]
    for step in reversed(steps):
        if isinstance(current, dict) and step in current:
            current = current[step]
        elif (
            isinstance(current, BaseModel)
            and isinstance(step, str)
            and step in type(current).model_fields
        ):
            current = getattr(current, step)
        else:
            return _NOT_FOUND
    return current


def check_result(value: Any) -> int:
    """
    Check that an expression result is plain data of bounded size.

    Plain data is str, int, float, None, Color and paths, in dicts, lists and
    tuples. Anything else, such as a function or a Jinja helper object, could
    let a later key or template reach code. Shared items count once per
    occurrence, so "[[0] * 1000] * 1000" counts a million items.

    Args:
        value (Any): Expression result.

    Returns:
        int: Its size, as items plus characters.

    Raises:
        ReferenceNotFound: If it is or contains an undefined value.
        SecurityError: If it holds anything else, or is over MAX_RESULT_SIZE.
    """
    size = 0
    stack = [value]
    while stack:
        item = stack.pop()
        size += 1
        if isinstance(item, jinja2.Undefined):
            raise ReferenceNotFound("the expression is undefined")
        if isinstance(item, str):
            size += len(item)
        elif isinstance(item, int):
            size += item.bit_length() // 64
        elif isinstance(item, dict):
            size += len(item)
            if size <= MAX_RESULT_SIZE:
                stack.extend(item.keys())
                stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            size += len(item)
            if size <= MAX_RESULT_SIZE:
                stack.extend(item)
        elif not isinstance(item, _PLAIN_SCALARS):
            raise SecurityError(
                f"an expression cannot return a {type(item).__name__!r} object"
            )
        if size > MAX_RESULT_SIZE:
            raise SecurityError("the result is too large")
    return size


def process_keyword_template(
    value: str | nodes.Template,
    theme_map: dict[str, Any],
    data_map: dict[str, Any] | None = None,
) -> Any:
    """
    Evaluate a style value that contains Jinja2 syntax.

    A value whose only output is one "{{ expr }}" returns the expression's
    value with its Python type. Comments around it do not count as output.
    Any other value renders to a string.

    Expressions run against `data_map`, the plain-data copy of `theme_map`.
    A plain reference to a model, path or enum, such as "{{ wallpaper }}",
    returns the original object from `theme_map`.

    Args:
        value (str | nodes.Template): Style value, or its parsed tree.
        theme_map (dict[str, Any]): Variables for evaluation.
        data_map (dict[str, Any] | None): `keyword_data(theme_map)`, to reuse
            across calls. Computed when None.

    Returns:
        Any: Evaluated value.

    Raises:
        ReferenceNotFound: If the result is or contains an undefined value.
        jinja2.UndefinedError: If the expression uses an undefined value.
        jinja2.TemplateSyntaxError: If the value is not valid Jinja2.
        jinja2.exceptions.SecurityError: If the expression reaches unsafe
            attributes.
    """
    if data_map is None:
        data_map = keyword_data(theme_map)
    ast = parse_keyword_template(value) if isinstance(value, str) else value
    body = ast.body
    if (
        len(body) == 1
        and isinstance(body[0], nodes.Output)
        and len(body[0].nodes) == 1
        and not isinstance(body[0].nodes[0], nodes.TemplateData)
    ):
        expr = body[0].nodes[0]
        # what compile_expression does, from the parsed node
        assign = nodes.Assign(nodes.Name("result", "store"), expr, lineno=1)
        template = _keyword_env.from_string(nodes.Template([assign], lineno=1))
        expression = TemplateExpression(template, undefined_to_none=False)
        result = expression(**data_map)
        check_result(result)
        # A plain reference to a value the copy converted gets the original
        # back, so "{{ wallpaper }}" stays a Wallpaper and paths stay Paths.
        original = _original_value(expr, theme_map)
        if isinstance(original, (BaseModel, PurePath, Enum)):
            return original
        return result

    # render piece by piece, so the size check stops a long output early
    rendered: list[str] = []
    length = 0
    for chunk in _keyword_env.from_string(ast).generate(**data_map):
        length += len(chunk)
        if length > MAX_RESULT_SIZE:
            raise SecurityError("the result is too large")
        rendered.append(chunk)
    return "".join(rendered)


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

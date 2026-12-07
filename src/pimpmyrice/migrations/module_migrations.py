"""
Module migration utilities for transforming old module.yaml syntax to new format.

Migration from pre-0.5.0 to 0.5.0+:
- init → on_events.module_install
- pre_run → on_events.before_theme_apply
- run → on_events.theme_apply
- commands → scripts (actions wrapped in lists)

Removal of wait_for:
- wait_for actions at the start of a stage → after

Uppercase path variables:
- {{config_dir}} and the other path variables → {{CONFIG_DIR}}
"""

import logging
from typing import Any

import jinja2

log = logging.getLogger(__name__)


def _has_old_syntax(data: dict[str, Any]) -> bool:
    """Check if module data uses pre-0.5.0 syntax."""
    old_keys = {"run", "pre_run", "init", "commands"}
    return bool(old_keys & data.keys())


def _is_init_action(action: dict[str, Any]) -> bool:
    """Check if action should be in module_install."""
    return action.get("action", "") in ("link", "append")


def _migrate_python_action(action: dict[str, Any], module_name: str) -> dict[str, Any]:
    """Migrate old PythonAction syntax to new syntax."""
    if "function" in action and "py_file_path" not in action:
        func = action.pop("function")
        if "." in func:
            parts = func.rsplit(".", 1)
            action["py_file_path"] = parts[0].replace(".", "/") + ".py"
            action["function_name"] = parts[1]
        else:
            action["py_file_path"] = f"{module_name}.py"
            action["function_name"] = func
        action["action"] = "python"
    return action


def migrate_module_dict(data: dict[str, Any]) -> dict[str, Any] | None:
    """
    Migrate module data to the current format.

    Returns migrated data if old syntax detected, None if already current.

    Args:
        data: Module data with possible old syntax.

    Returns:
        Migrated dict or None if no migration needed.
    """
    migrated = _migrate_pre_0_5(data)
    migrated = _migrate_wait_for(migrated if migrated is not None else data) or migrated
    return (
        _migrate_path_variables(migrated if migrated is not None else data) or migrated
    )


_PATH_VARIABLES = (
    "home_dir",
    "config_dir",
    "pimp_config_dir",
    "module_dir",
    "templates_dir",
    "files_dir",
)
_lexer_env = jinja2.Environment()


def _upper_path_variables(text: str) -> str:
    """
    Uppercase the lowercase path variables that `text` uses as Jinja names.

    Jinja's lexer finds the names, so attributes (`theme.config_dir`),
    strings, comments, raw blocks and text outside Jinja stay as they are.
    Text that is not valid Jinja is returned unchanged.
    """
    if "{" not in text or not any(name in text for name in _PATH_VARIABLES):
        return text
    try:
        # the lexer alone accepts an unclosed "{{ config_dir"
        _lexer_env.parse(text)
        tokens = list(_lexer_env.lex(text))
    except jinja2.TemplateSyntaxError:
        return text

    # Jinja reads "\r\n" and "\r" as "\n". `source` is the text as the lexer
    # sees it, and `origin[i]` is where source[i] sits in `text`.
    source_chars: list[str] = []
    origin: list[int] = []
    i = 0
    while i < len(text):
        origin.append(i)
        if text[i] == "\r":
            source_chars.append("\n")
            i += 2 if text.startswith("\r\n", i) else 1
        else:
            source_chars.append(text[i])
            i += 1
    source = "".join(source_chars)

    # Token values appear in order in the source. The lexer only drops the
    # whitespace that `{%-` and `-%}` strip, so each value is found after
    # the previous one with nothing but whitespace in between.
    located: list[tuple[str, str, int]] = []
    cursor = 0
    for _, kind, value in tokens:
        index = source.find(value, cursor)
        if index < 0 or source[cursor:index].strip():
            return text
        cursor = index + len(value)
        if kind != "whitespace":
            located.append((kind, value, index))

    # A name the text binds itself, as in `{% set config_dir = ... %}` or a
    # macro parameter, cannot be told apart from the path variable.
    block: list[tuple[str, str, int]] | None = None
    for kind, value, index in located:
        if kind == "block_begin":
            block = []
        elif kind == "block_end":
            if block and _binds_path_variable(block):
                return text
            block = None
        elif block is not None:
            block.append((kind, value, index))

    names: list[tuple[int, str]] = []
    depth = 0
    for n, (kind, value, index) in enumerate(located):
        if kind == "operator" and value in "()":
            depth += 1 if value == "(" else -1
        if kind != "name" or value not in _PATH_VARIABLES:
            continue
        before = located[n - 1][1] if n else ""
        after = located[n + 1][1] if n + 1 < len(located) else ""
        # skip attributes (`theme.config_dir`) and keyword argument labels
        # (`helper(config_dir=...)`)
        if before == "." or (depth and after == "="):
            continue
        names.append((origin[index], value))

    for index, name in reversed(names):
        text = text[:index] + name.upper() + text[index + len(name) :]
    return text


def _binds_path_variable(block: list[tuple[str, str, int]]) -> bool:
    """
    Whether a `{% %}` block binds a name that is a lowercase path variable.

    Bound names are the targets of `set`, `for` and `with`, a macro's name
    and parameters, the parameters of `{% call(...) %}`, and imported names.

    Args:
        block: The block's tokens, without `{%` and `%}`.
    """
    keyword = block[0][1]
    rest = block[1:]
    if keyword == "call" and (not rest or rest[0][1] != "("):
        return False

    bound: list[str] = []
    depth = 0
    previous = ""
    for n, (kind, value, _) in enumerate(rest):
        following = rest[n + 1][1] if n + 1 < len(rest) else ""
        if kind == "operator" and value in ("(", "[", "{"):
            depth += 1
        elif kind == "operator" and value in (")", "]", "}"):
            depth -= 1
            if keyword in ("macro", "call") and depth == 0:
                break  # end of the parameter list
        elif kind == "operator" and value == "=" and depth == 0:
            if keyword == "set":
                break  # the rest is the value
        elif kind == "name" and previous != ".":
            if keyword == "for" and value == "in" and depth == 0:
                break  # the rest is the iterable
            starts_parameter = depth == 1 and previous in ("(", ",")
            if (
                (keyword in ("set", "for", "import", "from") and depth == 0)
                or (keyword == "with" and depth == 0 and following == "=")
                or (keyword == "macro" and (n == 0 or starts_parameter))
                or (keyword == "call" and starts_parameter)
            ):
                bound.append(value)
        previous = value
    return any(name in _PATH_VARIABLES for name in bound)


def _migrate_path_variables(data: dict[str, Any]) -> dict[str, Any] | None:
    """
    Rename lowercase path variables used in Jinja to uppercase.

    `{{config_dir}}/kitty` becomes `{{CONFIG_DIR}}/kitty`, and the same for
    `home_dir`, `pimp_config_dir`, `module_dir`, `templates_dir` and
    `files_dir`.

    Args:
        data: Module data in on_events format.

    Returns:
        Migrated dict or None if no string used a lowercase path variable.
    """
    found = False

    def convert(value: Any) -> Any:
        nonlocal found
        if isinstance(value, str):
            converted = _upper_path_variables(value)
            found = found or converted != value
            return converted
        if isinstance(value, dict):
            return {k: convert(v) for k, v in value.items()}
        if isinstance(value, list):
            return [convert(v) for v in value]
        return value

    migrated: dict[str, Any] = convert(data)
    if not found:
        return None
    log.info("renaming lowercase path variables, such as config_dir, to uppercase")
    return migrated


_STAGES = ("before_theme_apply", "theme_apply", "after_theme_apply")
# Hooks that take lifecycle actions but that core never runs.
_UNRUN_HOOKS = ("theme_applied", "themes_changed")


def _migrate_wait_for(data: dict[str, Any]) -> dict[str, Any] | None:
    """
    Move `wait_for` actions at the start of an apply stage into `after`.

    `wait_for` actions in hooks that core never runs are dropped.

    Args:
        data: Module data in on_events format.

    Returns:
        Migrated dict or None if no `wait_for` action was found.

    Raises:
        Exception: If a `wait_for` action follows another action in its stage.
    """
    on_events = data.get("on_events")
    if not isinstance(on_events, dict):
        return None

    after = data.get("after", [])
    if isinstance(after, str):
        after = [after]
    # Leave any other shape for validation to reject.
    if not isinstance(after, list) or not all(isinstance(n, str) for n in after):
        return None
    after = list(after)
    new_on_events: dict[str, Any] = {}
    found = False
    for event, actions in on_events.items():
        if event in _UNRUN_HOOKS and isinstance(actions, list):
            kept = [action for action in actions if not _is_wait_for(action)]
            if len(kept) < len(actions):
                log.info(f'removing "wait_for" from "{event}", which never runs')
                found = True
            if kept or len(kept) == len(actions):
                new_on_events[event] = kept
            continue
        # Unknown hooks stay as they are, for validation to reject.
        if event not in _STAGES or not isinstance(actions, list):
            new_on_events[event] = actions
            continue
        leading = 0
        while leading < len(actions) and _is_wait_for(actions[leading]):
            leading += 1
        for action in actions[leading:]:
            if _is_wait_for(action):
                raise Exception(
                    f'"wait_for" for module "{action.get("module")}" follows another '
                    f'action in "{event}": list that module under "after:" instead'
                )
        for action in actions[:leading]:
            module = action.get("module")
            if not isinstance(module, str):
                raise Exception(f'"wait_for" action in "{event}" has no module')
            if module not in after:
                after.append(module)
        found = found or leading > 0
        # Drop a stage that held only wait_for actions.
        if actions[leading:] or not leading:
            new_on_events[event] = actions[leading:]

    if not found:
        return None
    migrated = {**data, "on_events": new_on_events}
    if after or "after" in data:
        migrated["after"] = after
    return migrated


def _is_wait_for(action: Any) -> bool:
    """Check if an action dict is a `wait_for` action."""
    return isinstance(action, dict) and action.get("action") == "wait_for"


def _migrate_pre_0_5(data: dict[str, Any]) -> dict[str, Any] | None:
    """
    Migrate module data from old syntax to on_events/scripts format.

    Returns migrated data if old syntax detected, None if already current.

    Args:
        data: Module data with possible old syntax.

    Returns:
        Migrated dict or None if no migration needed.
    """
    if not _has_old_syntax(data):
        return None

    migrated: dict[str, Any] = {}
    module_name = data.get("name", "")

    def convert_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted = []
        for action in actions:
            if action.get("action") == "python":
                action = _migrate_python_action(action, module_name)
            converted.append(action)
        return converted

    for key, value in data.items():
        if key == "name":
            continue
        if key in ("enabled", "os"):
            migrated[key] = value
            continue

        if key == "init":
            on_events = migrated.setdefault("on_events", {})
            on_events["module_install"] = convert_actions(value)

        elif key == "pre_run":
            on_events = migrated.setdefault("on_events", {})
            on_events["before_theme_apply"] = convert_actions(value)

        elif key == "run":
            on_events = migrated.setdefault("on_events", {})
            on_events["theme_apply"] = convert_actions(value)

        elif key == "commands":
            migrated["scripts"] = {}
            for script_name, script_value in value.items():
                # Handle both single action dict and list of actions
                if isinstance(script_value, list):
                    actions = script_value
                else:
                    actions = [script_value]

                # Add action="python" to each action that has "function"
                for action in actions:
                    if "function" in action and "action" not in action:
                        action["action"] = "python"

                migrated["scripts"][script_name] = convert_actions(actions)

        else:
            migrated[key] = value

    return migrated

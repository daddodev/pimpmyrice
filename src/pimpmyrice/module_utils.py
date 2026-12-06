from __future__ import annotations

import asyncio
import contextvars
import errno
import heapq
import importlib.util
import inspect
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum, auto
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Awaitable, Coroutine, Literal, Union
from uuid import uuid4

import psutil
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    computed_field,
    field_validator,
    model_serializer,
)
from pydantic.json_schema import SkipJsonSchema

from pimpmyrice.config_paths import (
    CLIENT_OS,
    HOME_DIR,
    MODULES_DIR,
    PIMP_RUNTIME_DIR,
    Os,
)
from pimpmyrice.exceptions import IfCheckFailed
from pimpmyrice.files import load_yaml
from pimpmyrice.logger import current_module
from pimpmyrice.template import (
    parse_string_vars,
    render_template_file,
)
from pimpmyrice.utils import AttrDict, Timer, is_process_running

if TYPE_CHECKING:
    from pimpmyrice.theme import ThemeManager

log = logging.getLogger(__name__)


class ModuleState(Enum):
    """Execution state for a module action pipeline."""

    PENDING = auto()
    RUNNING = auto()
    COMPLETED = auto()
    FAILED = auto()
    SKIPPED = auto()


def module_context_wrapper(
    module_name: str, modules_state: dict[str, ModuleState], coro: Awaitable[Any]
) -> Coroutine[Any, Any, Any]:
    """
    Wrap a coroutine to track and log module execution state and timing.

    Args:
        module_name (str): Module name being executed.
        modules_state (dict[str, ModuleState]): Shared state map to update.
        coro (Awaitable[Any]): Awaitable to execute.

    Returns:
        Coroutine[Any, Any, Any]: Wrapped coroutine that manages state.
    """

    async def wrapped() -> Any:
        timer = Timer()
        token = current_module.set(module_name)
        modules_state[module_name] = ModuleState.RUNNING
        try:
            r = await coro
            modules_state[module_name] = ModuleState.COMPLETED
            log.info(f"done in {timer.elapsed:.2f} sec")
            return r
        except IfCheckFailed as e:
            modules_state[module_name] = ModuleState.SKIPPED
            log.debug(str(e))
        except Exception as e:
            modules_state[module_name] = ModuleState.FAILED
            log.debug("exception:", exc_info=e)
            log.error(str(e))
        finally:
            current_module.reset(token)

    return wrapped()


def add_action_type_to_schema(
    action_type: str,
    schema: dict[str, Any],
) -> None:
    """
    Mutate a JSON schema to include the action discriminator field.

    Args:
        action_type (str): Discriminator value to set.
        schema (dict[str, Any]): Schema to mutate in place.

    Returns:
        None
    """
    schema["properties"]["action"] = {
        "title": "Action type",
        "type": "string",
        "const": action_type,
    }
    if "action" not in schema.get("required", []):
        schema.setdefault("required", []).append("action")


class BaseAction(BaseModel):
    """Common base of module actions."""

    model_config = ConfigDict(extra="forbid")

    action: str

    @model_serializer(mode="wrap")
    def _keep_action(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # `exclude_defaults` would drop the `action` discriminator, which every
        # action in module.yaml needs.
        data: dict[str, Any] = handler(self)
        return {"action": self.action, **data}


class ShellAction(BaseAction):
    """Execute a shell command, optionally detached."""

    action: Literal["shell"] = Field(default="shell")
    module_name: SkipJsonSchema[str] = Field(exclude=True)
    command: str
    detached: bool = False

    model_config = ConfigDict(
        json_schema_extra=partial(add_action_type_to_schema, "shell")
    )

    async def run(self, theme_dict: AttrDict) -> None:
        """
        Render and execute the shell command.

        Args:
            theme_dict (AttrDict): Theme dictionary to render placeholders.

        Returns:
            None
        """
        cmd = parse_string_vars(
            string=self.command,
            module_name=self.module_name,
            theme_dict=theme_dict,
        )

        if self.detached:
            run_shell_command_detached(cmd)
            log.debug(f'command "{cmd}" started in background')
            return

        r = await run_shell_command(cmd)

        if r.returncode != 0:
            raise Exception(
                f'command "{cmd}" exited with code {r.returncode}\n'
                f"stdout: {r.out}\n"
                f"stderr: {r.err}"
            )

        if r.err:
            log.warning(f'command "{cmd}" returned errors:\n{r.err}')

        log.debug(f'executed "{cmd}"')


class FileAction(BaseAction):
    """Render a template file and write it to a target path."""

    action: Literal["file"] = Field(default="file")
    module_name: SkipJsonSchema[str] = Field(exclude=True)
    target: str
    template: str | SkipJsonSchema[None] = Field(
        default=None,
        description="template in templates/, defaults to <target file name>.j2",
    )

    model_config = ConfigDict(
        json_schema_extra=partial(add_action_type_to_schema, "file")
    )

    @property
    def template_name(self) -> str:
        """`template`, or `<target file name>.j2` when unset."""
        return self.template or f"{Path(self.target).name}.j2"

    async def run(self, theme_dict: AttrDict, out_dir: Path | None = None) -> None:
        """
        Render the module template and write it to the computed target path.

        Args:
            theme_dict (AttrDict): Theme dictionary used for rendering.
            out_dir (Path | None): Optional base directory for output.

        Returns:
            None
        """
        template = Path(
            parse_string_vars(
                string=str(
                    MODULES_DIR / self.module_name / "templates" / self.template_name
                ),
                module_name=self.module_name,
                theme_dict=theme_dict,
            )
        )
        target = Path(
            parse_string_vars(
                string=self.target,
                module_name=self.module_name,
                theme_dict=theme_dict,
            )
        )

        if out_dir:
            target = export_path(target, out_dir)
            # The export directory starts empty, so an existing file means two
            # targets map to the same place, such as ~/_root/x and /x.
            if target.exists():
                raise Exception(f'another file action already exported "{target}"')

        if not target.parent.exists():
            target.parent.mkdir(parents=True, exist_ok=True)

        processed_data = render_template_file(template, theme_dict)

        with open(target, "w", encoding="utf-8") as f:
            f.write(processed_data)

        log.debug(f'generated "{target}"')


class PythonAction(BaseAction):
    """Invoke an async Python function from a module file."""

    action: Literal["python"] = Field(default="python")
    module_name: SkipJsonSchema[str] = Field(exclude=True)
    py_file_path: str
    function_name: str

    model_config = ConfigDict(
        json_schema_extra=partial(add_action_type_to_schema, "python")
    )

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        """
        Load and invoke the configured function (sync or async).

        Args:
            *args (Any): Positional arguments for the function.
            **kwargs (Any): Keyword arguments for the function.

        Returns:
            Any: Result returned by the function.
        """
        file_path = Path(self.py_file_path)

        if not file_path.is_absolute():
            file_path = MODULES_DIR / self.module_name / file_path

        fn = get_func_from_py_file(file_path, self.function_name)

        log.debug(f"{file_path}: {self.function_name} loaded")

        if inspect.iscoroutinefunction(fn):
            res = await fn(*args, **kwargs)
        else:
            # A thread cannot be stopped, so on cancellation wait for it to
            # finish before the caller releases its lock. The thread starts
            # before the first await and sets `done` itself, so neither a
            # repeated cancel nor loop teardown can end the wait early.
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[Any] = loop.create_future()
            done = threading.Event()
            ctx = contextvars.copy_context()

            def deliver(ok: bool, value: Any) -> None:
                if fut.done():
                    return
                if ok:
                    fut.set_result(value)
                elif isinstance(value, StopIteration):
                    # futures refuse StopIteration (Python < 3.12 would hang)
                    fut.set_exception(RuntimeError(f"function raised {value!r}"))
                else:
                    fut.set_exception(value)

            def sync_wrapper() -> None:
                ok: bool = True
                value: Any = None
                try:
                    value = ctx.run(fn, *args, **kwargs)
                except BaseException as e:
                    ok, value = False, e
                finally:
                    done.set()
                try:
                    loop.call_soon_threadsafe(deliver, ok, value)
                except RuntimeError:
                    # The loop closed while the function ran.
                    pass

            threading.Thread(target=sync_wrapper, name=self.function_name).start()
            try:
                res = await asyncio.shield(fut)
            except asyncio.CancelledError:
                # Nobody reads the result now; drop it instead of logging it.
                fut.cancel()
                while not done.is_set():
                    try:
                        await asyncio.shield(asyncio.sleep(0.05))
                    except asyncio.CancelledError:
                        pass
                raise

        log.debug(f"{file_path.name}: {self.function_name} returned:\n{res}")

        return res


class IfRunningAction(BaseAction):
    """Conditionally gate execution based on a process running/not running."""

    action: Literal["if_running"] = Field(default="if_running")
    module_name: SkipJsonSchema[str] = Field(exclude=True)
    program_name: str
    should_be_running: bool = True

    model_config = ConfigDict(
        json_schema_extra=partial(add_action_type_to_schema, "if_running")
    )

    async def run(self, _: AttrDict) -> None:
        """
        Check if `program_name` state matches `should_be_running`.

        Args:
            _ (AttrDict): Unused theme dictionary.

        Returns:
            None
        """
        running = is_process_running(self.program_name)
        if self.should_be_running != running:
            raise IfCheckFailed(f"{self.__str__()} returned false")

    def __str__(self) -> str:
        """Human-readable description of the running check."""
        return f'if "{self.program_name}" {"running" if self.should_be_running else "not running"}'


class LinkAction(BaseAction):
    """Create a symbolic link from module-managed origin to destination."""

    action: Literal["link"] = Field(default="link")
    module_name: SkipJsonSchema[str] = Field(exclude=True)
    origin: str
    destination: str

    model_config = ConfigDict(
        json_schema_extra=partial(add_action_type_to_schema, "link")
    )

    async def run(self) -> None:
        """
        Create the symlink, ensuring destination does not already exist.

        Returns:
            None
        """
        origin_path = Path(parse_string_vars(self.origin, module_name=self.module_name))
        destination_path = Path(
            parse_string_vars(self.destination, module_name=self.module_name)
        )

        if not origin_path.is_absolute():
            origin_path = MODULES_DIR / self.module_name / "files" / origin_path

        if destination_path.exists():
            raise Exception(
                f'cannot link destination "{destination_path}" to origin "{origin_path}", destination already exists'
            )
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(
            origin_path,
            destination_path,
            target_is_directory=origin_path.is_dir(),
        )
        # action.destination.hardlink_to(action.origin)
        log.info(f'init: "{destination_path}" linked to "{origin_path}"')


class AppendAction(BaseAction):
    """Append a string content to a destination file."""

    action: Literal["append"] = Field(default="append")
    module_name: SkipJsonSchema[str] = Field(exclude=True)
    target: str
    content: str

    model_config = ConfigDict(
        json_schema_extra=partial(add_action_type_to_schema, "append")
    )

    async def run(self) -> None:
        """
        Append the content to the destination file, ensuring it isn't already present.

        Returns:
            None
        """

        destination_path = Path(
            parse_string_vars(self.target, module_name=self.module_name)
        )

        if not destination_path.exists():
            raise Exception(
                f'cannot append to destination "{destination_path}", file does not exist'
            )

        parsed_content = parse_string_vars(
            self.content,
            module_name=self.module_name,
        )

        with open(destination_path, "r+", encoding="utf-8") as f:
            existing_content = f.read()
            if parsed_content in existing_content:
                log.info(
                    f'init: skipping appending content to "{destination_path}", content already present'
                )
                return
            f.write(f"\n{parsed_content}")

        log.info(f'init: appended content to "{destination_path}"')


# Action type unions for different lifecycle stages
ModuleInitAction = Annotated[
    Union[LinkAction, AppendAction], Field(discriminator="action")
]
ModuleLifecycleAction = Annotated[
    Union[ShellAction, FileAction, PythonAction, IfRunningAction],
    Field(discriminator="action"),
]
ModuleScriptAction = Annotated[
    Union[ShellAction, FileAction, PythonAction, IfRunningAction],
    Field(discriminator="action"),
]


class OnEvents(BaseModel):
    """Lifecycle hooks for module execution."""

    model_config = ConfigDict(extra="forbid")

    module_install: list[ModuleInitAction] = []
    before_theme_apply: list[ModuleLifecycleAction] = []
    theme_apply: list[ModuleLifecycleAction] = []
    after_theme_apply: list[ModuleLifecycleAction] = []
    theme_applied: list[ModuleLifecycleAction] = []
    themes_changed: list[ModuleLifecycleAction] = []


class Module(BaseModel):
    """Module definition with lifecycle hooks and scripts."""

    model_config = ConfigDict(extra="forbid")

    name: SkipJsonSchema[str] = Field(exclude=True)
    os: list[Os] = list(Os)
    after: list[str] = []
    on_events: OnEvents = Field(default_factory=OnEvents)
    scripts: dict[str, list[ModuleScriptAction]] = {}
    _enabled: bool = PrivateAttr(default=True)

    # Set from the config's disabled_modules, so module.yaml cannot hold it,
    # but dumps include it for the daemon.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def enabled(self) -> bool:
        """Whether the module is enabled: not in the config's disabled_modules."""
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = value

    @field_validator("after", mode="before", json_schema_input_type=str | list[str])
    @classmethod
    def wrap_single_after(cls, value: Any) -> Any:
        """Accept `after: name` for `after: [name]`, and only a name or a list."""
        if isinstance(value, str):
            return [value]
        # pydantic would also turn a set or a tuple into a list
        if not isinstance(value, list):
            raise ValueError("expected a module name or a list of module names")
        return value

    @property
    def compatible(self) -> bool:
        """Whether the module supports the current OS."""
        return CLIENT_OS in self.os

    @property
    def has_theme_actions(self) -> bool:
        """Whether any apply stage has actions."""
        return bool(
            self.on_events.before_theme_apply
            or self.on_events.theme_apply
            or self.on_events.after_theme_apply
        )

    async def execute_script(
        self, script_name: str, tm: ThemeManager, *args: Any, **kwargs: Any
    ) -> None:
        """
        Execute a named script defined in the module.

        Args:
            script_name (str): Script key.
            tm (ThemeManager): Theme manager instance.
            *args (Any): Positional arguments for the script.
            **kwargs (Any): Keyword arguments for the script.

        Returns:
            None
        """
        if script_name not in self.scripts:
            raise Exception(
                f'script "{script_name}" not found in [{", ".join(self.scripts.keys())}]'
            )

        for action in self.scripts[script_name]:
            if isinstance(action, PythonAction):
                await action.run(tm, *args, **kwargs)
            else:
                raise Exception(
                    f'script action type "{type(action).__name__}" not supported'
                )

    async def execute_init(self) -> None:
        """
        Run module_install actions and set up file/template links.

        Returns:
            None
        """
        # Run module_install actions
        for init_action in self.on_events.module_install:
            if isinstance(init_action, (LinkAction, AppendAction)):
                await init_action.run()
            else:
                raise Exception(
                    f'module_install action type "{type(init_action).__name__}" not supported'
                )

        # Setup file template links for theme_apply actions
        for action in self.on_events.theme_apply:
            if isinstance(action, FileAction):
                target = Path(
                    parse_string_vars(
                        string=action.target,
                        module_name=self.name,
                    )
                ).absolute()
                copy_path = target.with_name(f"{target.name}.bkp")
                if copy_path.exists():
                    log.info(f'keeping existing backup "{copy_path}"')
                elif target.exists():
                    shutil.copyfile(target, copy_path)
                    log.info(f'"{target}" copied to "{copy_path.name}"')

                link_path = target.with_name(target.name + ".j2")
                template_path = Path(
                    parse_string_vars(
                        string=str(
                            MODULES_DIR / self.name / "templates" / action.template_name
                        ),
                        module_name=self.name,
                    )
                ).absolute()

                if link_path.exists() or link_path.is_symlink():
                    log.info(
                        f'skipping linking "{link_path}" to template "{template_path}", destination already exists'
                    )
                    continue

                link_path.parent.mkdir(exist_ok=True, parents=True)
                os.symlink(template_path, link_path)
                log.info(f'linked "{link_path}" to "{template_path}"')

        log.info(f'module "{self.name}" initialized')

    async def execute_before_theme_apply(
        self, theme_dict: AttrDict, out_dir: Path | None = None
    ) -> AttrDict:
        """
        Run before_theme_apply actions and allow them to transform the theme dict.
        Actions run sequentially.

        The actions see this module's `modules_styles` entry on top of the
        theme dict. The result keeps the actions' changes but not the entry,
        so later modules do not see it.

        Args:
            theme_dict (AttrDict): Input theme dictionary. Not modified.
            out_dir (Path | None): If set, export file actions only.

        Returns:
            AttrDict: Possibly modified theme dictionary.
        """
        own = self.own_style(theme_dict)
        result = self.module_theme_dict(theme_dict)

        if out_dir:
            await export_actions(self.on_events.before_theme_apply, result, out_dir)
        else:
            for action in self.on_events.before_theme_apply:
                action_res = await action.run(result)
                if action_res and isinstance(action_res, AttrDict):
                    result = action_res

        if own:
            remove_overlay(result, theme_dict, own)
        return result

    def own_style(self, theme_dict: AttrDict) -> dict[str, Any] | None:
        """
        Return this module's `modules_styles` entry, if it is a dict.

        Args:
            theme_dict (AttrDict): Theme data shared by all modules.

        Returns:
            dict[str, Any] | None: The entry, or None.
        """
        modules_styles = theme_dict.get("modules_styles")
        own = (
            modules_styles.get(self.name) if isinstance(modules_styles, dict) else None
        )
        return own if isinstance(own, dict) else None

    def module_theme_dict(self, theme_dict: AttrDict) -> AttrDict:
        """
        Copy the theme_dict with this module's `modules_styles` entry on top.

        A base style may lack `modules_styles` or hold a non-dict there; the
        theme_dict is then copied unchanged.

        Args:
            theme_dict (AttrDict): Theme data shared by all modules.

        Returns:
            AttrDict: The copy this module renders with.
        """
        own = self.own_style(theme_dict)
        if own is not None:
            return theme_dict + own
        return deepcopy(theme_dict)

    async def execute_theme_apply(
        self,
        theme_dict: AttrDict,
        out_dir: Path | None = None,
    ) -> None:
        """
        Run theme_apply actions for the module.

        Args:
            theme_dict (AttrDict): Theme data for rendering/actions.
            out_dir (Path | None): If set, dump outputs instead of applying.

        Returns:
            None
        """
        theme_dict = self.module_theme_dict(theme_dict)

        if out_dir:
            await export_actions(self.on_events.theme_apply, theme_dict, out_dir)
            return

        for action in self.on_events.theme_apply:
            await action.run(theme_dict)

    async def execute_after_theme_apply(
        self,
        theme_dict: AttrDict,
        out_dir: Path | None = None,
    ) -> None:
        """
        Run after_theme_apply actions for the module.

        Args:
            theme_dict (AttrDict): Theme data for rendering/actions.
            out_dir (Path | None): If set, export file actions only.

        Returns:
            None
        """
        theme_dict = self.module_theme_dict(theme_dict)

        if out_dir:
            await export_actions(self.on_events.after_theme_apply, theme_dict, out_dir)
            return

        for action in self.on_events.after_theme_apply:
            await action.run(theme_dict)


def remove_overlay(
    result: dict[str, Any], base: dict[str, Any], overlay: dict[str, Any]
) -> None:
    """
    Undo an overlay merged with `AttrDict.__add__`, keeping later changes.

    For every leaf path the overlay set, a value still equal to the overlay's
    goes back to its value in `base`, or is removed when `base` lacks it. A
    value that differs was changed after the merge and stays.

    Args:
        result (dict[str, Any]): Overlaid and possibly changed dict, modified
            in place.
        base (dict[str, Any]): The dict before the overlay.
        overlay (dict[str, Any]): The overlay that was merged in.

    Returns:
        None
    """
    for key, value in overlay.items():
        if key not in result:
            continue
        if isinstance(value, dict) and value and isinstance(result[key], dict):
            base_value = base.get(key)
            remove_overlay(
                result[key],
                base_value if isinstance(base_value, dict) else {},
                value,
            )
            if result[key] or isinstance(base_value, dict):
                continue
        elif result[key] != value:
            continue
        # Unchanged, or an emptied dict the overlay put where `base` had none.
        if key in base:
            result[key] = deepcopy(base[key])
        else:
            del result[key]


def export_path(target: Path, out_dir: Path) -> Path:
    """
    Map a file action target under `out_dir`.

    Keeps the path relative to `HOME_DIR` when it is under it. Other paths go
    under `_root`, with the drive letter on Windows, so `/etc/foo.conf`
    becomes `out_dir/_root/etc/foo.conf` and `C:\\foo.conf` becomes
    `out_dir/_root/C/foo.conf`.

    Args:
        target (Path): Rendered target path.
        out_dir (Path): Export directory.

    Returns:
        Path: Resolved path under `out_dir`, the one to write to.
    """
    target = Path(os.path.abspath(target))

    if target.is_relative_to(HOME_DIR):
        mapped = out_dir / target.relative_to(HOME_DIR)
    else:
        mapped = out_dir / "_root"
        if target.drive:
            mapped /= target.drive.replace(":", "")
        mapped /= target.relative_to(target.anchor)

    # Return the resolved path, so the write goes where the check looked.
    resolved = mapped.resolve()
    if not resolved.is_relative_to(out_dir.resolve()):
        raise Exception(f'export target "{target}" resolves outside "{out_dir}"')
    return resolved


async def export_actions(
    actions: list[ModuleLifecycleAction], theme_dict: AttrDict, out_dir: Path
) -> None:
    """
    Run only the file actions of a stage, writing under `out_dir`.

    Args:
        actions (list[ModuleLifecycleAction]): Actions of one stage.
        theme_dict (AttrDict): Theme data for rendering.
        out_dir (Path): Export directory.

    Returns:
        None
    """
    for action in actions:
        if isinstance(action, FileAction):
            await action.run(theme_dict, out_dir=out_dir)
        else:
            log.warning(f'export: skipping "{action.action}" action')


def run_order(after: dict[str, list[str]]) -> list[str]:
    """
    Order modules so each comes after the modules in its `after` list.

    Names in an `after` list that are not keys of `after` are ignored. Ties
    are broken by name, so the order does not depend on load order.

    Args:
        after (dict[str, list[str]]): Each module's `after` list.

    Returns:
        list[str]: Module names in run order.

    Raises:
        Exception: If the `after` lists form a cycle.
    """
    deps = {name: set(names) & after.keys() for name, names in after.items()}

    dependents: dict[str, list[str]] = {name: [] for name in after}
    for name, names in deps.items():
        for dep in names:
            dependents[dep].append(name)

    waiting = {name: len(names) for name, names in deps.items()}
    ready = [name for name, count in waiting.items() if count == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        name = heapq.heappop(ready)
        order.append(name)
        for dependent in dependents[name]:
            waiting[dependent] -= 1
            if waiting[dependent] == 0:
                heapq.heappush(ready, dependent)

    if len(order) < len(after):
        # Every module left over waits on another left-over module, so
        # following those links from any of them must loop.
        left = {name for name in after if name not in order}
        path = [min(left)]
        while path[-1] not in path[:-1]:
            path.append(min(deps[path[-1]] & left))
        cycle = path[path.index(path[-1]) :]
        raise Exception(
            f'modules "{", ".join(sorted(set(cycle)))}" form a cycle in "after": '
            + " -> ".join(cycle)
        )

    return order


def validate_module_name(name: str) -> None:
    """
    Raise unless `name` is a single path component usable as a module name.

    Args:
        name (str): Module name.

    Returns:
        None
    """
    if (
        not name
        or name.startswith((".", "-"))
        or "/" in name
        or "\\" in name
        or Path(name).name != name
    ):
        raise Exception(f'invalid module name "{name}"')


def get_func_from_py_file(py_file: Path, func_name: str) -> Any:
    """
    Load a function object by name from a Python file.

    Args:
        py_file (Path): Path to the Python source file.
        func_name (str): Function name to retrieve.

    Returns:
        Any: Loaded function object.
    """
    spec = importlib.util.spec_from_file_location(f"pimp_imported_{py_file}", py_file)
    if not spec or not spec.loader:
        raise ImportError(f'could not load "{py_file}"')
    py_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(py_module)

    func = getattr(py_module, func_name)

    return func


def run_shell_command_detached(command: str, cwd: Path | None = None) -> None:
    """
    Start a shell command in the background without waiting for it.

    Args:
        command (str): Command string to execute.
        cwd (Path | None): Working directory. Defaults to None.

    Returns:
        None
    """
    if sys.platform == "win32":
        subprocess.Popen(
            shlex.split(command),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            cwd=cwd,
        )
        return

    subprocess.Popen(
        shlex.split(command),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=os.setpgrp,
        cwd=cwd,
    )


@dataclass
class ShellResponse:
    """Captured result of a shell command execution."""

    out: str
    err: str
    returncode: int


class GitCloneError(Exception):
    """Raised when git fails to clone a module repository."""


async def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill `proc` and its descendants, then wait for `proc`.

    Children stay in pimp's session so that sudo and ssh can still prompt on
    the terminal; the tree is found through psutil instead of a process group.
    """
    try:
        parent = psutil.Process(proc.pid)
        processes = [*parent.children(recursive=True), parent]
    except psutil.NoSuchProcess:
        processes = []
    for p in processes:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    await proc.wait()


async def run_shell_command(command: str, cwd: Path | None = None) -> ShellResponse:
    """
    Run a shell command asynchronously and capture output.

    Args:
        command (str): Command string to execute.
        cwd (Path | None): Working directory. Defaults to None.

    Returns:
        ShellResponse: Stdout, stderr, and return code.
    """
    proc = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
    )
    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        # Stop the command before the caller releases its lock.
        await _kill_process_tree(proc)
        raise

    if proc.returncode is None:
        raise Exception("returncode is None")

    res = ShellResponse(
        out=out.decode(),
        err=err.decode(),
        returncode=proc.returncode,
    )

    return res


def load_module_conf(module_name: str) -> dict[str, Any]:
    """
    Load `conf.yaml` for a module (from `$MODULES_DIR/$MODULE_NAME/conf.yaml`).

    Args:
        module_name (str): Module name.

    Returns:
        dict[str, Any]: Parsed YAML configuration.
    """
    data = load_yaml(MODULES_DIR / module_name / "conf.yaml")
    return data


_OFFICIAL_URL = re.compile(
    r"(?:https://github\.com/|git@github\.com:)pimpmyrice-modules/[^/]+?(?:\.git)?/?",
    re.IGNORECASE,
)


_URL_USERINFO = re.compile(r"(?<=://)[^/?#\s]*@")


def redact_url(text: str) -> str:
    """
    Hide the credentials of every URL in a text, as in https://***@host.

    Args:
        text (str): A URL, or a message that may contain URLs.

    Returns:
        str: The text without `user:password@` parts.
    """
    return _URL_USERINFO.sub("***@", text)


def is_official_url(url: str) -> bool:
    """
    Whether a git URL points into the pimpmyrice-modules GitHub organization.

    Args:
        url (str): Git URL, https or git@ form.

    Returns:
        bool: True for an official module repository.
    """
    return _OFFICIAL_URL.fullmatch(url) is not None


def module_name_from_url(url: str) -> str:
    """
    Return the module name a git URL clones to: its last path component.

    Args:
        url (str): Git URL.

    Returns:
        str: Module name.

    Raises:
        Exception: If the name is not a valid module name.
    """
    # without a path, the credentials would end up in the name and its error
    url = redact_url(url)
    name = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git")
    validate_module_name(name)
    return name


def _publish_checkout(checkout: Path, dest_dir: Path, name: str) -> None:
    """
    Move a finished checkout to its module directory, which must not exist.

    shutil.move would put the checkout inside a directory created there
    since the clone started.
    """
    present = Exception(f'module "{name}" already present')
    if os.path.lexists(dest_dir):
        raise present
    try:
        os.rename(checkout, dest_dir)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            if os.path.lexists(dest_dir):
                raise present from e
            raise
    # The runtime dir is often a tmpfs, on another device than the config.
    # mkdir reserves the destination, so a failed copy removes only a
    # directory pimp created.
    try:
        os.mkdir(dest_dir)
    except FileExistsError:
        raise present from None
    try:
        shutil.copytree(checkout, dest_dir, symlinks=True, dirs_exist_ok=True)
    except BaseException:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise


async def clone_from_git(url: str, out_dir: Path = MODULES_DIR) -> str:
    """
    Clone a module from a Git repository.

    Args:
        url (str): Git URL.
        out_dir (Path): Destination modules directory. Defaults to MODULES_DIR.

    Returns:
        str: New module name.
    """
    name = module_name_from_url(url)

    dest_dir = out_dir / name
    if dest_dir.exists():
        raise Exception(f'module "{name}" already present')

    tmp_dir = PIMP_RUNTIME_DIR / str(uuid4())

    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "clone",
                "--",
                url,
                str(tmp_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except FileNotFoundError:
            raise Exception("git not found") from None

        try:
            out, err = await proc.communicate()
        except asyncio.CancelledError:
            # Stop git and its helpers before removing the checkout.
            await _kill_process_tree(proc)
            raise

        shown_url = redact_url(url)
        if out:
            log.debug(f'git clone "{shown_url}" stdout:\n{redact_url(out.decode())}')
        if err:
            log.debug(f'git clone "{shown_url}" stderr:\n{redact_url(err.decode())}')

        if proc.returncode != 0:
            raise GitCloneError(
                f"git clone failed with code {proc.returncode}:\r\n"
                f"{redact_url(err.decode())}\r\n"
                f'repository "{shown_url}" not found'
            )

        _publish_checkout(tmp_dir, dest_dir, name)
    finally:
        # gone after a rename; a cross-device copy leaves it behind
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return name


async def delete_module(module: Module) -> None:
    """
    Remove a module directory and all its contents.

    Args:
        module (Module): Module to delete.

    Returns:
        None
    """
    path = MODULES_DIR / module.name
    shutil.rmtree(path)

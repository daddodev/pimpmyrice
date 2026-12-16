from __future__ import annotations

import asyncio
import configparser
import errno
import heapq
import importlib.util
import inspect
import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Awaitable,
    Callable,
    ClassVar,
    Coroutine,
    Iterator,
    Literal,
    Union,
)
from uuid import uuid4

import psutil
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    computed_field,
    field_validator,
)
from pydantic.json_schema import SkipJsonSchema

from pimpmyrice.config_paths import (
    CLIENT_OS,
    HOME_DIR,
    MODULES_DIR,
    OS_CONFIG_DIR,
    PIMP_CONFIG_DIR,
    PIMP_RUNTIME_DIR,
    Os,
)
from pimpmyrice.exceptions import IfCheckFailed
from pimpmyrice.files import load_yaml
from pimpmyrice.logger import current_module
from pimpmyrice.progress import ModuleProgress, ProgressSink, no_progress
from pimpmyrice.template import (
    parse_string_vars,
    render_template_file,
)
from pimpmyrice.utils import (
    AttrDict,
    Timer,
    is_process_running,
    not_found,
    run_in_thread,
)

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
    module_name: str,
    modules_state: dict[str, ModuleState],
    coro: Awaitable[Any],
    errors: dict[str, str] | None = None,
) -> Coroutine[Any, Any, Any]:
    """
    Wrap a coroutine to track and log module execution state and timing.

    Args:
        module_name (str): Module name being executed.
        modules_state (dict[str, ModuleState]): Shared state map to update.
        coro (Awaitable[Any]): Awaitable to execute.
        errors (dict[str, str] | None): Gets the module's error message when
            it fails. Defaults to None.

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
            log.debug(f"done in {timer.elapsed:.2f} sec")
            return r
        except IfCheckFailed as e:
            modules_state[module_name] = ModuleState.SKIPPED
            log.debug(str(e))
        except Exception as e:
            modules_state[module_name] = ModuleState.FAILED
            if errors is not None:
                errors[module_name] = str(e)
            log.debug("exception:", exc_info=e)
            log.error(str(e))
        finally:
            current_module.reset(token)

    return wrapped()


@dataclass(frozen=True)
class ActionContext:
    """
    What a module's actions run with.

    Actions render their strings and `file` templates with `variables`: the
    theme_dict, when there is one, with the module's path variables on top.
    A `python` action finds the path variables in its theme_dict while it
    runs. They leave the theme_dict when it returns, so the next action and
    the modules that run later never get another module's paths.

    Attributes:
        module_name (str): Module whose actions run.
        theme_dict (AttrDict | None): Theme data, None outside an apply.
        out_dir (Path | None): Export directory. When set, `file` actions
            write under it and other actions do not run.
        args (tuple[Any, ...]): Positional arguments for a `python` action's
            function.
        kwargs (dict[str, Any]): Keyword arguments for that function.
    """

    module_name: str
    theme_dict: AttrDict | None = None
    out_dir: Path | None = None
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def apply(
        cls, module_name: str, theme_dict: AttrDict, out_dir: Path | None = None
    ) -> ActionContext:
        """Context for an apply stage, where `python` actions get the theme_dict."""
        return cls(module_name, theme_dict, out_dir, args=(theme_dict,))

    @property
    def module_dir(self) -> Path:
        """The module's directory."""
        return MODULES_DIR / self.module_name

    @property
    def path_variables(self) -> dict[str, Path]:
        """The directories actions can name, such as `CONFIG_DIR`."""
        return {
            "HOME_DIR": HOME_DIR,
            "CONFIG_DIR": OS_CONFIG_DIR,
            "PIMP_CONFIG_DIR": PIMP_CONFIG_DIR,
            "MODULE_DIR": self.module_dir,
            "TEMPLATES_DIR": self.module_dir / "templates",
            "FILES_DIR": self.module_dir / "files",
        }

    @property
    def variables(self) -> dict[str, Any]:
        """The theme_dict with the path variables on top."""
        return {**(self.theme_dict or {}), **self.path_variables}

    def render(self, string: str) -> str:
        """Render `string` with `variables`, then expand a leading `~`."""
        return parse_string_vars(string, self.variables)

    async def call(self, fn: Callable[..., Any]) -> Any:
        """
        Call a `python` action's function with `args` and `kwargs`.

        During an apply the theme_dict holds the path variables while the
        function runs. Afterwards they leave it and the theme keys they
        shadowed come back, even if the function deleted them. An `AttrDict`
        the function built and returned, which stage 1 hands to later
        modules, loses the path variables it holds; keys it lacks stay out,
        so an empty result stays empty.

        Args:
            fn (Callable[..., Any]): Sync or async function.

        Returns:
            Any: What the function returned.
        """
        theme_dict = self.theme_dict
        if theme_dict is None:
            return await call_function(fn, *self.args, **self.kwargs)

        paths = self.path_variables
        shadowed = {k: theme_dict[k] for k in paths if k in theme_dict}
        theme_dict.update(paths)
        try:
            res = await call_function(fn, *self.args, **self.kwargs)
        finally:
            for k in paths:
                theme_dict.pop(k, None)
            theme_dict.update(shadowed)
        if isinstance(res, AttrDict) and res is not theme_dict:
            for k in paths:
                if k in res:
                    if k in shadowed:
                        res[k] = shadowed[k]
                    else:
                        del res[k]
        return res

    def output_path(self, target: Path) -> Path:
        """
        Where a `file` action writes `target`.

        Args:
            target (Path): Rendered target path.

        Returns:
            Path: The target, or on export its place under `out_dir`.
        """
        if self.out_dir is None:
            return target
        path = export_path(target, self.out_dir)
        # The export directory starts empty, so an existing file means two
        # targets map to the same place, such as ~/_root/x and /x.
        if path.exists():
            raise Exception(f'another file action already exported "{path}"')
        return path


def link_failed(link: Path, target: Path, error: OSError) -> str:
    """The message for a symlink that could not be created."""
    message = f'cannot link "{link}" to "{target}": {error.strerror or error}'
    if sys.platform == "win32":
        message += ", symlinks on Windows need Developer Mode or administrator rights"
    return message


class BaseAction(BaseModel):
    """Common base of module actions."""

    model_config = ConfigDict(extra="forbid")

    action: str
    # whether the action runs on export, when `ActionContext.out_dir` is set
    runs_on_export: ClassVar[bool] = False


class ShellAction(BaseAction):
    """Execute a shell command, optionally detached."""

    action: Literal["shell"] = "shell"
    command: str
    detached: bool = False

    async def run(self, ctx: ActionContext) -> None:
        """
        Render and execute the shell command.

        Args:
            ctx (ActionContext): Variables to render the command with.

        Returns:
            None
        """
        cmd = ctx.render(self.command)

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

    action: Literal["file"] = "file"
    runs_on_export: ClassVar[bool] = True
    target: str
    template: str | None = Field(
        default=None,
        description="template in templates/, defaults to <target file name>.j2",
    )

    @property
    def template_name(self) -> str:
        """`template`, or `<target file name>.j2` when unset."""
        return self.template or f"{Path(self.target).name}.j2"

    def template_path(self, ctx: ActionContext) -> Path:
        """The rendered template path, in the module's `templates/`."""
        # Rendered whole, so a name that renders to "/x.j2" stays in templates/.
        return Path(ctx.render(str(ctx.module_dir / "templates" / self.template_name)))

    def target_path(self, ctx: ActionContext) -> Path:
        """The rendered target path."""
        return Path(ctx.render(self.target))

    async def run(self, ctx: ActionContext) -> None:
        """
        Render the module template and write it to the target path.

        Args:
            ctx (ActionContext): Variables to render with, and on export the
                directory to write under.

        Returns:
            None
        """
        template = self.template_path(ctx)
        target = ctx.output_path(self.target_path(ctx))

        target.parent.mkdir(parents=True, exist_ok=True)

        processed_data = render_template_file(template, ctx.variables)

        with open(target, "w", encoding="utf-8") as f:
            f.write(processed_data)

        log.debug(f'generated "{target}"')

    def link_template(self, ctx: ActionContext) -> None:
        """
        Back up the target and link `<target>.j2` next to it to the template.

        Args:
            ctx (ActionContext): Variables to render the paths with.

        Returns:
            None
        """
        target = self.target_path(ctx).absolute()
        copy_path = target.with_name(f"{target.name}.bkp")
        if copy_path.exists() or copy_path.is_symlink():
            log.info(f'keeping existing backup "{copy_path}"')
        elif target.exists():
            # private until it has the target's mode, which a private file needs
            fd = os.open(copy_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as copy, target.open("rb") as original:
                shutil.copyfileobj(original, copy)
            shutil.copystat(target, copy_path)
            log.info(f'"{target}" copied to "{copy_path.name}"')

        link_path = target.with_name(target.name + ".j2")
        template_path = self.template_path(ctx).absolute()

        if link_path.exists() or link_path.is_symlink():
            log.info(
                f'skipping linking "{link_path}" to template "{template_path}", destination already exists'
            )
            return

        link_path.parent.mkdir(exist_ok=True, parents=True)
        try:
            os.symlink(template_path, link_path)
        except OSError as e:
            # The link only points the user at the template; applies read
            # the template from the module, so init goes on without it.
            log.warning(link_failed(link_path, template_path, e))
            return
        log.info(f'linked "{link_path}" to "{template_path}"')


class PythonAction(BaseAction):
    """Invoke an async Python function from a module file."""

    action: Literal["python"] = "python"
    py_file_path: str
    function_name: str

    async def run(self, ctx: ActionContext) -> Any:
        """
        Load and invoke the configured function (sync or async).

        Args:
            ctx (ActionContext): Module directory and the function's
                arguments.

        Returns:
            Any: Result returned by the function.
        """
        file_path = Path(self.py_file_path)

        if not file_path.is_absolute():
            file_path = ctx.module_dir / file_path

        fn = get_func_from_py_file(file_path, self.function_name)

        log.debug(f"{file_path}: {self.function_name} loaded")

        res = await ctx.call(fn)

        log.debug(f"{file_path.name}: {self.function_name} returned:\n{res}")

        return res


class IfRunningAction(BaseAction):
    """Conditionally gate execution based on a process running/not running."""

    action: Literal["if_running"] = "if_running"
    program_name: str
    should_be_running: bool = True

    async def run(self, _ctx: ActionContext) -> None:
        """
        Check if `program_name` state matches `should_be_running`.

        Args:
            _ctx (ActionContext): Unused.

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

    action: Literal["link"] = "link"
    origin: str
    destination: str

    async def run(self, ctx: ActionContext) -> None:
        """
        Create the symlink, ensuring destination does not already exist.

        Args:
            ctx (ActionContext): Variables to render the paths with.

        Returns:
            None
        """
        origin_path = Path(ctx.render(self.origin))
        destination_path = Path(ctx.render(self.destination))

        if not origin_path.is_absolute():
            origin_path = ctx.module_dir / "files" / origin_path

        if destination_path.exists():
            raise Exception(
                f'cannot link destination "{destination_path}" to origin "{origin_path}", destination already exists'
            )
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(
                origin_path,
                destination_path,
                target_is_directory=origin_path.is_dir(),
            )
        except OSError as e:
            raise Exception(link_failed(destination_path, origin_path, e)) from e
        # action.destination.hardlink_to(action.origin)
        log.info(f'init: "{destination_path}" linked to "{origin_path}"')


class AppendAction(BaseAction):
    """Append a string content to a destination file."""

    action: Literal["append"] = "append"
    target: str
    content: str

    async def run(self, ctx: ActionContext) -> None:
        """
        Append the content to the destination file, ensuring it isn't already present.

        Args:
            ctx (ActionContext): Variables to render the path and content with.

        Returns:
            None
        """
        destination_path = Path(ctx.render(self.target))

        if not destination_path.exists():
            raise Exception(
                f'cannot append to destination "{destination_path}", file does not exist'
            )

        parsed_content = ctx.render(self.content)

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


Stage = Literal["before_theme_apply", "theme_apply", "after_theme_apply"]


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
    # PEP 508 requirements, which python_packages installs for the module
    python_dependencies: list[str] = []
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

    @field_validator("python_dependencies")
    @classmethod
    def check_requirements(cls, value: list[str]) -> list[str]:
        """Reject entries a requirements file would read as options or comments."""
        for requirement in value:
            # each entry becomes one line of a requirements file for uv
            if not re.match(r"[A-Za-z0-9]", requirement) or re.search(
                r"[\r\n]", requirement
            ):
                raise ValueError(
                    f'"{requirement}" is not a requirement such as "requests>=2"'
                )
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
            raise not_found(
                "script", script_name, self.scripts, where=f'module "{self.name}"'
            )

        ctx = ActionContext(self.name, args=(tm, *args), kwargs=kwargs)
        for action in self.scripts[script_name]:
            if not isinstance(action, PythonAction):
                raise Exception(
                    f'script action type "{type(action).__name__}" not supported'
                )
            await action.run(ctx)

    async def execute_init(self) -> None:
        """
        Run module_install actions and set up file/template links.

        Returns:
            None
        """
        ctx = ActionContext(self.name)
        for init_action in self.on_events.module_install:
            await init_action.run(ctx)
        self.back_up_targets()
        log.info(f'module "{self.name}" initialized')

    def file_targets(self) -> set[str]:
        """The targets of its apply's `file` actions, as module.yaml writes them."""
        return {
            action.target
            for action in self.on_events.theme_apply
            if isinstance(action, FileAction)
        }

    def back_up_targets(self, known: set[str] | None = None) -> None:
        """
        Back up each file its apply writes and link the template next to it
        (`FileAction.link_template`), except the targets in `known`. An
        existing backup stays.

        Args:
            known (set[str] | None): Targets to leave alone, such as the ones
                the module had before an update.

        Returns:
            None
        """
        ctx = ActionContext(self.name)
        for action in self.on_events.theme_apply:
            if isinstance(action, FileAction) and action.target not in (known or ()):
                action.link_template(ctx)

    def stage(self, stage: Stage) -> list[ModuleLifecycleAction]:
        """The module's actions for an apply stage."""
        actions: list[ModuleLifecycleAction] = getattr(self.on_events, stage)
        return actions

    async def run_stage(
        self, stage: Stage, theme_dict: AttrDict, out_dir: Path | None = None
    ) -> AttrDict:
        """
        Run the module's actions for one apply stage, in order.

        In before_theme_apply the actions run on `theme_dict` itself, which
        goes on to every later module. A `python` action changes it in place
        or replaces it by returning a nonempty `AttrDict`. The module's
        `modules_styles` entry is not layered there; read it from
        `theme_dict.modules_styles`. The other stages run on a copy with that
        entry on top, and drop what actions return.

        Args:
            stage (Stage): Apply stage.
            theme_dict (AttrDict): Theme data shared by all modules.
            out_dir (Path | None): If set, export file actions only.

        Returns:
            AttrDict: After before_theme_apply, the theme_dict for later
                modules. After the other stages, this module's copy.
        """
        passes_on = stage == "before_theme_apply"
        if not passes_on:
            theme_dict = self.module_theme_dict(theme_dict)

        for action in stage_actions(self.stage(stage), out_dir):
            res = await action.run(ActionContext.apply(self.name, theme_dict, out_dir))
            if passes_on and res and isinstance(res, AttrDict):
                theme_dict = res

        return theme_dict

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
        modules_styles = theme_dict.get("modules_styles")
        own = (
            modules_styles.get(self.name) if isinstance(modules_styles, dict) else None
        )
        if isinstance(own, dict):
            return theme_dict + own
        return deepcopy(theme_dict)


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


def stage_actions(
    actions: list[ModuleLifecycleAction], out_dir: Path | None
) -> Iterator[ModuleLifecycleAction]:
    """
    Yield the actions of a stage that run.

    On export only the actions that write files run; the others are logged
    and skipped.

    Args:
        actions (list[ModuleLifecycleAction]): Actions of one stage.
        out_dir (Path | None): Export directory, None outside an export.

    Yields:
        ModuleLifecycleAction: Each action to run, in order.
    """
    for action in actions:
        if out_dir and not action.runs_on_export:
            log.warning(f'export: skipping "{action.action}" action')
            continue
        yield action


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


async def run_stages(
    modules: dict[str, Module],
    theme_dict: AttrDict,
    out_dir: Path | None = None,
    progress: ProgressSink = no_progress,
) -> dict[str, ModuleState]:
    """
    Run the three apply stages for `modules`.

    1. before_theme_apply runs one module at a time. Each module gets a copy
       of the theme_dict, and when it completes its copy becomes the
       theme_dict for every later module and stage.
    2. theme_apply runs modules in parallel. A module starts once every
       module in its `after` list has finished this stage.
    3. after_theme_apply runs one module at a time.

    Stages 1 and 3 order their modules by their `after` lists, then by name.
    A listed module that does not run in a stage holds nothing up, and one
    that failed lets its dependents run with a warning. A failed or skipped
    module runs no later stage. On cancellation every stage 2 module stops
    before this returns.

    Each module reports to `progress` when its first stage starts and when it
    will run no more stages.

    Args:
        modules (dict[str, Module]): Modules to run, by name.
        theme_dict (AttrDict): Generated theme dictionary.
        out_dir (Path | None): Export directory, None outside an export.
        progress (ProgressSink): Gets each module's progress.

    Returns:
        dict[str, ModuleState]: Final state of each module in `modules`.

    Raises:
        Exception: If the `after` lists form a cycle, before any module runs.
    """
    states = {name: ModuleState.PENDING for name in modules}

    # Fail on a cycle before any module runs. Each stage then orders its own
    # modules, so a module that is not in a stage does not change the name
    # order of the others there.
    run_order({name: module.after for name, module in modules.items()})

    def stage_order(names: list[str]) -> list[str]:
        return run_order({name: modules[name].after for name in names})

    def eligible(name: str) -> bool:
        """Whether `name` has not failed or been skipped in an earlier stage."""
        return states[name] not in (ModuleState.FAILED, ModuleState.SKIPPED)

    warned: set[tuple[str, str]] = set()
    timers: dict[str, Timer] = {}
    errors: dict[str, str] = {}

    def last_stage(name: str) -> Stage:
        events = modules[name].on_events
        if events.after_theme_apply:
            return "after_theme_apply"
        if events.theme_apply:
            return "theme_apply"
        return "before_theme_apply"

    async def run(name: str, stage: Stage, stage_dict: AttrDict) -> Any:
        """Run one stage of a module, reporting its progress."""
        if name not in timers:
            timers[name] = Timer()
            progress(ModuleProgress(module=name, status="started"))
        result = await module_context_wrapper(
            name, states, modules[name].run_stage(stage, stage_dict, out_dir), errors
        )
        elapsed = timers[name].elapsed
        if states[name] == ModuleState.FAILED:
            progress(
                ModuleProgress(
                    module=name, status="failed", elapsed=elapsed, error=errors[name]
                )
            )
        elif states[name] == ModuleState.SKIPPED:
            progress(ModuleProgress(module=name, status="skipped", elapsed=elapsed))
        elif stage == last_stage(name):
            progress(ModuleProgress(module=name, status="finished", elapsed=elapsed))
        return result

    def runnable(name: str) -> bool:
        """Whether `name` can run, warning once about failed dependencies."""
        if not eligible(name):
            return False
        for dep in modules[name].after:
            if states.get(dep) == ModuleState.FAILED and (name, dep) not in warned:
                warned.add((name, dep))
                log.warning(f'module "{dep}" failed, running "{name}" anyway')
        return True

    # Stage 1: before_theme_apply (sequential, transforms theme_dict)
    before_runners = stage_order(
        [name for name in modules if modules[name].on_events.before_theme_apply]
    )
    log.debug(f"running before_theme_apply for {len(before_runners)} modules")
    for name in before_runners:
        if not runnable(name):
            continue
        mod_res = await run(name, "before_theme_apply", deepcopy(theme_dict))
        if not eligible(name):
            continue

        if mod_res and isinstance(mod_res, AttrDict):
            theme_dict = mod_res

        states[name] = (
            ModuleState.RUNNING
            if modules[name].on_events.theme_apply
            or modules[name].on_events.after_theme_apply
            else ModuleState.COMPLETED
        )

    # Stage 2: theme_apply (parallel, each module after its `after` list)
    apply_runners = [
        name
        for name in sorted(modules)
        if modules[name].on_events.theme_apply and eligible(name)
    ]
    log.debug(f"running theme_apply for {len(apply_runners)} modules")
    finished = {name: asyncio.Event() for name in apply_runners}

    async def apply(name: str) -> None:
        try:
            for dep in modules[name].after:
                if dep in finished:
                    await finished[dep].wait()
            if runnable(name):
                await run(name, "theme_apply", theme_dict)
        finally:
            finished[name].set()

    theme_tasks = [asyncio.create_task(apply(name)) for name in apply_runners]

    try:
        for res in await asyncio.gather(*theme_tasks, return_exceptions=True):
            if isinstance(res, Exception):
                log.debug("exception:", exc_info=res)
                log.error(str(res))
    finally:
        # On cancellation, stop every task, including those waiting on a
        # dependency, before the caller releases its lock.
        for task in theme_tasks:
            task.cancel()
        await asyncio.gather(*theme_tasks, return_exceptions=True)

    # Stage 3: after_theme_apply (sequential after theme_apply)
    after_runners = stage_order(
        [
            name
            for name in modules
            if modules[name].on_events.after_theme_apply and eligible(name)
        ]
    )
    log.debug(f"running after_theme_apply for {len(after_runners)} modules")
    for name in after_runners:
        if not runnable(name):
            continue
        await run(name, "after_theme_apply", theme_dict)

    return states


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


async def call_function(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """
    Await an async function, or run a sync one in a thread.

    Args:
        fn (Callable[..., Any]): Function to call.
        *args (Any): Positional arguments.
        **kwargs (Any): Keyword arguments.

    Returns:
        Any: What the function returned.
    """
    if inspect.iscoroutinefunction(fn):
        return await fn(*args, **kwargs)
    # waits for the function on cancellation, before the lock goes
    return await run_in_thread(fn, *args, **kwargs)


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


def command_env() -> dict[str, str] | None:
    """
    The environment for module commands: pimp's own, without what PyApp adds.

    The PyApp executable starts Python with its folder (and on Windows its
    `Scripts` folder) first on PATH, and sets `PYAPP` and `PYAPP_COMMAND_NAME`.
    Left in place, `python3`, `uv` and `pimp` in a module's command would run
    pimp's bundled copies.

    Returns:
        dict[str, str] | None: The environment, or None to inherit pimp's
        when PyApp did not start it.
    """
    if "PYAPP" not in os.environ:
        return None
    python_dir = os.path.dirname(sys.executable)
    own = {
        os.path.normcase(os.path.normpath(p))
        for p in (python_dir, os.path.join(python_dir, "Scripts"))
    }
    env = {
        k: v for k, v in os.environ.items() if k not in ("PYAPP", "PYAPP_COMMAND_NAME")
    }
    entries = env.get("PATH", "").split(os.pathsep)
    # a pimp started from a module command adds its entries again
    while entries and os.path.normcase(os.path.normpath(entries[0])) in own:
        entries.pop(0)
    env["PATH"] = os.pathsep.join(entries)
    return env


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
        # Windows splits the command line itself; POSIX rules would eat
        # the backslashes in its paths. CREATE_NO_WINDOW as in
        # run_shell_command.
        subprocess.Popen(
            command,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW,
            cwd=cwd,
            env=command_env(),
        )
        return

    subprocess.Popen(
        shlex.split(command),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=os.setpgrp,
        cwd=cwd,
        env=command_env(),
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
    creationflags = 0
    if sys.platform == "win32":
        # The daemon has no console on Windows, so each command would open a
        # visible console window. GUI programs ignore the flag.
        creationflags = subprocess.CREATE_NO_WINDOW
    proc = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        env=command_env(),
        creationflags=creationflags,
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


def module_origin(module_dir: Path) -> str:
    """
    Where a module came from, read from its git remote.

    Args:
        module_dir (Path): The module's directory.

    Returns:
        str: "official" for the pimpmyrice-modules organization, the remote
            URL without credentials for another repository, or "local".
    """
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(module_dir / ".git" / "config", encoding="utf-8")
        url = parser.get('remote "origin"', "url")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return "local"
    return "official" if is_official_url(url) else redact_url(url)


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


async def run_git(module_dir: Path, *args: str) -> str:
    """
    Run git in a module's checkout, without a shell or a terminal prompt.

    Args:
        module_dir (Path): The module's directory, a git checkout.
        *args (str): git's arguments after `-C <module_dir>`.

    Returns:
        str: What git wrote on stdout.

    Raises:
        Exception: If git is missing or fails, with its stderr, URLs
            redacted.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(module_dir),
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except FileNotFoundError:
        raise Exception("git not found") from None

    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        await _kill_process_tree(proc)
        raise

    if proc.returncode != 0:
        command = next((a for a in args if not a.startswith("-")), "")
        raise Exception(
            f"git {command} failed with code {proc.returncode}:\r\n"
            f"{redact_url(err.decode()).strip()}"
        )
    return out.decode()


async def delete_module(module: Module) -> None:
    """
    Remove a module directory and all its contents.

    Args:
        module (Module): Module to delete.

    Returns:
        None
    """
    path = MODULES_DIR / module.name
    remove_tree(path)


def remove_tree(path: Path) -> None:
    """
    Remove a directory and its contents, read-only files included.

    Git marks its object files read-only, and Windows refuses to delete a
    read-only file, so on Windows a file that fails is made writable and
    removed again.

    Args:
        path (Path): Directory to remove.
    """

    def clear_read_only(
        func: Callable[[str], object], name: str, exc: BaseException
    ) -> None:
        if sys.platform != "win32" or not isinstance(exc, PermissionError):
            raise exc
        os.chmod(name, stat.S_IWRITE)
        func(name)

    shutil.rmtree(path, onexc=clear_read_only)

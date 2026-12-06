from __future__ import annotations

import asyncio
import logging
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pimpmyrice import module_utils as mutils
from pimpmyrice.config_paths import (
    CLIENT_OS,
    CORE_PID_FILE,
    MODULES_DIR,
    REPOS_BASE_ADDR,
)
from pimpmyrice.files import save_yaml
from pimpmyrice.module_utils import (
    FileAction,
    IfRunningAction,
    Module,
    ModuleState,
    OnEvents,
    PythonAction,
    ShellAction,
    module_context_wrapper,
)
from pimpmyrice.parsers import clean_module_dump, parse_module
from pimpmyrice.theme_utils import ThemeConfig, edit_config, read_config
from pimpmyrice.utils import AttrDict, Lock, Timer, is_locked

if TYPE_CHECKING:
    from pimpmyrice.theme import ThemeManager

log = logging.getLogger(__name__)

_LOCAL_HINT = f'copy the folder into "{MODULES_DIR}" and run "pimp module init NAME"'


class ModuleManager:
    """
    Manage discovery, lifecycle, and execution of modules.

    Loads modules from disk, runs their lifecycle actions, and provides
    helpers for install, clone, init, rewrite, and deletion.
    """

    def __init__(self, config: ThemeConfig) -> None:
        """
        Args:
            config (ThemeConfig): The loaded config, whose `disabled_modules`
                this manager keeps in sync with the config file.
        """
        self.config = config
        self.modules: dict[str, Module] = {}
        self.load_modules()

    def load_modules(self) -> None:
        """
        Load all modules present in `MODULES_DIR`.

        Returns:
            None
        """
        timer = Timer()

        for module_dir in MODULES_DIR.iterdir():
            if not module_dir.is_dir() or not (
                (module_dir / "module.yaml").exists()
                or (module_dir / "module.json").exists()  # migrated on load
            ):
                continue
            try:
                self.load_module(module_dir)
            except Exception as e:
                log.debug("exception:", exc_info=e)
                log.error(f'error loading module "{module_dir.name}": {e}')

        log.debug(f"{len(self.modules)} modules loaded in {timer.elapsed:.4f} sec")

    def load_module(self, module_dir: Path) -> None:
        """
        Load a single module from a directory.

        Args:
            module_dir (Path): Path containing a module manifest.

        Returns:
            None
        """
        module = parse_module(module_dir, lambda name: self.set_disabled(name, True))
        # A long-running daemon loads modules long after its config: the
        # file on disk says which are disabled now. It is read before the
        # registry changes, so a config that fails to load changes nothing.
        disabled_modules = read_config().disabled_modules
        module.enabled = module.name not in disabled_modules
        self.modules[module.name] = module
        self.sync_disabled(disabled_modules)
        log.debug(f'module "{module.name}" loaded')

    def sync_disabled(self, disabled_modules: list[str]) -> None:
        """
        Take the disabled modules saved in the config file.

        Args:
            disabled_modules (list[str]): The saved `disabled_modules`.

        Returns:
            None
        """
        self.config.disabled_modules = disabled_modules
        for name, module in self.modules.items():
            module.enabled = name not in disabled_modules

    def set_disabled(self, module_name: str, disabled: bool) -> bool:
        """
        Add a module to the config file's disabled modules, or remove it.

        Memory changes only once the config file is saved.

        Args:
            module_name (str): Module name.
            disabled (bool): Whether the module is disabled.

        Returns:
            bool: Whether the saved state changed.
        """
        changed = False

        def edit(data: dict[str, Any]) -> None:
            nonlocal changed
            names = data.get("disabled_modules") or []
            # anything but a list fails validation in edit_config
            if isinstance(names, list):
                changed = (module_name in names) != disabled
                names = [n for n in names if n != module_name]
                if disabled:
                    names.append(module_name)
            data["disabled_modules"] = names

        self.sync_disabled(edit_config(edit).disabled_modules)
        return changed

    async def run_modules(
        self,
        theme_dict: AttrDict,
        include_modules: list[str] | None = None,
        exclude_modules: list[str] | None = None,
        out_dir: Path | None = None,
    ) -> dict[str, ModuleState]:
        """
        Run lifecycle actions for eligible modules.

        Execution flow:
        1. before_theme_apply: sequential execution, can transform theme_dict
        2. theme_apply: parallel execution, main theming actions
        3. after_theme_apply: runs after theme_apply completes

        Stages 1 and 3 run modules one at a time, ordered by their `after`
        lists and then by name. In stage 2 a module starts once every module
        in its `after` list has finished that stage. A listed module that
        does not run in a stage does not hold anything up, and one that failed
        lets its dependents run with a warning. Failed or skipped modules do
        not execute their remaining stages.

        Args:
            theme_dict (AttrDict): Generated theme dictionary.
            include_modules (list[str] | None): Allowlist of module names.
            exclude_modules (list[str] | None): Denylist of module names.
            out_dir (Path | None): Optional output directory for exports.

        Returns:
            dict[str, ModuleState]: Final state of each module.
        """
        if is_locked(CORE_PID_FILE)[0]:
            raise Exception("another instance is applying a theme!")

        with Lock(CORE_PID_FILE):
            timer = Timer()

            for m in [*(include_modules or []), *(exclude_modules or [])]:
                if m not in self.modules:
                    raise Exception(f'module "{m}" not found')

            modules_state: dict[str, ModuleState] = {}

            for module_name, module in self.modules.items():
                if (
                    (include_modules and module_name not in include_modules)
                    or (exclude_modules and module_name in exclude_modules)
                    or not module.enabled
                    or not module.compatible
                    or not module.has_theme_actions
                ):
                    modules_state[module_name] = ModuleState.SKIPPED
                else:
                    modules_state[module_name] = ModuleState.PENDING

            # The daemon can reload modules while this runs, so every stage
            # uses the modules as they were when the run started.
            modules = {
                name: self.modules[name]
                for name, state in modules_state.items()
                if state == ModuleState.PENDING
            }
            if not modules:
                raise Exception(
                    f"no modules to run!\nSee {REPOS_BASE_ADDR} for available modules"
                )

            # Fail on a cycle before any module runs. Each stage then orders
            # its own modules, so a module that is not in a stage does not
            # change the name order of the others there.
            mutils.run_order({name: module.after for name, module in modules.items()})

            def stage_order(names: list[str]) -> list[str]:
                return mutils.run_order({name: modules[name].after for name in names})

            def eligible(name: str) -> bool:
                """Whether `name` has not failed or been skipped in an earlier stage."""
                return modules_state[name] not in (
                    ModuleState.FAILED,
                    ModuleState.SKIPPED,
                )

            warned: set[tuple[str, str]] = set()

            def runnable(name: str) -> bool:
                """Whether `name` can run, warning once about failed dependencies."""
                if modules_state[name] in (ModuleState.FAILED, ModuleState.SKIPPED):
                    return False
                for dep in modules[name].after:
                    if (
                        modules_state.get(dep) == ModuleState.FAILED
                        and (name, dep) not in warned
                    ):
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
                mod_res = await module_context_wrapper(
                    name,
                    modules_state,
                    modules[name].execute_before_theme_apply(
                        deepcopy(theme_dict), out_dir=out_dir
                    ),
                )
                if modules_state[name] in (ModuleState.FAILED, ModuleState.SKIPPED):
                    continue

                if mod_res and isinstance(mod_res, AttrDict):
                    theme_dict = mod_res

                modules_state[name] = (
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
                        await module_context_wrapper(
                            name,
                            modules_state,
                            modules[name].execute_theme_apply(
                                theme_dict, out_dir=out_dir
                            ),
                        )
                finally:
                    finished[name].set()

            theme_tasks = [asyncio.create_task(apply(name)) for name in apply_runners]

            try:
                for res in await asyncio.gather(*theme_tasks, return_exceptions=True):
                    if isinstance(res, Exception):
                        log.debug("exception:", exc_info=res)
                        log.error(str(res))
            finally:
                # On cancellation, stop every task, including those waiting on
                # a dependency, before the lock is released.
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
                await module_context_wrapper(
                    name,
                    modules_state,
                    modules[name].execute_after_theme_apply(
                        theme_dict, out_dir=out_dir
                    ),
                )

            # Final state accounting
            completed = skipped = failed = 0
            for state in modules_state.values():
                match state:
                    case ModuleState.COMPLETED:
                        completed += 1
                    case ModuleState.SKIPPED:
                        skipped += 1
                    case ModuleState.FAILED:
                        failed += 1

            log.info(
                f"{len(modules_state)} modules finished in {timer.elapsed:.2f} sec: "
                f"{completed} completed, {skipped} skipped, {failed} failed"
            )

            for name, state in modules_state.items():
                log.debug(f"{name}: {state.name}")

            return modules_state

    async def run_module_script(
        self,
        tm: ThemeManager,
        module_name: str,
        script: str,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """
        Execute a custom script exposed by a module.

        Args:
            tm (ThemeManager): Theme manager instance.
            module_name (str): Target module.
            script (str): Script name.
            *args (Any): Positional arguments passed to the script.
            **kwargs (Any): Keyword arguments passed to the script.

        Returns:
            None
        """
        if module_name not in self.modules:
            raise Exception(f'module "{module_name}" not found')

        module = self.modules[module_name]
        await module.execute_script(script, tm, *args, **kwargs)

    async def rewrite_modules(
        self,
        name_includes: str | None = None,
        names: list[str] | None = None,
    ) -> None:
        """
        Rewrite module manifests from in-memory state.

        Args:
            name_includes (str | None): Restrict to modules whose name contains
                this substring. Defaults to None.
            names (list[str] | None): Only modules with exactly these names.
                Defaults to None, meaning every module.

        Returns:
            None

        Raises:
            Exception: If a name in `names` is not a module.
        """
        if names:
            for module_name in names:
                if module_name not in self.modules:
                    raise Exception(f'module "{module_name}" not found')

        for module in self.modules.values():
            if names and module.name not in names:
                continue

            if name_includes and name_includes not in module.name:
                continue

            dump = module.model_dump(mode="json", exclude_defaults=True)
            dump = clean_module_dump(dump)

            save_yaml(MODULES_DIR / module.name / "module.yaml", dump)
            log.info(f'module "{module.name}" rewritten')

    async def create_module(self, module_name: str) -> None:
        """
        Scaffold a new module with example actions and files.

        Args:
            module_name (str): New module name.

        Returns:
            None
        """
        # TODO add --bare; README, LICENSE

        mutils.validate_module_name(module_name)

        log.debug(f'creating module "{module_name}"')

        if module_name in self.modules:
            raise Exception(f'module "{module_name}" already present')

        module = Module(
            name=module_name,
            on_events=OnEvents(
                theme_apply=[
                    IfRunningAction(
                        module_name=module_name,
                        program_name="someprogram",
                    ),
                    FileAction(
                        module_name=module_name,
                        target="{{module_dir}}/example_output/config",
                    ),
                    ShellAction(
                        module_name=module_name,
                        command="somecommand",
                    ),
                    PythonAction(
                        module_name=module_name,
                        py_file_path="apply.py",
                        function_name="main",
                    ),
                ]
            ),
        )
        module_path = MODULES_DIR / module.name
        if os.path.lexists(module_path):
            raise Exception(f'"{module_path}" already exists')

        # saved first, so the new module never runs before it is disabled
        self.set_disabled(module_name, True)

        try:
            module_path.mkdir()
        except BaseException:
            self.set_disabled(module_name, False)
            raise
        (module_path / "templates").mkdir()
        (module_path / "files").mkdir()

        dump = module.model_dump(mode="json", exclude_defaults=True)
        dump = clean_module_dump(dump)
        save_yaml(module_path / "module.yaml", dump)

        with open(module_path / "apply.py", "w", encoding="utf-8") as f:
            f.write(
                """async def main(theme_dict):
    print(theme_dict.wallpaper.path)
    print(theme_dict["wallpaper"].path)
    print(theme_dict)"""
            )

        self.load_module(module_path)
        await self.modules[module_name].execute_init()
        log.info(f'module "{module_name}" created')

    async def install_module(self, source: str) -> str:
        """
        Install a module from a git URL or a repo short name.

        A module from outside the official organization is only cloned,
        disabled: see `clone_module`.

        Args:
            source (str): Git URL or repo short name.

        Returns:
            str: Installed module name.
        """
        url, official = self._resolve_source(source)
        name = await self.clone_module(source)
        if not official:
            return name

        await self.modules[name].execute_init()

        log.info(f'module "{name}" installed')
        return name

    def _resolve_source(self, source: str) -> tuple[str, bool]:
        """
        Turn a module source into a git URL.

        Args:
            source (str): Git URL or repo short name.

        Returns:
            tuple[str, bool]: The URL, and whether it is an official module.

        Raises:
            Exception: If the source is a local path.
        """
        # A single path component is always a remote short name, even when a
        # folder of that name exists in the current directory.
        if source.startswith(("http://", "https://")) or re.match(
            r"^git@[^/:]+:", source
        ):
            return source, mutils.is_official_url(source)
        if (
            "/" in source
            or "\\" in source
            or source in ("", ".", "..")
            or source.startswith("~")
            or Path(source).is_absolute()
            or Path(source).drive
        ):
            raise Exception(
                f'"{mutils.redact_url(source)}" is a local path: {_LOCAL_HINT}'
            )
        return f"{REPOS_BASE_ADDR}/{source}", True

    async def clone_module(self, source: str, out_dir: str | Path = MODULES_DIR) -> str:
        """
        Clone a module from git.

        A module from outside the official organization can run any command,
        so it is cloned into MODULES_DIR disabled, and stays so until the user
        reviews it.

        Args:
            source (str): Git URL or repo short name.
            out_dir (str | Path): Destination directory. Defaults to `MODULES_DIR`.
                The module is loaded only when this is `MODULES_DIR`.

        Returns:
            str: Cloned module name.
        """
        out_dir = Path(out_dir) if out_dir else MODULES_DIR
        url, official = self._resolve_source(source)
        short_name = url != source
        into_modules = out_dir.resolve() == MODULES_DIR.resolve()

        # disabled before the module directory appears, so nothing runs it
        added = False
        if into_modules and not official:
            name = mutils.module_name_from_url(url)
            if (MODULES_DIR / name).exists():
                raise Exception(f'module "{name}" already present')
            added = self.set_disabled(name, True)

        try:
            name = await mutils.clone_from_git(url, out_dir)
        except mutils.GitCloneError as e:
            if added:
                self.set_disabled(name, False)
            if short_name:
                raise Exception(
                    f"{e}. To install a local folder instead, {_LOCAL_HINT}"
                ) from e
            raise
        except BaseException:
            if added:
                self.set_disabled(name, False)
            raise

        log.info(f'module "{name}" cloned')

        if into_modules:
            self.load_module(MODULES_DIR / name)
            if not official:
                log.warning(
                    f'module "{name}" comes from {mutils.redact_url(source)} and can '
                    "run commands on "
                    f"this machine; it is disabled; review {MODULES_DIR / name}, "
                    f'then run "pimp module init {name}" and '
                    f'"pimp module enable {name}"'
                )

        return name

    async def init_module(self, module_name: str) -> None:
        """
        Run the module initialization routine.

        Args:
            module_name (str): Module to initialize.

        Returns:
            None
        """
        if module_name not in self.modules:
            raise Exception(f'module "{module_name}" not found')

        module = self.modules[module_name]
        await module.execute_init()

    async def delete_module(self, module_name: str) -> None:
        """
        Delete a module from disk and registry.

        Args:
            module_name (str): Module to delete.

        Returns:
            None
        """
        if module_name not in self.modules:
            raise Exception(f'module "{module_name}" not found')

        module = self.modules[module_name]

        await mutils.delete_module(module)
        self.modules.pop(module_name)

        # a module installed later under this name starts enabled
        self.set_disabled(module_name, False)

        log.info(f'module "{module_name}" deleted')

    async def set_enabled(self, module_name: str, enabled: bool) -> None:
        """
        Set a module's enabled status in the config file.

        Args:
            module_name (str): Module to modify.
            enabled (bool): New enabled status.

        Returns:
            None
        """
        if module_name not in self.modules:
            raise Exception(f'module "{module_name}" not found')

        changed = self.set_disabled(module_name, not enabled)
        status = "enabled" if enabled else "disabled"
        if changed:
            log.info(f'module "{module_name}" {status}')
        else:
            log.info(f'module "{module_name}" is already {status}')

    async def list_modules(self) -> None:
        """
        Log registered modules with enabled/disabled status.

        Returns:
            None
        """
        for module_name, module in self.modules.items():
            status = "enabled" if module.enabled else "disabled"
            if not module.compatible:
                status += f", not compatible with {CLIENT_OS}"
            log.info(f"{module_name} ({status})")

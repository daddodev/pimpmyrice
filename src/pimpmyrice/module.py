from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pimpmyrice import module_utils as mutils
from pimpmyrice.changes import ChangeSink, ModuleDeleted, ModuleSaved, no_changes
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import (
    CORE_PID_FILE,
    MODULES_DIR,
    REPOS_BASE_ADDR,
)
from pimpmyrice.edit_args import child_path
from pimpmyrice.logger import current_module
from pimpmyrice.module_manifest import load_manifest, save_manifest
from pimpmyrice.module_utils import (
    FileAction,
    IfRunningAction,
    Module,
    ModuleState,
    OnEvents,
    PythonAction,
    ShellAction,
)
from pimpmyrice.progress import ModuleProgress, ProgressSink, no_progress
from pimpmyrice.python_packages import install_packages
from pimpmyrice.results import ModuleListResult, ModulesResult, ModuleSummary
from pimpmyrice.utils import AttrDict, Lock, Timer, is_locked, not_found

if TYPE_CHECKING:
    from pimpmyrice.theme import ThemeManager

log = logging.getLogger(__name__)

_LOCAL_HINT = f'copy the folder into "{MODULES_DIR}" and run "pimp module init NAME"'


def _has_manifest(module_dir: Path) -> bool:
    return module_dir.is_dir() and (
        (module_dir / "module.yaml").exists()
        or (module_dir / "module.json").exists()  # migrated on load
    )


def _hash_templates(module_dir: Path) -> dict[str, str]:
    """
    Hash each file in a module's `templates/`.

    Args:
        module_dir (Path): Module folder.

    Returns:
        dict[str, str]: SHA-256 by path relative to `templates/`. Files
            that cannot be read are left out.
    """
    templates = module_dir / "templates"
    hashes: dict[str, str] = {}
    if not templates.is_dir():
        return hashes
    for file in sorted(templates.rglob("*")):
        try:
            if file.is_file():
                digest = hashlib.sha256(file.read_bytes()).hexdigest()
                hashes[file.relative_to(templates).as_posix()] = digest
        except OSError as e:
            log.debug(f'failed to hash "{file}": {e!r}')
    return hashes


class ModuleManager:
    """
    Manage discovery, lifecycle, and execution of modules.

    Loads modules from disk, runs their lifecycle actions, and provides
    helpers for install, clone, init, rewrite, and deletion.

    The methods that add, rewrite or delete a module report it to the change
    sink. `reload_module` reports only when the module's manifest or
    templates differ from the ones loaded.
    """

    def __init__(
        self, config_file: ConfigFile, changes: ChangeSink = no_changes
    ) -> None:
        """
        Args:
            config_file (ConfigFile): The config file, whose
                `disabled_modules` set which modules are enabled.
            changes (ChangeSink): Gets each module added, changed or deleted.
        """
        self.config_file = config_file
        self._report = changes
        self.modules: dict[str, Module] = {}
        # the hash of each template when its module was loaded
        self._template_hashes: dict[str, dict[str, str]] = {}
        # Disabled modules whose packages a script or init installed in this
        # process, with the requirements they had then. They stay in every
        # later set, so the daemon never activates a set that leaves out a
        # script that may still be running.
        self._kept: dict[str, list[str]] = {}
        config_file.on_disabled_change(self._apply_disabled)
        self.load_modules()

    def load_modules(self) -> None:
        """
        Load all modules present in `MODULES_DIR`.

        Returns:
            None
        """
        timer = Timer()

        for module_dir in MODULES_DIR.iterdir():
            if not _has_manifest(module_dir):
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
        module = self._read_module(module_dir)
        self.modules[module.name] = module
        self._template_hashes[module.name] = _hash_templates(module_dir)
        log.debug(f'module "{module.name}" loaded')

    def _read_module(self, module_dir: Path) -> Module:
        """Read a module's manifest, enabled as the config says."""
        module = load_manifest(
            module_dir, lambda name: self.config_file.set_disabled(name, True)
        )
        # A long-running daemon loads modules long after its config: the
        # file on disk says which are disabled now. It is read before the
        # registry changes, so a config that fails to load changes nothing.
        self.config_file.reload()
        module.enabled = module.name not in self.config_file.config.disabled_modules
        return module

    def reload_module(self, name: str) -> bool:
        """
        Read a module's folder again, or forget the module when it is gone.

        Args:
            name (str): Module name, its folder's name.

        Returns:
            bool: Whether the manifest or a template changed, or the module
                appeared or went away.
        """
        module_dir = child_path(MODULES_DIR, name)
        if not _has_manifest(module_dir):
            if self.modules.pop(name, None) is None:
                return False
            self._template_hashes.pop(name, None)
            self._report(ModuleDeleted(name=name))
            return True

        module = self._read_module(module_dir)
        hashes = _hash_templates(module_dir)
        if (
            self.modules.get(name) == module
            and self._template_hashes.get(name) == hashes
        ):
            return False
        self.modules[name] = module
        self._template_hashes[name] = hashes
        log.debug(f'module "{name}" reloaded')
        self._report(ModuleSaved(name=name))
        return True

    def _apply_disabled(self, disabled_modules: list[str]) -> None:
        """Set each module's `enabled` from the config's disabled modules."""
        for name, module in self.modules.items():
            module.enabled = name not in disabled_modules

    async def run_modules(
        self,
        theme_dict: AttrDict,
        include_modules: list[str] | None = None,
        exclude_modules: list[str] | None = None,
        out_dir: Path | None = None,
        progress: ProgressSink = no_progress,
    ) -> dict[str, ModuleState]:
        """
        Run the apply stages of eligible modules (`module_utils.run_stages`).

        Holds the core.pid lock for the whole run. Modules that are filtered
        out, disabled, incompatible or without apply actions are skipped.

        Args:
            theme_dict (AttrDict): Generated theme dictionary.
            include_modules (list[str] | None): Allowlist of module names.
            exclude_modules (list[str] | None): Denylist of module names.
            out_dir (Path | None): Optional output directory for exports.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            dict[str, ModuleState]: Final state of each module.
        """
        if is_locked(CORE_PID_FILE)[0]:
            raise Exception("another instance is applying a theme!")

        with Lock(CORE_PID_FILE):
            timer = Timer()

            for m in [*(include_modules or []), *(exclude_modules or [])]:
                if m not in self.modules:
                    raise not_found("module", m, self.modules)

            # The daemon can reload modules while this runs, so the run uses
            # the modules as they were when it started.
            names = list(self.modules)
            modules = {
                name: module
                for name, module in self.modules.items()
                if not (
                    (include_modules and name not in include_modules)
                    or (exclude_modules and name in exclude_modules)
                    or not module.enabled
                    or not module.compatible
                    or not module.has_theme_actions
                )
            }
            if not modules:
                raise Exception(
                    f"no modules to run!\nSee {REPOS_BASE_ADDR} for available modules"
                )

            # A module that fails to install is left out of the run, which
            # must not hide a cycle that runs no module at all.
            mutils.run_order({name: m.after for name, m in modules.items()})

            # an export runs no python actions
            not_installed = (
                await self._install_for_run(modules, progress)
                if out_dir is None
                else {}
            )
            for name in not_installed:
                modules.pop(name)

            ran = await mutils.run_stages(modules, theme_dict, out_dir, progress)
            ran |= not_installed
            modules_state = {name: ran.get(name, ModuleState.SKIPPED) for name in names}

            completed = skipped = failed = 0
            for state in modules_state.values():
                match state:
                    case ModuleState.COMPLETED:
                        completed += 1
                    case ModuleState.SKIPPED:
                        skipped += 1
                    case ModuleState.FAILED:
                        failed += 1

            log.debug(
                f"{len(modules_state)} modules finished in {timer.elapsed:.2f} sec: "
                f"{completed} completed, {skipped} skipped, {failed} failed"
            )

            for name, state in modules_state.items():
                log.debug(f"{name}: {state.name}")

            return modules_state

    def python_requirements(self, extra: Module | None = None) -> list[str]:
        """
        The python_dependencies of every enabled, compatible module.

        Disabled modules whose packages a script or init installed in this
        process count too, until their requirements change.

        Args:
            extra (Module | None): A module to count even when disabled, such
                as one being initialized or running a script.

        Returns:
            list[str]: Sorted, unique requirements.
        """
        modules = [
            m
            for name, m in self.modules.items()
            if m.compatible
            and (m.enabled or self._kept.get(name) == m.python_dependencies)
        ]
        if extra:
            modules.append(extra)
        return sorted({r for m in modules for r in m.python_dependencies})

    async def install_python_packages(self, module: Module) -> None:
        """
        Install the requirements in use, when `module` lists some.

        Args:
            module (Module): The module about to run Python code.

        Returns:
            None
        """
        if not module.python_dependencies:
            return
        await install_packages(self.python_requirements(module))
        if not module.enabled:
            self._kept[module.name] = list(module.python_dependencies)

    async def _install_for_run(
        self, modules: dict[str, Module], progress: ProgressSink
    ) -> dict[str, ModuleState]:
        """
        Install the requirements in use before an apply.

        Args:
            modules (dict[str, Module]): The modules about to run.
            progress (ProgressSink): Gets the progress of modules that fail.

        Returns:
            dict[str, ModuleState]: The modules that list requirements, as
                failed, when the install failed. Otherwise empty.
        """
        needing = [name for name, m in modules.items() if m.python_dependencies]
        if not needing:
            return {}
        try:
            await install_packages(self.python_requirements())
        except Exception as e:
            log.debug("exception:", exc_info=e)
            for name in needing:
                progress(ModuleProgress(module=name, status="started"))
                token = current_module.set(name)
                try:
                    log.error(str(e))
                finally:
                    current_module.reset(token)
                progress(ModuleProgress(module=name, status="failed", error=str(e)))
            return {name: ModuleState.FAILED for name in needing}
        return {}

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
            raise not_found("module", module_name, self.modules)

        module = self.modules[module_name]
        await self.install_python_packages(module)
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
                    raise not_found("module", module_name, self.modules)

        for module in self.modules.values():
            if names and module.name not in names:
                continue

            if name_includes and name_includes not in module.name:
                continue

            save_manifest(module)
            self._report(ModuleSaved(name=module.name))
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
                        program_name="someprogram",
                    ),
                    FileAction(
                        target="{{MODULE_DIR}}/example_output/config",
                    ),
                    ShellAction(
                        command="somecommand",
                    ),
                    PythonAction(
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
        self.config_file.set_disabled(module_name, True)

        try:
            module_path.mkdir()
        except BaseException:
            self.config_file.set_disabled(module_name, False)
            raise
        (module_path / "templates").mkdir()
        (module_path / "files").mkdir()

        save_manifest(module, module_path)

        with open(module_path / "apply.py", "w", encoding="utf-8") as f:
            f.write(
                """async def main(theme_dict):
    print(theme_dict.wallpaper.path)
    print(theme_dict["wallpaper"].path)
    print(theme_dict)"""
            )

        self.load_module(module_path)
        self._report(ModuleSaved(name=module_name))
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

        await self.install_python_packages(self.modules[name])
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
            added = self.config_file.set_disabled(name, True)

        try:
            name = await mutils.clone_from_git(url, out_dir)
        except mutils.GitCloneError as e:
            if added:
                self.config_file.set_disabled(name, False)
            if short_name:
                raise Exception(
                    f"{e}. To install a local folder instead, {_LOCAL_HINT}"
                ) from e
            raise
        except BaseException:
            if added:
                self.config_file.set_disabled(name, False)
            raise

        log.info(f'module "{name}" cloned')

        if into_modules:
            self.load_module(MODULES_DIR / name)
            self._report(ModuleSaved(name=name))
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
            raise not_found("module", module_name, self.modules)

        module = self.modules[module_name]
        await self.install_python_packages(module)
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
            raise not_found("module", module_name, self.modules)

        module = self.modules[module_name]

        await mutils.delete_module(module)
        self.modules.pop(module_name)
        self._template_hashes.pop(module_name, None)
        self._report(ModuleDeleted(name=module_name))

        # a module installed later under this name starts enabled
        self.config_file.set_disabled(module_name, False)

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
            raise not_found("module", module_name, self.modules)

        changed = self.config_file.set_disabled(module_name, not enabled)
        status = "enabled" if enabled else "disabled"
        if changed:
            log.info(f'module "{module_name}" {status}')
        else:
            log.info(f'module "{module_name}" is already {status}')

    async def get_modules(self, names: list[str]) -> ModulesResult:
        """
        Return modules in their JSON form.

        Args:
            names (list[str]): Module names, or empty for every module.

        Returns:
            ModulesResult: The modules, sorted by name.
        """
        for name in names:
            if name not in self.modules:
                raise not_found("module", name, self.modules)
        return ModulesResult(
            modules={
                name: module.model_dump(mode="json")
                for name, module in sorted(self.modules.items())
                if not names or name in names
            }
        )

    async def list_modules(self) -> ModuleListResult:
        """
        List the modules with their state and origin.

        Returns:
            ModuleListResult: The modules, sorted by name.
        """
        return ModuleListResult(
            modules=[
                ModuleSummary(
                    name=name,
                    enabled=module.enabled,
                    compatible=module.compatible,
                    origin=mutils.module_origin(MODULES_DIR / name),
                )
                for name, module in sorted(self.modules.items())
            ]
        )

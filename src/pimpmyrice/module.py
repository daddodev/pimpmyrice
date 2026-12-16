from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from pimpmyrice import module_utils as mutils
from pimpmyrice.changes import ChangeSink, ModuleDeleted, ModuleSaved, no_changes
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import (
    CORE_PID_FILE,
    LAST_RUNS_FILE,
    MODULES_DIR,
    REPOS_API_ADDR,
    REPOS_BASE_ADDR,
    Os,
)
from pimpmyrice.edit_args import child_path
from pimpmyrice.files import write_atomic
from pimpmyrice.logger import current_module
from pimpmyrice.module_manifest import (
    create_module_dir,
    has_manifest,
    hash_templates,
    load_manifest,
    save_manifest,
)
from pimpmyrice.module_utils import (
    Module,
    ModuleState,
)
from pimpmyrice.progress import ModuleProgress, ProgressSink, no_progress
from pimpmyrice.python_packages import install_packages
from pimpmyrice.results import (
    ModuleFileResult,
    ModuleListResult,
    ModuleRun,
    ModulesResult,
    ModuleSummary,
    OfficialModule,
    OfficialModulesResult,
)
from pimpmyrice.utils import AttrDict, Lock, Timer, is_locked, not_found

if TYPE_CHECKING:
    from pimpmyrice.theme import ThemeManager

log = logging.getLogger(__name__)

_runs = TypeAdapter(list[ModuleRun])
# the repository topics that name an OS a module runs on
_OS_TOPICS = {o.value for o in Os}
# templates larger than this stay out of `module file`
_MAX_TEMPLATE_BYTES = 256_000


def _read_last_runs() -> dict[str, ModuleRun]:
    """The last runs a run saved, or none when the file is missing or broken."""
    try:
        runs = _runs.validate_json(LAST_RUNS_FILE.read_bytes())
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning(f'ignoring "{LAST_RUNS_FILE}": {e}')
        return {}
    return {run.name: run for run in runs}


_LOCAL_HINT = f'copy the folder into "{MODULES_DIR}" and run "pimp module init NAME"'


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
        # how each module ended its last run, for `module list`; exports
        # don't count
        self.last_runs = _read_last_runs()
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
            if not has_manifest(module_dir):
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
        self._template_hashes[module.name] = hash_templates(module_dir)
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
        if not has_manifest(module_dir):
            if self.modules.pop(name, None) is None:
                return False
            self._template_hashes.pop(name, None)
            if self.last_runs.pop(name, None):
                self._save_last_runs()
            self._report(ModuleDeleted(name=name))
            return True

        module = self._read_module(module_dir)
        hashes = hash_templates(module_dir)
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

        def record(event: ModuleProgress) -> None:
            if out_dir is None and event.status != "started":
                self.last_runs[event.module] = ModuleRun(
                    name=event.module,
                    status=event.status,
                    elapsed=event.elapsed,
                    error=event.error,
                )
            progress(event)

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
                await self._install_for_run(modules, record) if out_dir is None else {}
            )
            for name in not_installed:
                modules.pop(name)

            try:
                ran = await mutils.run_stages(modules, theme_dict, out_dir, record)
            finally:
                # the modules that finished before a cancellation count too
                if out_dir is None:
                    self._save_last_runs()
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

    def _save_last_runs(self) -> None:
        """Save the last runs. A failed write costs only the saved status."""
        try:
            write_atomic(
                LAST_RUNS_FILE, _runs.dump_json(list(self.last_runs.values())).decode()
            )
        except OSError as e:
            log.warning(f'could not save "{LAST_RUNS_FILE}": {e}')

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

        # saved first, so the new module never runs before it is disabled
        added = self.config_file.set_disabled(module_name, True)
        try:
            module_path = create_module_dir(module_name)
        except BaseException:
            if added:
                self.config_file.set_disabled(module_name, False)
            raise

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

    async def update_module(self, module_name: str) -> None:
        """
        Pull a module cloned from git and load it again.

        Args:
            module_name (str): Module to update.

        Returns:
            None

        Raises:
            Exception: If the module was not cloned from git, or the pull
                fails.
        """
        if module_name not in self.modules:
            raise not_found("module", module_name, self.modules)
        module_dir = MODULES_DIR / module_name
        if mutils.module_origin(module_dir) == "local":
            raise Exception(f'module "{module_name}" was not cloned from git')
        # Loading migrates an old module.yaml in place, which git sees as a
        # local change that blocks the pull. The committed file comes back,
        # and the reload migrates it again.
        if await self._only_migrated(module_name):
            await mutils.run_git(module_dir, "checkout", "--", "module.yaml")
        await mutils.run_git(
            module_dir, "-c", "advice.diverging=false", "pull", "--ff-only"
        )
        self.reload_module(module_name)
        # a file action the update added backs up what it would overwrite,
        # as init does
        self.modules[module_name].back_up_targets()
        log.info(f'module "{module_name}" updated')

    async def _only_migrated(self, module_name: str) -> bool:
        """
        Whether module.yaml differs from its committed version only by what
        loading it migrated.
        """
        module_dir = MODULES_DIR / module_name
        status = await mutils.run_git(
            module_dir, "status", "--porcelain", "--", "module.yaml"
        )
        if not status.startswith(" M"):
            return False
        try:
            committed = await mutils.run_git(module_dir, "show", "HEAD:module.yaml")
            with tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / module_name
                copy.mkdir()
                (copy / "module.yaml").write_text(committed, encoding="utf-8")
                migrated = load_manifest(copy, lambda _: None)
        except Exception as e:
            log.debug("exception:", exc_info=e)
            return False
        loaded = self.modules[module_name]
        return migrated.model_dump(exclude={"enabled"}) == loaded.model_dump(
            exclude={"enabled"}
        )

    async def get_module_file(self, module_name: str) -> ModuleFileResult:
        """
        Read a module's module.yaml and the text files under its templates/.

        A template that is binary, larger than 256 KB, or a link to a file
        outside the module's folder stays out.

        Args:
            module_name (str): Module to read.

        Returns:
            ModuleFileResult: Its folder, manifest and templates.
        """
        if module_name not in self.modules:
            raise not_found("module", module_name, self.modules)
        module_dir = MODULES_DIR / module_name
        root = module_dir.resolve()
        templates_dir = module_dir / "templates"
        templates: dict[str, str] = {}
        for path in sorted(templates_dir.rglob("*")):
            try:
                if (
                    not path.is_file()
                    or not path.resolve().is_relative_to(root)
                    or path.stat().st_size > _MAX_TEMPLATE_BYTES
                ):
                    continue
                name = path.relative_to(templates_dir).as_posix()
                templates[name] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
        return ModuleFileResult(
            name=module_name,
            path=str(module_dir),
            manifest=(module_dir / "module.yaml").read_text(encoding="utf-8"),
            templates=templates,
        )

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
        if self.last_runs.pop(module_name, None):
            self._save_last_runs()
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
                    scripts=list(module.scripts),
                    last_run=self.last_runs.get(name),
                )
                for name, module in sorted(self.modules.items())
            ]
        )

    async def list_official(self) -> OfficialModulesResult:
        """
        List the official modules: the repositories of the GitHub
        organization, without archived ones and its profile, `.github`.

        Returns:
            OfficialModulesResult: The modules, sorted by name.
        """
        import requests

        def fetch() -> Any:
            response = requests.get(
                REPOS_API_ADDR, params={"per_page": "100"}, timeout=10
            )
            response.raise_for_status()
            return response.json()

        try:
            repos = await asyncio.to_thread(fetch)
            modules = [
                OfficialModule(
                    name=repo["name"],
                    description=repo["description"] or "",
                    os=[t for t in repo.get("topics", []) if t in _OS_TOPICS],
                )
                for repo in repos
                if not repo["archived"] and not repo["name"].startswith(".")
            ]
        except Exception as e:
            log.debug("exception:", exc_info=e)
            raise Exception(f"could not list the official modules: {e}") from e
        return OfficialModulesResult(modules=sorted(modules, key=lambda m: m.name))

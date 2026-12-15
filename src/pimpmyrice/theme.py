import asyncio
import logging
import random
from pathlib import Path
from typing import Any, Callable, Literal

import rich.pretty
from pydantic import ValidationError

from pimpmyrice import schemas, style_files, theme_export
from pimpmyrice import theme_utils as tutils
from pimpmyrice.changes import (
    Applied,
    BaseStyleChanged,
    ChangeSink,
    PalettesChanged,
    StylesChanged,
    ThemeDeleted,
    ThemeFiltersChanged,
    ThemeSaved,
    no_changes,
)
from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import THEME_FILTERS_FILE
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.files import create_config_dirs, download_file, load_yaml, save_yaml
from pimpmyrice.module import ModuleManager
from pimpmyrice.module_utils import ModuleState
from pimpmyrice.progress import ModuleProgress, ProgressSink, no_progress
from pimpmyrice.results import (
    ApplyResult,
    ExportResult,
    ModuleRun,
    NameListResult,
    ThemeDictResult,
    ThemeFiltersResult,
    ThemeListResult,
    ThemeShowResult,
    ThemesResult,
    ThemeSummary,
)
from pimpmyrice.theme_filters import ThemeFilter, ThemeFilters, validation_message
from pimpmyrice.theme_store import ThemeStore, read_theme
from pimpmyrice.theme_utils import (
    Mode,
    PaletteGeneratorType,
    Theme,
    dump_style,
    get_palette_generators,
)
from pimpmyrice.utils import AttrDict, Timer, not_found

log = logging.getLogger(__name__)


class ThemeManager:
    """
    Manage themes, styles, palettes, and module execution.

    Orchestrates theme parsing, generation, persistence, application, and
    integrations with modules.

    The methods that change memory and disk report each change to the
    change sink. The `reload_*` methods read a file again for a daemon that
    watches them, and change memory and report only when the file differs
    from memory, so a file this process saved changes nothing.
    """

    def __init__(self, changes: ChangeSink = no_changes) -> None:
        """
        Args:
            changes (ChangeSink): Gets each change this manager, its config
                file and its module manager make.
        """
        timer = Timer()
        self._report = changes
        create_config_dirs()
        self.base_style = style_files.load_base_style()
        self.styles = style_files.read_styles()
        self.palettes = style_files.read_palettes()
        self.palette_generators = self.get_palette_generators()
        self.store = ThemeStore()
        self.store.load_all()
        self.config_file = ConfigFile(changes)
        # the copy in memory, which the daemon reads and sends to clients
        self.config = self.config_file.config
        if self.config.theme not in self.themes:
            self.config.theme = None
        self.mm = ModuleManager(self.config_file, changes)
        self.theme_filters = _read_theme_filters() or ThemeFilters()

        generators: list[tuple[str, Callable[[], None]]] = [
            ("theme schema", lambda: schemas.generate_theme_json_schema(self)),
            ("module schema", schemas.generate_module_json_schema),
        ]
        for task, generate in generators:
            try:
                generate()
            except Exception as e:
                log.debug("exception:", exc_info=e)
                log.error(f"failed to generate the {task}: {e}")

        log.debug(f"ThemeManager initialized in {timer.elapsed:.4f} sec")

    @property
    def tags(self) -> set[str]:
        """
        Tags used by the loaded themes.

        Returns:
            set[str]: Union of all themes' tags.
        """
        return {tag for theme in self.themes.values() for tag in theme.tags}

    async def save_base_style(
        self, base_style: dict[str, Any], progress: ProgressSink = no_progress
    ) -> None:
        """
        Save a new base style, and apply the current theme with it.

        Args:
            base_style (dict[str, Any]): Base style content.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            None
        """
        self.base_style = style_files.save_base_style(base_style)
        self._report(BaseStyleChanged())
        self._write_theme_schema()
        if self.config.theme:
            await self.apply_theme(progress=progress)

    def reload_base_style(self) -> bool:
        """
        Read `base_style.yaml` again.

        A missing file changes nothing: an editor may be replacing it.

        Returns:
            bool: Whether the base style changed.
        """
        base_style = style_files.read_base_style()
        if base_style is None or base_style == self.base_style:
            return False
        self.base_style = base_style
        self._report(BaseStyleChanged())
        self._write_theme_schema()
        return True

    def _write_theme_schema(self) -> None:
        """Write the theme JSON schema, which lists the base style's keys."""
        try:
            schemas.generate_theme_json_schema(self)
        except Exception as e:
            log.debug("exception:", exc_info=e)
            log.error(f"failed to generate the theme schema: {e}")

    def reload_style(self, name: str) -> bool:
        """
        Read `styles/<name>.yaml` again, or forget the style when it is gone.

        Args:
            name (str): Style name.

        Returns:
            bool: Whether the style changed.
        """
        style = style_files.read_style(name)
        if style is None:
            if self.styles.pop(name, None) is None:
                return False
        else:
            if self.styles.get(name) == style:
                return False
            self.styles[name] = style
        self._report(StylesChanged())
        return True

    def reload_palette(self, name: str) -> bool:
        """
        Read `palettes/<name>.yaml` again, or forget the palette when it is gone.

        Args:
            name (str): Palette name.

        Returns:
            bool: Whether the palette changed.
        """
        palette = style_files.read_palette(name)
        if palette is None:
            if self.palettes.pop(name, None) is None:
                return False
        else:
            if self.palettes.get(name) == palette:
                return False
            self.palettes[name] = palette
        self._report(PalettesChanged())
        return True

    def get_theme_filters(self) -> ThemeFiltersResult:
        """
        The saved theme filters.

        Returns:
            ThemeFiltersResult: The filters and the default one.
        """
        return ThemeFiltersResult(
            filters=self.theme_filters.filters, default=self.theme_filters.default
        )

    def save_theme_filters(
        self, filters: list[ThemeFilter], default: str | None
    ) -> None:
        """
        Replace every saved theme filter and write `theme_filters.yaml`.

        Args:
            filters (list[ThemeFilter]): The filters, with unique names.
            default (str | None): One of their names, or None.

        Returns:
            None
        """
        try:
            theme_filters = ThemeFilters(filters=filters, default=default)
        except ValidationError as e:
            raise Exception(validation_message(e)) from e
        save_yaml(THEME_FILTERS_FILE, theme_filters.model_dump(mode="json"))
        self.theme_filters = theme_filters
        self._report(ThemeFiltersChanged())

    def reload_theme_filters(self) -> bool:
        """
        Read `theme_filters.yaml` again. A missing file means no filters, and
        an invalid one logs an error and changes nothing.

        Returns:
            bool: Whether the filters changed.
        """
        theme_filters = _read_theme_filters()
        if theme_filters is None or theme_filters == self.theme_filters:
            return False
        self.theme_filters = theme_filters
        self._report(ThemeFiltersChanged())
        return True

    def reload_palette_generators(self) -> None:
        """
        Load the palette generators again, built-in and in `palette_generators/`.

        Returns:
            None
        """
        self.palette_generators = self.get_palette_generators()

    @staticmethod
    def get_palette_generators() -> dict[str, PaletteGeneratorType]:
        """
        Discover available palette generators.

        Returns:
            dict[str, PaletteGeneratorType]: Name to generator function.
        """
        return get_palette_generators()

    @property
    def themes(self) -> dict[str, Theme]:
        """The loaded themes by name: the store's dict, which the daemon edits."""
        return self.store.themes

    @themes.setter
    def themes(self, themes: dict[str, Theme]) -> None:
        self.store.themes = themes

    def parse_theme(self, theme_path: Path) -> Theme:
        """
        Read a theme folder.

        Args:
            theme_path (Path): Path to theme directory.

        Returns:
            Theme: Parsed theme.
        """
        return read_theme(theme_path)

    def reload_theme(self, name: str) -> bool:
        """
        Read a theme's folder again, or forget the theme when it is gone.

        Args:
            name (str): Theme name, its folder's name.

        Returns:
            bool: Whether the theme changed.
        """
        if not self.store.reload(name):
            return False
        if name in self.themes:
            self._report(ThemeSaved(name=name))
        else:
            self._report(ThemeDeleted(name=name))
        return True

    async def generate_theme(
        self,
        image: str,
        name: str | None = None,
        tags: set[str] | None = None,
        apply: bool = False,
    ) -> str:
        """
        Generate a theme from an image and optionally apply it.

        Args:
            image (str): File path or URL.
            name (str | None): Theme name override. Defaults to None.
            tags (set[str] | None): Tags to set. Defaults to None.
            apply (bool): Apply after generation. Defaults to False.

        Returns:
            str: The new theme's name.
        """
        if image.startswith(("http://", "https://")):
            file = await asyncio.to_thread(download_file, image)
            log.info(f'downloaded "{file.name}"')
        else:
            file = Path(image)

        theme = await tutils.gen_from_img(
            image=file,
            name=name,
            generators=self.palette_generators,
            themes=self.themes,
        )

        if tags:
            theme.tags = tags

        # TODO generate name here
        await self.save_theme(theme)
        log.info(f'theme "{theme.name}" generated')

        if apply:
            await self.apply_theme(theme.name)

        return theme.name

    async def rename_theme(
        self,
        theme_name: str,
        new_name: str,
    ) -> None:
        """
        Rename an existing theme.

        Args:
            theme_name (str): Current theme name.
            new_name (str): New theme name.

        Returns:
            None
        """
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)

        # a copy, so a failed save leaves the loaded theme as it was
        theme = self.themes[theme_name].model_copy(deep=True)
        old_name = theme.name
        theme.name = new_name

        saved_name = await self.save_theme(theme, old_name=old_name)

        log.info(f'renamed theme "{theme_name}" to "{saved_name}"')

    async def save_theme(
        self,
        theme: Theme,
        old_name: str | None = None,
    ) -> str:
        """
        Save a theme through the store, and follow a rename in the config.

        Args:
            theme (Theme): Theme to save.
            old_name (str | None): Previous name (for rename). Defaults to None.

        Returns:
            str: Final theme name saved on disk.
        """
        name = self.store.save(theme, old_name)
        if old_name and old_name != name:
            self._report(ThemeDeleted(name=old_name))
            if self.config.theme == old_name:
                self.config_file.save_theme_and_mode(name, self.config.mode)
        self._report(ThemeSaved(name=name))
        return name

    async def save_theme_style(
        self,
        theme_name: str,
        style: dict[str, Any],
        progress: ProgressSink = no_progress,
    ) -> None:
        """
        Replace a theme's style, and apply the theme when it is the current one.

        Args:
            theme_name (str): Theme name.
            style (dict[str, Any]): The new style.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            None
        """
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)

        # a copy, so a failed save leaves the loaded theme as it was
        theme = self.themes[theme_name].model_copy(deep=True)
        theme.style = style
        await self.save_theme(theme, old_name=theme_name)
        log.info(f'style of theme "{theme_name}" saved')

        if theme_name == self.config.theme:
            await self.apply_theme(progress=progress)

    async def rewrite_themes(
        self,
        regen_colors: bool = False,
        name_includes: str | None = None,
        include_tags: set[str] | None = None,
        exclude_tags: set[str] | None = None,
        names: list[str] | None = None,
    ) -> None:
        """
        Rewrite themes on disk, optionally regenerating palettes and filtering.

        Args:
            regen_colors (bool): Regenerate palettes. Defaults to False.
            name_includes (str | None): Name substring filter. Defaults to None.
            include_tags (set[str] | None): Only themes with any of these tags.
            exclude_tags (set[str] | None): Exclude themes with any of these tags.
            names (list[str] | None): Only themes with exactly these names.
                Defaults to None, meaning every theme.

        Returns:
            None

        Raises:
            Exception: If a name in `names` is not a theme.
        """
        if names:
            for theme_name in names:
                if theme_name not in self.themes:
                    raise not_found("theme", theme_name, self.themes)

        for theme in self.themes.values():
            if names and theme.name not in names:
                continue

            if name_includes and name_includes not in theme.name:
                continue

            if include_tags and not any(tag in include_tags for tag in theme.tags):
                continue

            if exclude_tags and any(tag in exclude_tags for tag in theme.tags):
                continue

            if regen_colors:
                for gen_name, gen_fn in self.palette_generators.items():
                    if gen_name not in theme.modes:
                        palette = await gen_fn(theme.wallpaper.path)
                        theme.modes[gen_name] = Mode(
                            name=gen_name,
                            wallpaper=theme.wallpaper,
                            palette=palette,
                        )
                    else:
                        mode = theme.modes[gen_name]
                        if not mode.wallpaper:
                            # should not happen, TODO refactor mode
                            continue
                        mode.palette = await gen_fn(mode.wallpaper.path)

            await self.save_theme(theme=theme, old_name=theme.name)
            log.info(f'theme "{theme.name}" rewritten')

    async def delete_theme(self, theme_name: str) -> None:
        """
        Delete a theme through the store, and clear it from the config.

        Args:
            theme_name (str): Theme to delete.

        Returns:
            None
        """
        self.store.delete(theme_name)
        self._report(ThemeDeleted(name=theme_name))

        if theme_name == self.config.theme:
            self.config_file.save_theme_and_mode(None, self.config.mode)

        log.info(f'theme "{theme_name}" deleted')

    async def apply_theme(
        self,
        theme_name: str | None = None,
        mode_name: str | None = None,
        palette_name: str | None = None,
        styles_names: list[str] | None = None,
        include_modules: list[str] | None = None,
        exclude_modules: list[str] | None = None,
        print_theme_dict: bool = False,
        progress: ProgressSink = no_progress,
    ) -> ApplyResult:
        """
        Generate the theme dict and run modules to apply the theme.

        Args:
            theme_name (str | None): Theme name. Defaults to current.
            mode_name (str | None): Mode name. Defaults to config.
            palette_name (str | None): Palette name. Defaults to None.
            styles_names (list[str] | None): Styles to include. Defaults to None.
            include_modules (list[str] | None): Modules allowlist. Defaults to None.
            exclude_modules (list[str] | None): Modules denylist. Defaults to None.
            print_theme_dict (bool): Log generated dict. Defaults to False.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            ApplyResult: The theme, the mode and how each module ended.
        """
        timer = Timer()
        if not theme_name:
            if not self.config.theme:
                raise Exception("No current theme")
            theme_name = self.config.theme
        # the current theme too: a reload drops a theme whose folder is gone
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)

        # config.mode keeps the requested mode when the theme lacks it
        requested_mode = mode_name or self.config.mode
        mode_name = tutils.resolve_mode_name(self.themes[theme_name], requested_mode)

        log.debug(f'applying theme "{theme_name}" {mode_name}...')

        runs: dict[str, ModuleRun] = {}

        def record(event: ModuleProgress) -> None:
            if event.status != "started":
                runs[event.module] = ModuleRun(
                    name=event.module,
                    status=event.status,
                    elapsed=event.elapsed,
                    error=event.error,
                )
            progress(event)

        states, palette = await self._run_theme(
            theme_name,
            mode_name,
            palette_name=palette_name,
            styles_names=styles_names,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            print_theme_dict=print_theme_dict,
            progress=record,
        )
        completed = sum(s == ModuleState.COMPLETED for s in states.values())
        failed = sum(s == ModuleState.FAILED for s in states.values())
        result = ApplyResult(
            theme=theme_name,
            mode=mode_name,
            elapsed=timer.elapsed,
            modules=[runs[name] for name in sorted(runs)],
        )

        if failed and not completed:
            raise CommandFailed(
                f'theme "{theme_name}" not applied: every module failed', result
            )

        self.config_file.save_theme_and_mode(theme_name, requested_mode)
        if palette is not None:
            self._report(
                Applied(
                    theme=theme_name,
                    mode=mode_name,
                    palette=palette,
                    modules=include_modules or [],
                    exclude_modules=exclude_modules or [],
                )
            )

        log.debug(f'theme "{theme_name}" {mode_name} applied, {failed} failed')
        return result

    async def _run_theme(
        self,
        theme_name: str,
        mode_name: str,
        palette_name: str | None = None,
        styles_names: list[str] | None = None,
        include_modules: list[str] | None = None,
        exclude_modules: list[str] | None = None,
        out_dir: Path | None = None,
        print_theme_dict: bool = False,
        progress: ProgressSink = no_progress,
    ) -> tuple[dict[str, ModuleState], Palette | None]:
        """
        Build the theme_dict and run the modules with it.

        Apply, export and install all go through here.

        Args:
            theme_name (str): A loaded theme.
            mode_name (str): A mode of that theme, from `resolve_mode_name`.
            palette_name (str | None): Global palette to use instead of the
                mode's. Defaults to None.
            styles_names (list[str] | None): Global styles to merge last.
            include_modules (list[str] | None): Modules allowlist.
            exclude_modules (list[str] | None): Modules denylist.
            out_dir (Path | None): Export directory. Defaults to None.
            print_theme_dict (bool): Log the theme_dict. Defaults to False.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            tuple[dict[str, ModuleState], Palette | None]: Final state of each
                module, and the palette colors in the theme_dict, which
                styles can override, or None when a style made them invalid.
        """
        theme_dict = self._gen_theme_dict(
            theme_name, mode_name, palette_name, styles_names
        )

        if print_theme_dict:
            pretty = rich.pretty.pretty_repr(theme_dict)
            log.info("generated theme_dict:\r\n" + pretty)

        # read before the modules run, since they get the theme_dict itself.
        # Only the change report uses it, so a style value the color parser
        # rejects, with any exception, must not stop the apply.
        palette: Palette | None
        try:
            palette = Palette.model_validate(theme_dict)
        except Exception:
            palette = None

        states = await self.mm.run_modules(
            theme_dict,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            out_dir=out_dir,
            progress=progress,
        )
        return states, palette

    def _gen_theme_dict(
        self,
        theme_name: str,
        mode_name: str,
        palette_name: str | None = None,
        styles_names: list[str] | None = None,
    ) -> AttrDict:
        """`gen_theme_dict` for a loaded theme, naming the theme on failure."""
        try:
            return tutils.gen_theme_dict(
                self.themes[theme_name],
                mode_name,
                self.base_style,
                self.styles,
                self.palettes,
                palette_name=palette_name,
                styles_names=styles_names,
            )
        except Exception as e:
            raise Exception(
                f'error generating the theme_dict for theme "{theme_name}": {e}'
            ) from e

    async def set_random_theme(
        self,
        mode_name: str | None = None,
        styles_names: list[str] | None = None,
        palette_name: str | None = None,
        name_includes: str | None = None,
        include_modules: list[str] | None = None,
        exclude_modules: list[str] | None = None,
        include_tags: set[str] | None = None,
        exclude_tags: set[str] | None = None,
        print_theme_dict: bool = False,
        progress: ProgressSink = no_progress,
    ) -> ApplyResult:
        """
        Apply a random theme matching optional filters.

        Args:
            mode_name (str | None): Mode name. Defaults to None.
            styles_names (list[str] | None): Styles to include. Defaults to None.
            palette_name (str | None): Palette name. Defaults to None.
            name_includes (str | None): Name substring filter. Defaults to None.
            include_modules (list[str] | None): Modules allowlist. Defaults to None.
            exclude_modules (list[str] | None): Modules denylist. Defaults to None.
            include_tags (set[str] | None): Include tags filter. Defaults to None.
            exclude_tags (set[str] | None): Exclude tags filter. Defaults to None.
            print_theme_dict (bool): Log generated dict. Defaults to False.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            ApplyResult: The applied theme.
        """
        themes_list: list[Theme] = []

        for theme in self.themes.values():
            if theme.name == self.config.theme:
                continue

            if name_includes and name_includes not in theme.name:
                continue

            if include_tags and not any(tag in include_tags for tag in theme.tags):
                continue

            if exclude_tags and any(tag in exclude_tags for tag in theme.tags):
                continue

            themes_list.append(theme)

        if len(themes_list) < 1:
            raise Exception("no theme found")

        theme_name = random.choice(themes_list).name
        return await self.apply_theme(
            theme_name,
            mode_name=mode_name,
            styles_names=styles_names,
            palette_name=palette_name,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            print_theme_dict=print_theme_dict,
            progress=progress,
        )

    async def toggle_mode(self, progress: ProgressSink = no_progress) -> ApplyResult:
        """
        Toggle between light and dark modes for the current theme.

        Args:
            progress (ProgressSink): Gets each module's progress.

        Returns:
            ApplyResult: The applied theme.
        """
        if not self.config.theme:
            raise Exception("no theme set")

        mode_name = "light" if self.config.mode == "dark" else "dark"

        return await self.apply_theme(mode_name=mode_name, progress=progress)

    async def set_mode(
        self, mode_name: str, progress: ProgressSink = no_progress
    ) -> ApplyResult:
        """
        Set the current mode and apply it.

        Args:
            mode_name (str): Mode name (e.g., "light" or "dark").
            progress (ProgressSink): Gets each module's progress.

        Returns:
            ApplyResult: The applied theme.
        """
        if not self.config.theme:
            raise Exception("no theme set")

        return await self.apply_theme(mode_name=mode_name, progress=progress)

    async def add_tags(self, themes_names: list[str], tags: set[str]) -> None:
        """
        Add tags to themes.

        Args:
            themes_names (list[str]): Theme names.
            tags (set[str]): Tags to add.

        Returns:
            None
        """
        for theme_name in themes_names:
            if theme_name not in self.themes:
                log.error(str(not_found("theme", theme_name, self.themes)))
                continue

            theme = self.themes[theme_name]
            added = tags - theme.tags
            if not added:
                continue

            # a copy, so a failed save leaves the loaded theme as it was and
            # a retry saves again
            updated = theme.model_copy(deep=True)
            updated.tags |= added
            await self.save_theme(updated, theme.name)
            for tag in sorted(added):
                log.info(f'tag "{tag}" added to theme "{theme.name}"')

    async def remove_tags(self, themes_names: list[str], tags: set[str]) -> None:
        """
        Remove tags from themes.

        Args:
            themes_names (list[str]): Theme names (empty => all).
            tags (set[str]): Tags to remove.

        Returns:
            None
        """
        if len(themes_names) == 0:
            themes_names = list(self.themes.keys())

        for theme_name in themes_names:
            if theme_name not in self.themes:
                log.error(str(not_found("theme", theme_name, self.themes)))
                continue

            theme = self.themes[theme_name]
            removed = tags & theme.tags
            if not removed:
                continue

            # a copy, so a failed save leaves the loaded theme as it was
            updated = theme.model_copy(deep=True)
            updated.tags -= removed
            await self.save_theme(updated, theme.name)
            for tag in sorted(removed):
                log.info(f'tag "{tag}" removed from theme "{theme.name}"')

    async def list_themes(self) -> ThemeListResult:
        """
        List the themes with their modes and tags.

        Returns:
            ThemeListResult: The themes, sorted by name, and the current one.
        """
        return ThemeListResult(
            current=self.config.theme,
            themes=[
                ThemeSummary(
                    name=theme.name, modes=list(theme.modes), tags=sorted(theme.tags)
                )
                for _, theme in sorted(self.themes.items())
            ],
        )

    async def get_themes(self, names: list[str]) -> ThemesResult:
        """
        Return themes in their JSON form.

        Args:
            names (list[str]): Theme names, or empty for every theme.

        Returns:
            ThemesResult: The themes, sorted by name.
        """
        for name in names:
            if name not in self.themes:
                raise not_found("theme", name, self.themes)
        return ThemesResult(
            themes={
                name: theme.model_dump(mode="json")
                for name, theme in sorted(self.themes.items())
                if not names or name in names
            }
        )

    async def list_tags(self) -> NameListResult:
        """
        List the tags the themes use.

        Returns:
            NameListResult: The tags, sorted.
        """
        return NameListResult(of="tag", names=sorted(self.tags))

    async def list_modes(self) -> NameListResult:
        """
        List the modes of the current theme.

        Returns:
            NameListResult: The modes, in theme order, and the current one.
        """
        if not self.config.theme:
            raise Exception("no theme set")

        if self.config.theme not in self.themes:
            raise not_found("theme", self.config.theme, self.themes)

        modes = list(self.themes[self.config.theme].modes)
        current = self.config.mode if self.config.mode in modes else None
        return NameListResult(of="mode", names=modes, current=current)

    async def list_palettes(self) -> NameListResult:
        """
        List the global palettes.

        Returns:
            NameListResult: The palettes, sorted.
        """
        return NameListResult(of="palette", names=sorted(self.palettes))

    async def list_styles(self) -> NameListResult:
        """
        List the global styles.

        Returns:
            NameListResult: The styles, sorted.
        """
        return NameListResult(of="style", names=sorted(self.styles))

    def palette_for(
        self,
        theme_name: str | None = None,
        mode_name: str | None = None,
        palette_name: str | None = None,
    ) -> Palette | None:
        """
        The palette an apply with these arguments uses. Like `apply_theme`,
        it defaults to the current theme and mode, and falls back to the
        theme's first mode, but without a warning.

        Args:
            theme_name (str | None): Theme name. Defaults to the current one.
            mode_name (str | None): Mode name. Defaults to the config's mode.
            palette_name (str | None): Global palette to use instead of the
                mode's. Defaults to None.

        Returns:
            Palette | None: The palette, or None where the apply would fail.
        """
        theme = self.themes.get(theme_name or self.config.theme or "")
        if theme is None or not theme.modes:
            return None
        mode_name = tutils.resolve_mode_name(
            theme, mode_name or self.config.mode, warn=False
        )
        try:
            return tutils.resolve_palette(theme, mode_name, self.palettes, palette_name)
        except Exception:
            return None

    def uses_global(
        self,
        kind: Literal["style", "palette"],
        name: str,
        theme_name: str | None = None,
        mode_name: str | None = None,
    ) -> bool:
        """
        Whether a theme or its mode names a global style or palette with
        `from_global`, so that an apply reads it.

        Args:
            kind (Literal["style", "palette"]): Which kind of global.
            name (str): Its name.
            theme_name (str | None): Theme name. Defaults to the current one.
            mode_name (str | None): Mode name. Defaults to the config's mode.

        Returns:
            bool: Whether an apply of the theme reads it, False with no theme.
        """
        theme = self.themes.get(theme_name or self.config.theme or "")
        if theme is None or not theme.modes:
            return False
        mode = theme.modes[
            tutils.resolve_mode_name(theme, mode_name or self.config.mode, warn=False)
        ]
        if kind == "palette":
            return isinstance(mode.palette, LinkPalette) and (
                mode.palette.from_global == name
            )
        return name in (theme.style.get("from_global"), mode.style.get("from_global"))

    async def show_theme(
        self, theme_name: str | None = None, mode_name: str | None = None
    ) -> ThemeShowResult:
        """
        Describe a theme in one mode: wallpaper, palette, tags, modes, styles.

        Args:
            theme_name (str | None): Theme name. Defaults to the current one.
            mode_name (str | None): Mode name. Defaults to the config's mode.

        Returns:
            ThemeShowResult: The theme as it looks in that mode.
        """
        theme_name, mode_name = self._theme_and_mode(theme_name, mode_name)
        theme = self.themes[theme_name]
        mode = theme.modes[mode_name]

        styles = [
            name
            for style in (theme.style, mode.style)
            if isinstance(name := style.get("from_global"), str)
        ]
        wallpaper = mode.wallpaper or theme.wallpaper
        palette = self.palette_for(theme_name, mode_name)
        return ThemeShowResult(
            name=theme_name,
            mode=mode_name,
            modes=list(theme.modes),
            tags=sorted(theme.tags),
            wallpaper=str(wallpaper.path),
            palette=palette.named_colors() if palette else [],
            styles=styles,
            current=theme_name == self.config.theme,
        )

    async def get_theme_dict(
        self, theme_name: str | None = None, mode_name: str | None = None
    ) -> ThemeDictResult:
        """
        The theme_dict an apply of a theme in a mode hands to the modules,
        in JSON form.

        Args:
            theme_name (str | None): Theme name. Defaults to the current one.
            mode_name (str | None): Mode name. Defaults to the config's mode.

        Returns:
            ThemeDictResult: The theme_dict, with the theme and mode it is for.
        """
        theme_name, mode_name = self._theme_and_mode(theme_name, mode_name)
        theme_dict = self._gen_theme_dict(theme_name, mode_name)
        return ThemeDictResult(
            theme=theme_name, mode=mode_name, theme_dict=dump_style(theme_dict)
        )

    def _theme_and_mode(
        self, theme_name: str | None, mode_name: str | None
    ) -> tuple[str, str]:
        """
        The theme and mode names a read means: the current theme when none
        is given, and the config's mode, or the theme's first, when no mode
        is. A mode given by name must exist.
        """
        if not theme_name:
            if not self.config.theme:
                raise Exception("no theme set")
            theme_name = self.config.theme
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)

        theme = self.themes[theme_name]
        if mode_name and mode_name not in theme.modes:
            raise not_found("mode", mode_name, theme.modes, f'theme "{theme_name}"')
        mode_name = tutils.resolve_mode_name(theme, mode_name or self.config.mode)
        return theme_name, mode_name

    async def export_theme(
        self,
        theme_name: str,
        out_dir: Path,
        mode_name: str | None = None,
        palette_name: str | None = None,
        styles_names: list[str] | None = None,
        include_modules: list[str] | None = None,
        exclude_modules: list[str] | None = None,
        print_theme_dict: bool = False,
    ) -> ExportResult:
        """
        Export a theme by running modules and copying assets to a directory.

        Args:
            theme_name (str): Theme name.
            out_dir (Path): Output directory.
            mode_name (str | None): Mode name. Defaults to config.
            palette_name (str | None): Palette name. Defaults to None.
            styles_names (list[str] | None): Styles to include. Defaults to None.
            include_modules (list[str] | None): Modules allowlist. Defaults to None.
            exclude_modules (list[str] | None): Modules denylist. Defaults to None.
            print_theme_dict (bool): Log generated dict. Defaults to False.

        Returns:
            ExportResult: The directory the export wrote.
        """
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)

        mode_name = tutils.resolve_mode_name(
            self.themes[theme_name], mode_name or self.config.mode
        )

        dump_dir = theme_export.new_export_dir(out_dir, theme_name, mode_name)

        # TODO check success
        await self._run_theme(
            theme_name,
            mode_name,
            palette_name=palette_name,
            styles_names=styles_names,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            out_dir=dump_dir,
            print_theme_dict=print_theme_dict,
        )

        theme = self.themes[theme_name]

        wp = theme.modes[mode_name].wallpaper
        if not wp:
            # should not happen
            raise Exception("wallpaper not found")

        theme_export.finish_export(dump_dir, theme_name, mode_name, wp.path)

        log.info(f'theme "{theme_name}" exported to {dump_dir}')
        return ExportResult(path=str(dump_dir))

    async def install_module(self, source: str) -> None:
        """
        Install a module and apply the current theme to it.

        Args:
            source (str): Module source (git URL or repo short name).

        Returns:
            None
        """
        module_name = await self.mm.install_module(source)
        module = self.mm.modules[module_name]

        if not module.has_theme_actions:
            log.info(f'module "{module_name}" has no theme actions, skipping apply')
        elif not module.enabled or not module.compatible:
            log.info(f'module "{module_name}" is disabled, skipping apply')
        elif theme_name := self.config.theme:
            log.info(f'applying theme "{theme_name}" to "{module_name}"...')
            mode_name = tutils.resolve_mode_name(
                self.themes[theme_name], self.config.mode
            )
            await self._run_theme(theme_name, mode_name, include_modules=[module_name])

            log.info(f'theme "{theme_name}" applied to "{module_name}"')


def _read_theme_filters() -> ThemeFilters | None:
    """
    Read `theme_filters.yaml`.

    Returns:
        ThemeFilters | None: The filters, none when the file is missing, or
            None when it is invalid, which logs an error.
    """
    if not THEME_FILTERS_FILE.is_file():
        return ThemeFilters()
    try:
        return ThemeFilters.model_validate(load_yaml(THEME_FILTERS_FILE))
    except ValidationError as e:
        log.error(f'invalid "{THEME_FILTERS_FILE}": {validation_message(e)}')
    except Exception as e:
        log.debug("exception:", exc_info=e)
        log.error(f'error reading "{THEME_FILTERS_FILE}": {e}')
    return None

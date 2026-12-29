import asyncio
import logging
import os
import random
import shutil
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Literal

import rich.pretty
from pydantic import ValidationError

from pimpmyrice import schemas, style_files, theme_export
from pimpmyrice import theme_utils as tutils
from pimpmyrice.archives import new_folder
from pimpmyrice.changes import (
    Applied,
    BaseStyleChanged,
    ChangeSink,
    PalettesChanged,
    Previewed,
    StylesChanged,
    ThemeDeleted,
    ThemeFiltersChanged,
    ThemeSaved,
    no_changes,
)
from pimpmyrice.color_extract import extract_colors
from pimpmyrice.colors import GlobalPalette, LinkPalette, Palette
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import PALETTES_DIR, STYLES_DIR, THEME_FILTERS_FILE
from pimpmyrice.edit_args import child_path
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.files import (
    create_config_dirs,
    download_file,
    load_yaml,
    reads_back,
    same_data,
    save_yaml,
    write_atomic,
)
from pimpmyrice.module import ModuleManager
from pimpmyrice.module_utils import ModuleState
from pimpmyrice.progress import ModuleProgress, ProgressSink, no_progress
from pimpmyrice.results import (
    ApplyResult,
    ArchiveResult,
    ExportResult,
    ModuleRun,
    NameListResult,
    PalettesResult,
    SchemaResult,
    StylesResult,
    ThemeDictResult,
    ThemeFileResult,
    ThemeFiltersResult,
    ThemeImportResult,
    ThemeListResult,
    ThemeShowResult,
    ThemesResult,
    ThemeSummary,
    ThemeUpdateResult,
)
from pimpmyrice.theme_filters import ThemeFilter, ThemeFilters
from pimpmyrice.theme_store import (
    ThemeStore,
    dump_theme,
    path_in_dir,
    read_theme,
    theme_from_file,
)
from pimpmyrice.theme_utils import (
    Mode,
    PaletteGeneratorType,
    Style,
    Theme,
    dump_style,
    get_palette_generators,
    parse_colors_in_style,
)
from pimpmyrice.utils import (
    AttrDict,
    Timer,
    not_found,
    run_in_thread,
    validation_message,
)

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
                self.config_file.save_theme_and_mode(
                    name, self.config.mode, self.config.palette, self.config.styles
                )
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
            palette_name (str | None): Global palette to use instead of the
                mode's. Defaults to the remembered one for the current theme,
                and to None for a named theme. The apply remembers it.
            styles_names (list[str] | None): Global styles to merge last,
                defaulted and remembered the same way.
            include_modules (list[str] | None): Modules allowlist. Defaults to None.
            exclude_modules (list[str] | None): Modules denylist. Defaults to None.
            print_theme_dict (bool): Log generated dict. Defaults to False.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            ApplyResult: The theme, the mode and how each module ended.
        """
        if not theme_name:
            if not self.config.theme:
                raise Exception("No current theme")
            theme_name = self.config.theme
            # an apply of the current theme keeps the last overrides
            remembered_palette, remembered_styles = self._remembered()
            if palette_name is None:
                palette_name = remembered_palette
            if styles_names is None:
                styles_names = remembered_styles or None
        # the current theme too: a reload drops a theme whose folder is gone
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)

        # config.mode keeps the requested mode when the theme lacks it
        requested_mode = mode_name or self.config.mode
        mode_name = tutils.resolve_mode_name(self.themes[theme_name], requested_mode)

        log.debug(f'applying theme "{theme_name}" {mode_name}...')

        result, palette = await self._apply(
            self.themes[theme_name],
            mode_name,
            "applied",
            palette_name=palette_name,
            styles_names=styles_names,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            print_theme_dict=print_theme_dict,
            progress=progress,
        )

        self.config_file.save_theme_and_mode(
            theme_name, requested_mode, palette_name, styles_names
        )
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

        failed = len(result.failed)
        log.debug(f'theme "{theme_name}" {mode_name} applied, {failed} failed')
        return result

    async def _apply(
        self,
        theme: Theme,
        mode_name: str,
        done: str,
        palette_name: str | None = None,
        styles_names: list[str] | None = None,
        include_modules: list[str] | None = None,
        exclude_modules: list[str] | None = None,
        print_theme_dict: bool = False,
        progress: ProgressSink = no_progress,
    ) -> tuple[ApplyResult, Palette | None]:
        """
        Run the modules with a theme, as an apply or a preview does, and
        report how each module ended.

        Args:
            theme (Theme): The theme, loaded or not.
            mode_name (str): A mode of that theme, from `resolve_mode_name`.
            done (str): What the error says did not happen, such as "applied".
            palette_name (str | None): Global palette to use instead of the
                mode's. Defaults to None.
            styles_names (list[str] | None): Global styles to merge last.
            include_modules (list[str] | None): Modules allowlist.
            exclude_modules (list[str] | None): Modules denylist.
            print_theme_dict (bool): Log the theme_dict. Defaults to False.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            tuple[ApplyResult, Palette | None]: The report, and the palette
                `_run_theme` returns.

        Raises:
            CommandFailed: If a module failed and none completed.
        """
        timer = Timer()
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
            theme,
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
            theme=theme.name,
            mode=mode_name,
            elapsed=timer.elapsed,
            modules=[runs[name] for name in sorted(runs)],
        )
        if failed and not completed:
            raise CommandFailed(
                f'theme "{theme.name}" not {done}: every module failed', result
            )
        return result, palette

    async def _run_theme(
        self,
        theme: Theme,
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

        Apply, preview, export and install all go through here.

        Args:
            theme (Theme): The theme, loaded or not.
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
        theme_dict = self._gen_theme_dict(theme, mode_name, palette_name, styles_names)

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
        theme: Theme,
        mode_name: str,
        palette_name: str | None = None,
        styles_names: list[str] | None = None,
        base_style: Style | None = None,
        styles: dict[str, Style] | None = None,
    ) -> AttrDict:
        """
        `gen_theme_dict` with this manager's styles, or the given ones,
        naming the theme on failure.
        """
        try:
            return tutils.gen_theme_dict(
                theme,
                mode_name,
                self.base_style if base_style is None else base_style,
                self.styles if styles is None else styles,
                self.palettes,
                palette_name=palette_name,
                styles_names=styles_names,
            )
        except Exception as e:
            raise Exception(
                f'error generating the theme_dict for theme "{theme.name}": {e}'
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

    async def get_styles(self, names: list[str]) -> StylesResult:
        """
        Return global styles, colors as hex.

        Args:
            names (list[str]): Style names, or empty for every style.

        Returns:
            StylesResult: The styles, sorted by name.
        """
        for name in names:
            if name not in self.styles:
                raise not_found("style", name, self.styles)
        return StylesResult(
            styles={
                name: dump_style(style)
                for name, style in sorted(self.styles.items())
                if not names or name in names
            }
        )

    async def get_palettes(self, names: list[str]) -> PalettesResult:
        """
        Return global palettes in their JSON form.

        Args:
            names (list[str]): Palette names, or empty for every palette.

        Returns:
            PalettesResult: The palettes, sorted by name.
        """
        for name in names:
            if name not in self.palettes:
                raise not_found("palette", name, self.palettes)
        return PalettesResult(
            palettes={
                name: palette.model_dump(mode="json", exclude={"name"})
                for name, palette in sorted(self.palettes.items())
                if not names or name in names
            }
        )

    async def save_global(
        self,
        kind: Literal["style", "palette"],
        name: str,
        content: dict[str, Any],
        progress: ProgressSink = no_progress,
        replace: bool = True,
    ) -> None:
        """
        Write `styles/<name>.yaml` or `palettes/<name>.yaml`, new or over the
        old one, and apply the current theme when it links the global.

        Args:
            kind (Literal["style", "palette"]): Which kind of global.
            name (str): Its name, the file's stem.
            content (dict[str, Any]): The style, or a full palette.
            progress (ProgressSink): Gets each module's progress.
            replace (bool): Write over a global that exists, or refuse.

        Returns:
            None
        """
        if kind == "palette":
            try:
                content = Palette.model_validate(content).model_dump(mode="json")
            except ValidationError as e:
                raise Exception(f"invalid palette: {validation_message(e)}") from e
        directory = STYLES_DIR if kind == "style" else PALETTES_DIR
        file = child_path(directory, name, ".yaml")
        # a .json that was not migrated yet is the same global
        if not replace and (file.exists() or file.with_suffix(".json").exists()):
            raise Exception(f'{kind} "{name}" exists: pass --yes to replace it')
        save_yaml(file, content)
        # reading the file back makes memory match the disk, so the
        # watcher finds nothing to reload
        reload = self.reload_style if kind == "style" else self.reload_palette
        reload(name)
        log.info(f'{kind} "{name}" saved')
        # also when the content is the same, so a save retries an apply
        # that failed
        if self.uses_global(kind, name):
            await self.apply_theme(progress=progress)

    async def delete_global(
        self, kind: Literal["style", "palette"], name: str, unlink: bool = False
    ) -> None:
        """
        Delete a global style or palette that no theme links, or with
        `unlink`, give the themes that link it a copy of it first. A theme
        whose look the copy would change refuses the unlink.

        Args:
            kind (Literal["style", "palette"]): Which kind of global.
            name (str): Its name.
            unlink (bool): Copy the global into the themes that link it.

        Returns:
            None
        """
        loaded = self.styles if kind == "style" else self.palettes
        if name not in loaded:
            raise not_found(kind, name, loaded)
        users = sorted(
            theme.name
            for theme in self.themes.values()
            # a theme without modes still links its style
            if (kind == "style" and theme.style.get("from_global") == name)
            or any(self.uses_global(kind, name, theme.name, m) for m in theme.modes)
        )
        if users and not unlink:
            raise Exception(f'{kind} "{name}" is used by {", ".join(users)}')
        copies: list[Theme] = []
        for theme_name in users:
            theme = self.themes[theme_name]
            copy = theme.model_copy(deep=True)
            _copy_global_in(copy, name, loaded[name])
            # a style that resets a key to null cannot fold into the theme's
            # own style, which sets that key again; a palette copies exactly
            if kind == "style" and any(
                self._merged_style(theme, mode) != self._merged_style(copy, mode)
                for mode in theme.modes
            ):
                raise Exception(
                    f'theme "{theme_name}" would look different with a copy of '
                    f'{kind} "{name}": edit it to stop linking the {kind} first'
                )
            copies.append(copy)
        # each save stands alone: a failure leaves the global and the themes
        # not copied yet linking it
        for copy in copies:
            await self.save_theme(copy, old_name=copy.name)
            log.info(f'theme "{copy.name}" got a copy of {kind} "{name}"')
        directory = STYLES_DIR if kind == "style" else PALETTES_DIR
        child_path(directory, name, ".yaml").unlink(missing_ok=True)
        reload = self.reload_style if kind == "style" else self.reload_palette
        reload(name)
        log.info(f'{kind} "{name}" deleted')

    def _merged_style(self, theme: Theme, mode_name: str) -> dict[str, Any] | str:
        """
        The base style and a theme's style layers in a mode, merged as the
        theme_dict merges them but before any expression runs, in JSON form,
        or the error.
        """
        try:
            merged = AttrDict(deepcopy(self.base_style))
            for layer in tutils.style_layers(theme, mode_name, self.styles):
                merged += deepcopy(layer)
            return dump_style(merged)
        except Exception as e:
            return str(e)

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
                mode's. Defaults to the remembered one for the current
                theme, else None.

        Returns:
            Palette | None: The palette, or None where the apply would fail.
        """
        theme = self.themes.get(theme_name or self.config.theme or "")
        if theme is None or not theme.modes:
            return None
        mode_name = tutils.resolve_mode_name(
            theme, mode_name or self.config.mode, warn=False
        )
        if palette_name is None and not theme_name:
            palette_name = self.config.palette
            if palette_name not in self.palettes:
                palette_name = None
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
        `from_global`, or the current theme's remembered overrides name it,
        so that an apply reads it.

        Args:
            kind (Literal["style", "palette"]): Which kind of global.
            name (str): Its name.
            theme_name (str | None): Theme name. Defaults to the current one.
            mode_name (str | None): Mode name. Defaults to the config's mode.

        Returns:
            bool: Whether an apply of the theme reads it, False with no theme.
        """
        if not theme_name and name in (
            [self.config.palette] if kind == "palette" else self.config.styles
        ):
            return True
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

    def _remembered(self) -> tuple[str | None, list[str]]:
        """
        The overrides the current theme's last apply used, without the
        globals that are gone since.
        """
        palette = self.config.palette
        if palette is not None and palette not in self.palettes:
            log.warning(f'palette "{palette}" is gone, the mode\'s own applies')
            palette = None
        styles = []
        for name in self.config.styles:
            if name in self.styles:
                styles.append(name)
            else:
                log.warning(f'style "{name}" is gone, it no longer applies')
        return palette, styles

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
        self,
        theme_name: str | None = None,
        mode_name: str | None = None,
        file: dict[str, Any] | None = None,
        base_style: dict[str, Any] | None = None,
        styles: dict[str, dict[str, Any]] | None = None,
    ) -> ThemeDictResult:
        """
        The theme_dict an apply of a theme in a mode hands to the modules,
        in JSON form. The current theme's has its remembered overrides, and
        an editor's unsaved content takes the place of the saved one.

        Args:
            theme_name (str | None): Theme name. Defaults to the current one.
            mode_name (str | None): Mode name. Defaults to the config's mode.
            file (dict[str, Any] | None): theme.yaml content to read instead
                of the theme's.
            base_style (dict[str, Any] | None): A base style to read instead.
            styles (dict[str, dict[str, Any]] | None): Global styles by name,
                which replace the saved ones and merge last.

        Returns:
            ThemeDictResult: The theme_dict, with the theme and mode it is for.
        """
        # the same rule as a preview and a save and apply
        current = not theme_name or theme_name == self.config.theme
        if file is None:
            theme_name, mode_name = self._theme_and_mode(theme_name, mode_name)
            theme = self.themes[theme_name]
        else:
            theme_name = theme_name or self.config.theme
            if not theme_name:
                raise Exception("no theme set")
            theme = theme_from_file(file, self._loaded(theme_name).path, theme_name)
            if mode_name and mode_name not in theme.modes:
                raise not_found("mode", mode_name, theme.modes, f'theme "{theme_name}"')
            mode_name = tutils.resolve_mode_name(
                theme, mode_name or self.config.mode, warn=False
            )
        palette_name, styles_names = self._remembered() if current else (None, [])
        drafts = {
            name: parse_colors_in_style(style) for name, style in (styles or {}).items()
        }
        theme_dict = self._gen_theme_dict(
            theme,
            mode_name,
            palette_name=palette_name,
            styles_names=[*styles_names, *drafts] or None,
            base_style=(
                None if base_style is None else parse_colors_in_style(base_style)
            ),
            styles={**self.styles, **drafts},
        )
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

    def _loaded(self, theme_name: str) -> Theme:
        """A loaded theme, or the "not found" error."""
        if theme_name not in self.themes:
            raise not_found("theme", theme_name, self.themes)
        return self.themes[theme_name]

    async def get_theme_file(self, theme_name: str) -> ThemeFileResult:
        """
        A theme's theme.yaml content, which the app's editor starts from.

        Args:
            theme_name (str): Theme name.

        Returns:
            ThemeFileResult: The content and the file's mtime.
        """
        loaded = self._loaded(theme_name)
        # The mtime goes first: a save after it makes the token stale and
        # the update fail, never the other way round. Memory keeps an old
        # mtime when only the mtime changed, as after a touch.
        mtime = _mtime(loaded.path)
        if mtime is None:
            # the folder went; the watcher drops the theme
            return ThemeFileResult(
                name=theme_name,
                file=dump_theme(loaded),
                last_modified=loaded.last_modified,
            )
        # The file as it is now, which may hold a save from another program
        # that the watcher has not seen yet. Memory stays as it was, so the
        # watcher still applies that save when the theme is the current one.
        theme = read_theme(loaded.path)
        if theme.last_modified != mtime:
            # Reading rewrote old syntax, or another program saved it: read
            # once more for a token that matches. A save between these two
            # leaves the older token, and the update fails as it should.
            again = _mtime(loaded.path)
            if again is not None:
                mtime, theme = again, read_theme(loaded.path)
        file = dump_theme(theme)
        # the text as it is, comments included, unless it reads otherwise,
        # as old syntax does
        text = (loaded.path / "theme.yaml").read_text(encoding="utf-8")
        return ThemeFileResult(
            name=theme_name,
            file=file,
            last_modified=mtime,
            text=text if reads_back(text, file) else None,
        )

    async def update_theme(
        self,
        theme_name: str,
        file: dict[str, Any],
        new_name: str | None = None,
        last_modified: float | None = None,
        text: str | None = None,
        apply: bool = False,
        mode_name: str | None = None,
        progress: ProgressSink = no_progress,
    ) -> ThemeUpdateResult:
        """
        Replace a theme with theme.yaml content, and rename and apply it
        when asked.

        Args:
            theme_name (str): Theme name.
            file (dict[str, Any]): The new content, as `theme file` returns
                it. Relative wallpaper paths name files in the theme's folder.
            new_name (str | None): A new name, made directory-safe.
            last_modified (float | None): The `last_modified` the edit
                started from. The update fails when the theme changed since.
            text (str | None): theme.yaml as typed, written instead of the
                dump when it reads as the saved content.
            apply (bool): Apply the theme once saved.
            mode_name (str | None): The mode to apply. Defaults to the
                config's.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            ThemeUpdateResult: The name it was saved under, and the apply.

        Raises:
            CommandFailed: If the apply failed after the save, with the
                result.
        """
        current = self._loaded(theme_name)
        # the file's own mtime, as `read_theme` takes it: the watcher may
        # not have reloaded a save from another program yet
        if last_modified is not None and last_modified != _mtime(current.path):
            raise Exception(f'theme "{theme_name}" changed since it was read')

        name = theme_name
        if new_name:
            name = tutils.valid_theme_name(new_name, {})
            # saving under a taken name would add a suffix instead
            if name != theme_name and name in self.themes:
                raise Exception(f'a theme named "{name}" already exists')

        theme = theme_from_file(file, current.path, name)
        if not theme.modes:
            raise Exception("a theme needs at least one mode")
        saved = await self.save_theme(theme, old_name=theme_name)
        theme_yaml = self.themes[saved].path / "theme.yaml"
        # typed text that reads as what the save wrote keeps its comments;
        # memory already holds that content, so the watcher reloads nothing
        if text is not None and reads_back(text, load_yaml(theme_yaml)):
            write_atomic(theme_yaml, text)
        log.info(f'theme "{saved}" saved')

        result = ThemeUpdateResult(name=saved)
        if not apply:
            return result
        try:
            # the current theme applies as the current one, with its overrides
            result.applied = await self.apply_theme(
                None if saved == self.config.theme else saved,
                mode_name=mode_name,
                progress=progress,
            )
        except Exception as e:
            # the save happened, and the app has to know
            if isinstance(e, CommandFailed) and isinstance(e.result, ApplyResult):
                result.applied = e.result
            raise CommandFailed(str(e), result) from e
        return result

    async def preview_theme(
        self,
        theme_name: str,
        file: dict[str, Any],
        mode_name: str | None = None,
        progress: ProgressSink = no_progress,
    ) -> ApplyResult:
        """
        Apply unsaved theme.yaml content of a theme to the modules, without
        saving it or changing the config. It reports `previewed`, not
        `applied`.

        Args:
            theme_name (str): The theme the content edits, whose folder
                relative wallpaper paths name files in.
            file (dict[str, Any]): The content, as `theme file` returns it.
            mode_name (str | None): The mode. Defaults to the config's, or
                the theme's first.
            progress (ProgressSink): Gets each module's progress.

        Returns:
            ApplyResult: The theme, the mode and how each module ended.
        """
        theme = theme_from_file(file, self._loaded(theme_name).path, theme_name)
        for wp in (theme.wallpaper, *(m.wallpaper for m in theme.modes.values())):
            if wp is not None and not wp.path.is_file():
                raise FileNotFoundError(f'wallpaper not found at "{wp.path}"')
        if mode_name and mode_name not in theme.modes:
            raise not_found("mode", mode_name, theme.modes, f'theme "{theme_name}"')
        mode_name = tutils.resolve_mode_name(
            theme, mode_name or self.config.mode, warn=False
        )

        # what an apply of it would use: the overrides of the current theme
        palette_name, styles_names = (
            self._remembered() if theme_name == self.config.theme else (None, [])
        )
        result, palette = await self._apply(
            theme,
            mode_name,
            "previewed",
            palette_name=palette_name,
            styles_names=styles_names or None,
            progress=progress,
        )
        if palette is not None:
            self._report(Previewed(theme=theme_name, mode=mode_name, palette=palette))
        return result

    async def generate_palettes(
        self,
        theme_name: str,
        mode_name: str | None = None,
        image: str | None = None,
    ) -> PalettesResult:
        """
        Run every palette generator on a theme's wallpaper, without saving.

        Args:
            theme_name (str): Theme name.
            mode_name (str | None): The mode whose wallpaper to read. The
                theme's own when the mode has none, or for None.
            image (str | None): An image to read instead, relative to the
                theme's folder or absolute.

        Returns:
            PalettesResult: A palette from each generator that succeeded.
        """
        theme = self._loaded(theme_name)
        if mode_name and mode_name not in theme.modes:
            raise not_found("mode", mode_name, theme.modes, f'theme "{theme_name}"')
        mode = theme.modes.get(mode_name or "")
        wallpaper = (
            theme.path / image
            if image
            else (mode.wallpaper if mode and mode.wallpaper else theme.wallpaper).path
        )
        if not wallpaper.is_file():
            raise FileNotFoundError(f'wallpaper not found at "{wallpaper}"')

        # k-means is the slow part, and runs off the event loop. It caches
        # the colors by path, so the built-in generators reuse them. When it
        # fails, they fail below, and the other generators still run.
        try:
            await asyncio.to_thread(extract_colors, wallpaper)
        except Exception as e:
            log.debug("exception:", exc_info=e)
        palettes: dict[str, dict[str, Any]] = {}
        for name, generate in self.palette_generators.items():
            try:
                palettes[name] = (await generate(wallpaper)).model_dump(mode="json")
            except Exception as e:
                log.debug("exception:", exc_info=e)
                log.warning(f'palette generator "{name}" failed: {e}')
        if not palettes:
            raise Exception(f'no palette generator succeeded for "{wallpaper}"')
        return PalettesResult(palettes=palettes)

    async def get_schema(self, name: Literal["theme", "style"]) -> SchemaResult:
        """
        The JSON Schema of theme.yaml or of a style, as editors get it.

        Args:
            name (Literal["theme", "style"]): Which one.

        Returns:
            SchemaResult: The schema.
        """
        if name == "style":
            return SchemaResult(name=name, json_schema=schemas.style_json_schema(self))
        # lists the fonts off the event loop when the cache is old
        await asyncio.to_thread(schemas.get_fonts)
        return SchemaResult(name=name, json_schema=schemas.theme_json_schema(self))

    async def share_theme(self, theme_name: str) -> ArchiveResult:
        """
        Pack a theme's theme.yaml and wallpapers into a .zip to download.

        Args:
            theme_name (str): Theme name.

        Returns:
            ArchiveResult: The archive, `<theme>.zip`.
        """
        theme = self._loaded(theme_name)
        filename = f"{theme_name}.zip"
        with new_folder() as (archive_id, folder):
            await asyncio.to_thread(
                theme_export.share_zip,
                theme,
                folder / filename,
                self.styles,
                self.palettes,
            )
        return ArchiveResult(id=archive_id, filename=filename)

    async def import_theme(self, archive: Path) -> ThemeImportResult:
        """
        Add the theme of a share file (`share_theme`), under a free name,
        with the global styles and palettes it links. A global whose name
        is taken by another file here comes in under a free name, which the
        theme then links. One with the same content is reused.

        Args:
            archive (Path): The .zip.

        Returns:
            ThemeImportResult: The name the theme was saved under.
        """
        with tempfile.TemporaryDirectory() as tmp:
            unpacked = Path(tmp)
            # waits for the thread when cancelled, before the folder goes
            folder = await run_in_thread(
                theme_export.unpack_share_zip, archive, unpacked
            )
            theme = read_theme(folder)
            for wallpaper in (
                theme.wallpaper,
                *(m.wallpaper for m in theme.modes.values()),
            ):
                if wallpaper and path_in_dir(wallpaper.path, folder) is None:
                    raise Exception(
                        f'wallpaper "{wallpaper.path}" is not in the share file'
                    )

            # check every global file before the theme saves
            styles, palettes = theme_export.linked_globals(theme)
            imports: list[tuple[Path, Path]] = []
            renamed: dict[str, dict[str, str]] = {"style": {}, "palette": {}}
            for kind, names, directory, read in (
                ("style", styles, STYLES_DIR, style_files.read_style_file),
                ("palette", palettes, PALETTES_DIR, style_files.read_palette_file),
            ):
                # a link the share file has no file for keeps its name, so no
                # renamed global may take it
                sources = {
                    # a name from theme.yaml, which must not leave the folder
                    name: child_path(unpacked / directory.name, name, ".yaml")
                    for name in names
                }
                reserved = {
                    child_path(directory, name, ".yaml")
                    for name, source in sources.items()
                    if not source.is_file()
                }
                for name, source in sorted(sources.items()):
                    if not source.is_file():
                        continue
                    try:
                        read(source)
                    except Exception as e:
                        raise Exception(
                            f'{kind} "{name}" in the share file: {e}'
                        ) from e
                    taken = {dest for _, dest in imports} | reserved
                    dest = _free_global(directory, name, load_yaml(source), taken)
                    if dest.stem != name:
                        renamed[kind][name] = dest.stem
                    if not dest.exists():
                        imports.append((source, dest))

            for style in (theme.style, *(m.style for m in theme.modes.values())):
                linked = style.get("from_global")
                if isinstance(linked, str) and linked in renamed["style"]:
                    style["from_global"] = renamed["style"][linked]
            for mode in theme.modes.values():
                if isinstance(mode.palette, LinkPalette):
                    new = renamed["palette"].get(mode.palette.from_global)
                    if new:
                        mode.palette = LinkPalette(from_global=new)

            # the globals go in once the theme saved, which can still fail
            saved = await self.save_theme(theme)
            for source, dest in imports:
                write_atomic(dest, source.read_text(encoding="utf-8"))
                if dest.parent == STYLES_DIR:
                    self.reload_style(dest.stem)
                else:
                    self.reload_palette(dest.stem)
                log.info(f'"{dest.name}" imported into {dest.parent.name}')
        log.info(f'theme "{saved}" imported')
        return ThemeImportResult(name=saved)

    async def export_theme_zip(
        self, theme_name: str, mode_name: str | None = None, **options: Any
    ) -> ArchiveResult:
        """
        Export a theme as `export_theme` does, into a .zip to download.

        Args:
            theme_name (str): Theme name.
            mode_name (str | None): Mode name. Defaults to config.
            **options (Any): The rest of `export_theme`'s options.

        Returns:
            ArchiveResult: The archive, `<theme>_<mode>.zip`.
        """
        with new_folder() as (archive_id, folder):
            exported = await self.export_theme(
                theme_name, folder, mode_name=mode_name, **options
            )
            dump_dir = Path(exported.path)
            filename = f"{dump_dir.name}.zip"
            await asyncio.to_thread(
                theme_export.zip_folder, dump_dir, folder / filename
            )
            await asyncio.to_thread(shutil.rmtree, dump_dir)
        return ArchiveResult(id=archive_id, filename=filename)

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
        theme = self._loaded(theme_name)
        mode_name = tutils.resolve_mode_name(theme, mode_name or self.config.mode)

        dump_dir = theme_export.new_export_dir(out_dir, theme_name, mode_name)

        # TODO check success
        await self._run_theme(
            theme,
            mode_name,
            palette_name=palette_name,
            styles_names=styles_names,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            out_dir=dump_dir,
            print_theme_dict=print_theme_dict,
        )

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
        await self._apply_to_module(await self.mm.install_module(source))

    async def update_module(self, module_name: str) -> None:
        """
        Pull a module cloned from git, and apply the current theme to it.

        Args:
            module_name (str): Module to update.

        Returns:
            None
        """
        await self.mm.update_module(module_name)
        await self._apply_to_module(module_name)

    async def _apply_to_module(self, module_name: str) -> None:
        """Apply the current theme to one module, if it is enabled."""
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
            await self._run_theme(
                self.themes[theme_name], mode_name, include_modules=[module_name]
            )

            log.info(f'theme "{theme_name}" applied to "{module_name}"')


def _mtime(theme_dir: Path) -> float | None:
    """A theme file's mtime in milliseconds, as `read_theme` takes it."""
    try:
        return os.path.getmtime(theme_dir / "theme.yaml") * 1000
    except OSError:
        return None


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


def _free_global(
    directory: Path, name: str, content: dict[str, Any], taken: set[Path]
) -> Path:
    """
    Where a global style or palette with `content` goes in `directory`: the
    file with `name` or `name_<n>` that holds the same content, or the first
    one that neither exists nor is `taken` by another import.
    """
    n = 1
    dest = child_path(directory, name, ".yaml")
    # a dangling symlink is taken too: writing it would fail after the save
    while os.path.lexists(dest) or dest in taken:
        try:
            if dest.exists() and same_data(load_yaml(dest), content):
                return dest
        except Exception as e:
            log.debug(f'"{dest}" is not readable YAML: {e!r}')
        n += 1
        dest = child_path(directory, f"{name}_{n}", ".yaml")
    return dest


def _merged(under: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Two styles merged key by key, as the theme_dict's layers merge."""
    merged = dict(under)
    for key, value in over.items():
        below = merged.get(key)
        if isinstance(value, dict) and isinstance(below, dict):
            merged[key] = _merged(below, value)
        else:
            merged[key] = value
    return merged


def _copy_global_in(theme: Theme, name: str, content: Style | GlobalPalette) -> None:
    """
    Replace a theme's links to a global with a copy of it: the palette's
    colors in each mode that links it, or the style's keys under the
    theme's or mode's own.
    """
    if isinstance(content, GlobalPalette):
        colors = Palette.model_validate(content.model_dump(exclude={"name"}))
        for mode in theme.modes.values():
            if isinstance(mode.palette, LinkPalette) and (
                mode.palette.from_global == name
            ):
                mode.palette = colors.model_copy(deep=True)
        return
    holders: list[Theme | Mode] = [theme, *theme.modes.values()]
    for holder in holders:
        if holder.style.get("from_global") == name:
            own = {k: v for k, v in holder.style.items() if k != "from_global"}
            holder.style = _merged(deepcopy(content), own)

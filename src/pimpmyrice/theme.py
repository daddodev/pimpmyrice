import asyncio
import logging
import random
import shutil
from importlib import resources
from pathlib import Path
from typing import Any, BinaryIO, Callable

import rich.pretty

from pimpmyrice import assets, parsers, schemas
from pimpmyrice import theme_utils as tutils
from pimpmyrice.colors import GlobalPalette, get_palettes
from pimpmyrice.completions import generate_shell_suggestions
from pimpmyrice.config_paths import (
    BASE_STYLE_FILE,
    CONFIG_FILE,
    STYLES_DIR,
    THEMES_DIR,
    THUMBNAILS_DIR,
)
from pimpmyrice.edit_args import child_path
from pimpmyrice.files import create_config_dirs, download_file, load_yaml, save_yaml
from pimpmyrice.migrations import (
    migrate_json_files,
    migrate_json_to_yaml,
    migrate_style_dict,
)
from pimpmyrice.module import ModuleManager
from pimpmyrice.module_utils import ModuleState
from pimpmyrice.theme_utils import (
    Mode,
    PaletteGeneratorType,
    Style,
    Theme,
    ThemeConfig,
    get_palette_generators,
    parse_colors_in_style,
)
from pimpmyrice.utils import Timer, move_thumbnails

log = logging.getLogger(__name__)


def _new_export_file(path: Path) -> BinaryIO:
    """
    Open a new file in an export, refusing one a file action already wrote.

    Args:
        path (Path): Output path.

    Returns:
        BinaryIO: The file, open for writing.
    """
    try:
        return open(path, "xb")
    except FileExistsError:
        raise Exception(f'another file action already exported "{path}"') from None


class ThemeManager:
    """
    Manage themes, styles, palettes, and module execution.

    Orchestrates theme parsing, generation, persistence, application, and
    integrations with modules.
    """

    def __init__(self) -> None:
        timer = Timer()
        create_config_dirs()
        self.base_style = self.get_base_style()
        self.styles = self.get_styles()
        self.palettes = self.get_palettes()
        self.palette_generators = self.get_palette_generators()
        self.themes = self.get_themes()
        self.config = self.get_config()
        self.mm = ModuleManager(self.config)

        generators: list[tuple[str, Callable[[], None]]] = [
            ("theme schema", lambda: schemas.generate_theme_json_schema(self)),
            ("module schema", schemas.generate_module_json_schema),
            ("shell completions", lambda: generate_shell_suggestions(self)),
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

    def get_config(self) -> ThemeConfig:
        """
        Load user configuration from disk.

        Returns:
            ThemeConfig: Current configuration (theme/mode, etc.).
        """
        config = tutils.read_config()
        if not CONFIG_FILE.exists():
            save_yaml(CONFIG_FILE, config.model_dump(mode="json"))
        if config.theme not in self.themes:
            config.theme = None
        return config

    def save_config(self) -> None:
        """
        Save the current theme and mode to the config file.

        The other settings, such as `disabled_modules`, keep their content on
        disk, which is loaded back into memory.

        Returns:
            None
        """

        def set_theme_and_mode(data: dict[str, Any]) -> None:
            data["theme"] = self.config.theme
            data["mode"] = self.config.mode

        config = tutils.edit_config(set_theme_and_mode)
        self.mm.sync_disabled(config.disabled_modules)

    @staticmethod
    def get_base_style() -> dict[str, Any]:
        """
        Load the base style definition.

        Returns:
            dict[str, Any]: Base style content.
        """
        try:
            migrate_json_to_yaml(BASE_STYLE_FILE)
            if not BASE_STYLE_FILE.exists():
                with resources.as_file(
                    resources.files(assets) / "default_base_style.yaml"
                ) as source:
                    shutil.copy(source, BASE_STYLE_FILE)
            base_style = load_yaml(BASE_STYLE_FILE)
            return parse_colors_in_style(base_style)
        except Exception:
            log.error(f'failed loading "{BASE_STYLE_FILE}"')
            raise

    async def save_base_style(self, base_style: dict[str, Any]) -> None:
        """
        Save and apply a new base style.

        Args:
            base_style (dict[str, Any]): Base style content.

        Returns:
            None
        """
        save_yaml(BASE_STYLE_FILE, base_style)
        self.base_style = parse_colors_in_style(base_style)
        try:
            schemas.generate_theme_json_schema(self)
        except Exception as e:
            log.debug("exception:", exc_info=e)
            log.error(f"failed to generate the theme schema: {e}")

    @staticmethod
    def get_styles() -> dict[str, Style]:
        """
        Discover available styles.

        Returns:
            dict[str, Style]: Map of style name to style definition.
        """
        styles: dict[str, Style] = {}
        migrate_json_files(STYLES_DIR)
        for f in STYLES_DIR.glob("*.yaml"):
            try:
                style_data = load_yaml(f)
                migrated = migrate_style_dict(style_data)
                if migrated is not None:
                    log.info(f"migrating style '{f.stem}' to new syntax")
                    save_yaml(f, migrated)
                    style_data = migrated
                styles[f.stem] = parse_colors_in_style(style_data)
            except Exception as e:
                log.error(f'Failed to load style "{f.stem}": {e}')
                continue
        return styles

    @staticmethod
    def get_palettes() -> dict[str, GlobalPalette]:
        """
        Discover available global palettes.

        Returns:
            dict[str, GlobalPalette]: Map of palette name to palette.
        """
        return get_palettes()

    @staticmethod
    def get_palette_generators() -> dict[str, PaletteGeneratorType]:
        """
        Discover available palette generators.

        Returns:
            dict[str, PaletteGeneratorType]: Name to generator function.
        """
        return get_palette_generators()

    def parse_theme(self, theme_path: Path) -> Theme:
        """
        Parse a theme directory.

        Args:
            theme_path (Path): Path to theme directory.

        Returns:
            Theme: Parsed theme.
        """
        theme = parsers.parse_theme(theme_path)

        return theme

    def get_themes(self) -> dict[str, Theme]:
        """
        Load all themes from disk.

        Returns:
            dict[str, Theme]: Map of theme name to theme.
        """
        timer = Timer()

        themes: dict[str, Theme] = {}

        for directory in THEMES_DIR.iterdir():
            if not (
                (directory / "theme.yaml").is_file()
                # migrated on load
                or (directory / "theme.json").is_file()
            ):
                continue

            try:
                theme = self.parse_theme(directory)
            except Exception as e:
                log.exception(e)
                log.error(f'Error parsing theme "{directory.name}": {str(e)}')
                continue

            themes[directory.name] = theme

        log.debug(f"{len(themes)} themes loaded in {timer.elapsed:.4f} sec")

        return themes

    async def generate_theme(
        self,
        image: str,
        name: str | None = None,
        tags: set[str] | None = None,
        apply: bool = False,
    ) -> None:
        """
        Generate a theme from an image and optionally apply it.

        Args:
            image (str): File path or URL.
            name (str | None): Theme name override. Defaults to None.
            tags (set[str] | None): Tags to set. Defaults to None.
            apply (bool): Apply after generation. Defaults to False.

        Returns:
            None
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
            raise Exception(f'theme "{theme_name}" not found')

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
        Persist a theme to disk, handling renames and asset imports.

        Args:
            theme (Theme): Theme to save.
            old_name (str | None): Previous name (for rename). Defaults to None.

        Returns:
            str: Final theme name saved on disk.
        """
        # a mode without its own wallpaper shares the theme's object, so each
        # object is handled once
        wallpapers = list(
            {
                id(wp): wp
                for wp in (
                    theme.wallpaper,
                    *(m.wallpaper for m in theme.modes.values()),
                )
                if wp
            }.values()
        )
        # check what can fail before changing anything on disk: every
        # wallpaper must exist, and images from outside the theme directory
        # get copied into it
        for wp in wallpapers:
            if not wp.path.is_file():
                raise FileNotFoundError(f'wallpaper not found at "{wp.path}"')

        # the theme takes the new name only once the checks pass, so a failed
        # save leaves the passed object unchanged
        # TODO move theme name check
        renamed = False
        if not old_name:
            new_name = tutils.valid_theme_name(name=theme.name, themes=self.themes)
            theme_dir = THEMES_DIR / new_name
            theme_dir.mkdir()
            theme.name = new_name

        elif old_name != theme.name:
            new_name = tutils.valid_theme_name(name=theme.name, themes=self.themes)
            theme_dir = THEMES_DIR / new_name
            old_dir = THEMES_DIR / old_name
            if not old_dir.is_dir():
                raise FileNotFoundError(f'theme directory "{old_dir}" not found')
            if theme_dir.exists():
                raise FileExistsError(f'"{theme_dir}" already exists')

            # copy outside images in before the move: nothing about the images
            # can fail once the directory has moved, and every wallpaper is a
            # plain path inside it
            for wp in wallpapers:
                wp.path = tutils.import_image(wp.path, old_dir)
            old_dir.rename(theme_dir)
            theme.name = new_name
            renamed = True

            for wp in wallpapers:
                wp.path = theme_dir / wp.path.absolute().relative_to(old_dir.absolute())

            move_thumbnails(old_name, theme.name)
        else:
            theme_dir = THEMES_DIR / theme.name

        theme.path = theme_dir
        if not renamed:
            for wp in wallpapers:
                wp.path = tutils.import_image(wp.path, theme_dir)

        dump = tutils.dump_theme_for_file(theme)

        save_yaml(theme_dir / "theme.yaml", dump)

        parsed_theme = self.parse_theme(THEMES_DIR / theme.name)

        self.themes[theme.name] = parsed_theme

        if old_name and old_name != theme.name:
            self.themes.pop(old_name)

            if self.config.theme == old_name:
                self.config.theme = theme.name
                self.save_config()

        return theme.name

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
                    raise Exception(f'theme "{theme_name}" not found')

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
        Delete a theme from disk and memory.

        Args:
            theme_name (str): Theme to delete.

        Returns:
            None
        """
        if theme_name not in self.themes:
            raise Exception(f'theme "{theme_name}" not found')

        theme = self.themes[theme_name]

        if not str(theme.path).startswith(str(THEMES_DIR)) or theme.path == THEMES_DIR:
            raise Exception(f'"{theme.path}" not in "{THEMES_DIR}"')

        shutil.rmtree(theme.path)
        self.themes.pop(theme_name)

        thumb_dir = THUMBNAILS_DIR / theme_name
        # thumbnails are a cache, so a failure must not stop the delete
        try:
            if thumb_dir.is_dir() and thumb_dir != THUMBNAILS_DIR:
                shutil.rmtree(thumb_dir)
        except OSError as e:
            log.warning(f'failed to delete thumbnails at "{thumb_dir}": {e}')

        if theme_name == self.config.theme:
            self.config.theme = None
            self.save_config()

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
    ) -> None:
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

        Returns:
            None
        """
        if not theme_name:
            if not self.config.theme:
                raise Exception("No current theme")
            theme_name = self.config.theme
        elif theme_name not in self.themes:
            raise Exception(f'theme "{theme_name}" not found')

        # config.mode keeps the requested mode when the theme lacks it
        requested_mode = mode_name or self.config.mode
        mode_name = tutils.resolve_mode_name(self.themes[theme_name], requested_mode)

        log.info(f'applying theme "{theme_name}" {mode_name}...')

        states = await self._run_theme(
            theme_name,
            mode_name,
            palette_name=palette_name,
            styles_names=styles_names,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            print_theme_dict=print_theme_dict,
        )
        completed = sum(s == ModuleState.COMPLETED for s in states.values())
        failed = sum(s == ModuleState.FAILED for s in states.values())

        if failed and not completed:
            raise Exception(f'theme "{theme_name}" not applied: every module failed')

        self.config.theme = theme_name
        self.config.mode = requested_mode
        self.save_config()

        if failed:
            plural = "module" if failed == 1 else "modules"
            log.warning(
                f'theme "{theme_name}" {mode_name} applied, {failed} {plural} failed'
            )
        else:
            log.info(f'theme "{theme_name}" {mode_name} applied')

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
    ) -> dict[str, ModuleState]:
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

        Returns:
            dict[str, ModuleState]: Final state of each module.
        """
        try:
            theme_dict = tutils.gen_theme_dict(
                self.themes[theme_name],
                mode_name,
                self.base_style,
                self.styles,
                self.palettes,
                palette_name=palette_name,
                styles_names=styles_names,
            )
        except Exception as e:
            log.error(str(e))
            raise Exception(f'error generating the theme_dict for theme "{theme_name}"')

        if print_theme_dict:
            pretty = rich.pretty.pretty_repr(theme_dict)
            log.info("generated theme_dict:\r\n" + pretty)

        return await self.mm.run_modules(
            theme_dict,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            out_dir=out_dir,
        )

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
    ) -> None:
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

        Returns:
            None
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
        await self.apply_theme(
            theme_name,
            mode_name=mode_name,
            styles_names=styles_names,
            palette_name=palette_name,
            include_modules=include_modules,
            exclude_modules=exclude_modules,
            print_theme_dict=print_theme_dict,
        )

    async def toggle_mode(self) -> None:
        """
        Toggle between light and dark modes for the current theme.

        Returns:
            None
        """
        if not self.config.theme:
            raise Exception("no theme set")

        mode_name = "light" if self.config.mode == "dark" else "dark"

        await self.apply_theme(mode_name=mode_name)

    async def set_mode(self, mode_name: str) -> None:
        """
        Set the current mode and apply it.

        Args:
            mode_name (str): Mode name (e.g., "light" or "dark").

        Returns:
            None
        """
        if not self.config.theme:
            raise Exception("no theme set")

        return await self.apply_theme(mode_name=mode_name)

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
                log.error(f'theme "{theme_name}" not found')
                continue

            theme = self.themes[theme_name]

            for tag in tags:
                theme.tags.add(tag)
                await self.save_theme(theme, theme.name)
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
                log.error(f'theme "{theme_name}" not found')
                continue

            theme = self.themes[theme_name]

            for tag in tags:
                if tag in theme.tags:
                    theme.tags.remove(tag)
                    await self.save_theme(theme, theme.name)
                    log.info(f'tag "{tag}" removed from theme "{theme.name}"')

    async def list_themes(self) -> None:
        """
        Log all themes and their tags.

        Returns:
            None
        """
        log.info("\nNAME\t\t\tTAGS\n")
        for theme in self.themes.values():
            log.info(f"{theme.name:10}\t\t{', '.join(theme.tags)}")

    async def list_tags(self) -> None:
        """
        Log all known tags.

        Returns:
            None
        """
        log.info("\n".join(self.tags))

    async def list_modes(self) -> None:
        """
        Log the modes of the current theme.

        Returns:
            None
        """
        if not self.config.theme:
            raise Exception("no theme set")

        if self.config.theme not in self.themes:
            raise Exception(f'theme "{self.config.theme}" not found')

        for mode in self.themes[self.config.theme].modes:
            log.info(mode)

    async def list_palettes(self) -> None:
        """
        Log all known palettes.

        Returns:
            None
        """
        for palette in self.palettes:
            log.info(f"{palette}")

    async def list_styles(self) -> None:
        """
        Log all known styles.

        Returns:
            None
        """
        for style in self.styles:
            log.info(f"{style}")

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
    ) -> None:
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
            None
        """
        if theme_name not in self.themes:
            raise Exception(f'theme "{theme_name}" not found')

        mode_name = tutils.resolve_mode_name(
            self.themes[theme_name], mode_name or self.config.mode
        )

        # a mode name is a key in theme.yaml, so it may hold a path separator
        dump_dir = child_path(out_dir, f"{theme_name}_{mode_name}")

        if dump_dir.exists():
            raise Exception(f'directory "{dump_dir}" already exists')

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

        dump_dir.mkdir(parents=True, exist_ok=True)
        with (
            open(wp.path, "rb") as src,
            _new_export_file(dump_dir / wp.path.name) as dst,
        ):
            shutil.copyfileobj(src, dst)

        readme = f"""# "{theme_name}" {mode_name} theme dotfiles

Dump generated with [pimp](https://github.com/daddodev/pimpmyrice) `theme export`

## Requirements:

"""

        with _new_export_file(dump_dir / "README.md") as f:
            f.write(readme.encode())

        log.info(f'theme "{theme_name}" exported to {dump_dir}')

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

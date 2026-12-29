"""
Run a command on a ThemeManager.

`execute` is the only way commands run, in the CLI process and in the
daemon alike.
"""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from typing_extensions import assert_never

from pimpmyrice import commands as c
from pimpmyrice import daemon_control
from pimpmyrice.colors import Palette, adjust_palette
from pimpmyrice.config_paths import MODULES_DIR, PIMP_CONFIG_DIR
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.progress import ProgressSink, no_progress
from pimpmyrice.results import (
    BaseStyleResult,
    ConfigResult,
    GenResult,
    InfoResult,
    PaletteResult,
    Result,
)
from pimpmyrice.theme import ThemeManager
from pimpmyrice.theme_utils import dump_style, resolve_mode_name
from pimpmyrice.utils import validation_message


def _apply_kwargs(options: c.ApplyOptions) -> dict[str, Any]:
    """The `apply_theme` arguments every apply command shares."""
    return {
        "palette_name": options.palette,
        "styles_names": options.styles or None,
        "include_modules": options.modules or None,
        "exclude_modules": options.exclude_modules or None,
        "print_theme_dict": options.print_theme_dict,
    }


async def execute(
    tm: ThemeManager, command: c.Command, progress: ProgressSink = no_progress
) -> Result | None:
    """
    Run a command.

    Args:
        tm (ThemeManager): The theme manager to run it on.
        command (Command): The command.
        progress (ProgressSink): Gets each module's progress during an apply.

    Returns:
        Result | None: What the command returns, or None for commands that
            only change state.
    """
    match command:
        case c.ThemeSet():
            return await tm.apply_theme(
                theme_name=command.theme,
                mode_name=command.mode,
                progress=progress,
                **_apply_kwargs(command),
            )
        case c.Random():
            return await tm.set_random_theme(
                mode_name=command.mode,
                name_includes=command.name,
                include_tags=set(command.tags) or None,
                exclude_tags=set(command.exclude_tags) or None,
                progress=progress,
                **_apply_kwargs(command),
            )
        case c.Refresh():
            return await tm.apply_theme(
                mode_name=command.mode, progress=progress, **_apply_kwargs(command)
            )
        case c.ThemeExport():
            return await tm.export_theme(
                command.theme,
                out_dir=Path(command.out_dir).absolute(),
                mode_name=command.mode,
                **_apply_kwargs(command),
            )
        case c.Gen():
            names: list[str] = []
            errors: list[Exception] = []
            for image in command.images:
                try:
                    names.append(
                        await tm.generate_theme(
                            image, name=command.name, tags=set(command.tags) or None
                        )
                    )
                except Exception as e:
                    errors.append(e)
                    break
            # only the last theme: applying each in turn ends the same way
            applied = None
            if command.apply and names:
                try:
                    applied = await tm.apply_theme(names[-1], progress=progress)
                except CommandFailed as e:
                    applied = e.result
                    errors.append(e)
                except Exception as e:
                    errors.append(e)
            result = GenResult(themes=names, applied=applied)
            if errors:
                # the themes it saved, and the apply report, still reach pimp
                message = "\n".join(str(e) for e in errors)
                raise CommandFailed(message, result) from errors[0]
            return result
        case c.ThemeRename():
            await tm.rename_theme(command.theme, command.new_name)
        case c.ThemeDelete():
            await tm.delete_theme(command.theme)
        case c.ThemeList():
            return await tm.list_themes()
        case c.ThemeRegen():
            await tm.rewrite_themes(regen_colors=True, names=command.themes)
        case c.ThemeRewrite():
            await tm.rewrite_themes(name_includes=command.name, names=command.themes)
        case c.ThemeShow():
            return await tm.show_theme(command.theme, command.mode)
        case c.ThemeDict():
            return await tm.get_theme_dict(
                command.theme,
                command.mode,
                file=command.file,
                base_style=command.base_style,
                styles=command.styles,
            )
        case c.ModeSet():
            return await tm.set_mode(command.mode, progress=progress)
        case c.ModeToggle():
            return await tm.toggle_mode(progress=progress)
        case c.ModeList():
            return await tm.list_modes()
        case c.StyleList():
            return await tm.list_styles()
        case c.PaletteList():
            return await tm.list_palettes()
        case c.StyleGet():
            return await tm.get_styles(command.names)
        case c.StyleSet():
            await tm.save_global(
                "style", command.name, command.style, progress, command.replace
            )
        case c.StyleDelete():
            await tm.delete_global("style", command.name, command.unlink)
        case c.PaletteGet():
            return await tm.get_palettes(command.names)
        case c.PaletteSet():
            await tm.save_global(
                "palette", command.name, command.palette, progress, command.replace
            )
        case c.PaletteDelete():
            await tm.delete_global("palette", command.name, command.unlink)
        case c.TagsAdd():
            await tm.add_tags(command.themes, set(command.tags))
        case c.TagsRemove():
            await tm.remove_tags(command.themes, set(command.tags))
        case c.TagsList():
            return await tm.list_tags()
        case c.ModuleInstall():
            for source in command.sources:
                await tm.install_module(source)
        case c.ModuleClone():
            for source in command.sources:
                await tm.mm.clone_module(source, out_dir=command.out or MODULES_DIR)
        case c.ModuleInit():
            await tm.mm.init_module(command.module)
        case c.ModuleScript():
            await tm.mm.run_module_script(
                tm, command.module, command.script, script_args=command.args
            )
        case c.ModuleCreate():
            await tm.mm.create_module(command.module)
        case c.ModuleDelete():
            for name in command.modules:
                await tm.mm.delete_module(name)
        case c.ModuleEnable():
            for name in command.modules:
                await tm.mm.set_enabled(name, True)
        case c.ModuleDisable():
            for name in command.modules:
                await tm.mm.set_enabled(name, False)
        case c.ModuleList():
            return await tm.mm.list_modules()
        case c.ModuleOfficial():
            return await tm.mm.list_official()
        case c.ModuleUpdate():
            await tm.update_module(command.module)
        case c.ModuleFileGet():
            return await tm.mm.get_module_file(command.module)
        case c.ModuleRewrite():
            await tm.mm.rewrite_modules(
                name_includes=command.name, names=command.modules
            )
        case c.Info():
            return info(tm)
        case c.ThemeGet():
            return await tm.get_themes(command.names)
        case c.ThemeStyleSet():
            await tm.save_theme_style(command.theme, command.style, progress)
        case c.ConfigGet():
            return ConfigResult(config=tm.config.model_dump(mode="json"))
        case c.BaseStyleGet():
            return BaseStyleResult(style=dump_style(tm.base_style))
        case c.BaseStyleSet():
            await tm.save_base_style(command.style, progress)
        case c.ModuleGet():
            return await tm.mm.get_modules(command.names)
        case c.FiltersGet():
            return tm.get_theme_filters()
        case c.FiltersSet():
            tm.save_theme_filters(command.filters, command.default)
        case c.ThemeFileGet():
            return await tm.get_theme_file(command.theme)
        case c.ThemeUpdate():
            return await tm.update_theme(
                command.theme,
                command.file,
                new_name=command.new_name,
                last_modified=command.last_modified,
                text=command.text,
                apply=command.apply,
                mode_name=command.mode,
                progress=progress,
            )
        case c.ThemePreview():
            return await tm.preview_theme(
                command.theme, command.file, command.mode, progress
            )
        case c.PaletteGenerate():
            return await tm.generate_palettes(
                command.theme, command.mode, command.image
            )
        case c.PaletteAdjust():
            try:
                palette = Palette.model_validate(command.palette)
            except ValidationError as e:
                raise Exception(f"invalid palette: {validation_message(e)}") from e
            adjusted = adjust_palette(
                palette,
                hue=command.hue,
                saturation=command.saturation,
                lightness=command.lightness,
                contrast=command.contrast,
            )
            return PaletteResult(palette=adjusted.model_dump(mode="json"))
        case c.SchemaGet():
            return await tm.get_schema(command.name)
        case c.ThemeShare():
            return await tm.share_theme(command.theme)
        case c.ThemeImport():
            return await tm.import_theme(Path(command.archive))
        case c.ThemeExportZip():
            return await tm.export_theme_zip(
                command.theme, mode_name=command.mode, **_apply_kwargs(command)
            )
        case _:
            assert_never(command)
    return None


def info(tm: ThemeManager) -> InfoResult:
    """
    The current theme, its palette, the counts, the daemon's state and
    the config folder.

    Args:
        tm (ThemeManager): The theme manager.

    Returns:
        InfoResult: The state at a glance.
    """
    # the config keeps the requested mode; a theme without it applied its first
    mode_name = tm.config.mode
    theme = tm.themes.get(tm.config.theme or "")
    if theme is not None and theme.modes:
        mode_name = resolve_mode_name(theme, mode_name, warn=False)
    palette = tm.palette_for()
    return InfoResult(
        version=version("pimpmyrice"),
        theme=tm.config.theme,
        mode=mode_name,
        palette=palette.named_colors() if palette else [],
        themes=len(tm.themes),
        modules=len(tm.mm.modules),
        enabled_modules=sum(m.enabled for m in tm.mm.modules.values()),
        daemon=daemon_control.status(),
        config_dir=str(PIMP_CONFIG_DIR),
    )

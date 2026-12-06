import logging
from importlib.metadata import version
from pathlib import Path
from typing import Any

from pimpmyrice.theme import ThemeManager

log = logging.getLogger(__name__)


async def process_args(tm: ThemeManager, args: dict[str, Any]) -> None:
    """
    Dispatch CLI arguments to theme and module operations.

    Args:
        tm (ThemeManager): Theme manager instance.
        args (dict[str, Any]): Parsed docopt arguments.

    Returns:
        None
    """
    options = {
        "mode_name": args["MODE"] or args["--mode"],
        "palette_name": args["--palette"],
        "print_theme_dict": args["--print-theme-dict"],
    }

    if t := args["--tags"]:
        tags = set(t.split(","))
    else:
        tags = set()

    if t := args["--exclude-tags"]:
        exclude_tags = set(t.split(","))
    else:
        exclude_tags = set()

    if styles_names := args["--style"]:
        options["styles_names"] = styles_names.split(",")

    if modules := args["--modules"]:
        options["include_modules"] = modules.split(",")
    elif modules := args["--exclude-modules"]:
        options["exclude_modules"] = modules.split(",")

    # The first branch whose key is set wins, so commands that share a word
    # with another command ("theme gen", "theme regen", "mode list",
    # "theme rewrite") must come before the branch for that word.
    if args["list"]:
        if args["mode"]:
            await tm.list_modes()
            return
        elif args["module"]:
            await tm.mm.list_modules()
            return
        elif args["theme"]:
            await tm.list_themes()
            return
        elif args["tags"]:
            await tm.list_tags()
            return
        elif args["palette"]:
            await tm.list_palettes()
            return
        elif args["style"]:
            await tm.list_styles()
            return

    elif args["random"]:
        if name_includes := args["--name"]:
            options["name_includes"] = name_includes
        if tags:
            options["include_tags"] = tags
        if exclude_tags:
            options["exclude_tags"] = exclude_tags
        await tm.set_random_theme(**options)
        return

    elif args["refresh"]:
        await tm.apply_theme(**options)
        return

    elif args["gen"]:
        a = {}

        if args["--name"]:
            a["name"] = args["--name"]

        if tags:
            a["tags"] = tags

        if apply := args["--apply"]:
            a["apply"] = apply

        for img in args["IMAGE"]:
            await tm.generate_theme(image=img, **a)
        return

    elif args["regen"]:
        await tm.rewrite_themes(regen_colors=True, names=args["THEMES"])
        return

    elif args["rewrite"]:
        if args["theme"] or args["themes"]:
            await tm.rewrite_themes(name_includes=args["--name"], names=args["THEMES"])
            return
        elif args["module"] or args["modules"]:
            await tm.mm.rewrite_modules(
                name_includes=args["--name"], names=args["MODULES"]
            )
            return

    elif args["theme"]:
        if args["set"]:
            await tm.apply_theme(theme_name=args["THEME"], **options)
            return

        elif args["rename"]:
            await tm.rename_theme(
                theme_name=args["THEME"],
                new_name=args["NEW_NAME"],
            )
            return

        elif args["delete"]:
            await tm.delete_theme(args["THEME"])
            return

        elif args["export"]:
            await tm.export_theme(
                args["THEME"], out_dir=Path(args["OUT_DIR"]).absolute(), **options
            )
            return

    elif args["module"]:
        if args["create"]:
            await tm.mm.create_module(args["MODULE_NAME"])
            return

        elif args["install"]:
            for url in args["MODULE_URL"]:
                await tm.install_module(url)
            return

        elif args["clone"]:
            for url in args["MODULE_URL"]:
                await tm.mm.clone_module(url, out_dir=args["--out"])
            return

        elif args["init"]:
            await tm.mm.init_module(args["MODULE"])
            return

        elif args["delete"]:
            for module_name in args["MODULES"]:
                await tm.mm.delete_module(module_name)
            return

        elif args["enable"]:
            for module_name in args["MODULES"]:
                await tm.mm.set_enabled(module_name, True)
            return

        elif args["disable"]:
            for module_name in args["MODULES"]:
                await tm.mm.set_enabled(module_name, False)
            return

        elif args["script"]:
            await tm.mm.run_module_script(
                tm,
                module_name=args["MODULE"],
                script=args["SCRIPT"],
                script_args=args["SCRIPT_ARGS"],
            )
            return

    elif args["tags"]:
        if args["add"]:
            await tm.add_tags(args["THEMES"], tags)
            return
        elif args["remove"]:
            await tm.remove_tags(args["THEMES"], tags)
            return

    elif args["toggle"]:
        await tm.toggle_mode()
        return

    elif args["mode"]:
        mode = args["MODE"]

        await tm.set_mode(mode)
        return

    elif args["info"]:
        # TODO use Rich Table?
        msg = f"""🍙 PimpMyRice {version("pimpmyrice")}
name: {tm.config.theme}
mode: {tm.config.mode}
themes: {len(tm.themes)}
modules: {len(tm.mm.modules)}
"""

        log.info(msg)
        return

    log.error("not implemented")

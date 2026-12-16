# Themes

Code: `theme.py` (`ThemeManager`), `theme_utils.py` (models, `gen_theme_dict`, `resolve_refs`, `valid_theme_name`), `theme_store.py` (`ThemeStore`, `read_theme`, `dump_theme`, `import_image`), `style_files.py` (reads and saves `base_style.yaml`, global styles and global palettes), `theme_export.py` (the folder `theme export` writes), `template.py` (the style sandbox). User docs in the website repository: `content/docs/config/theme.mdx`, `style.mdx` and `theme_dict.mdx`.

## Theme files

A theme is a directory `themes/<name>/` that holds `theme.yaml` and its wallpaper images. The directory name is the theme name, and `theme.yaml` does not store it. A `theme.json` is migrated on load (`config.md`).

An excerpt, which does not load as written: the `dark` palette's groups are empty here, while a loadable palette sets `color0` to `color15` under `term` and a `bg` and `fg` under each of `normal`, `primary` and `secondary`. It also assumes a global style `rounded` and a global palette `nord`.

```yaml
wallpaper: {path: forest.png, mode: fit, focus: {x: 30%, y: 120px}}
tags: [nature]
style: {from_global: rounded}
modes:
    dark:
        palette: {term: {}, normal: {}, primary: {}, secondary: {}}
    light:
        palette: {from_global: nord}
        wallpaper: forest_light.png
        style: {gaps: {inner: 0}}
```

- `wallpaper` is a file name relative to the theme directory, or a dict with `path`, `mode` (`fill` by default, or `fit`) and `focus`. `focus` takes `x` and `y` in `%` of the image or `px` of the original file, `50%` by default.
- A mode without `wallpaper` uses the theme's.
- A mode `palette` is a full palette or `{from_global: <palette name>}` (`colors.md`).
- Mode names usually match palette generator names (`dark`, `light`), because `pimp gen` creates one mode per generator.

## Loading and saving

`theme_store.py` owns the themes folder. `ThemeStore` holds the loaded themes in `themes`, a plain dict that `ThemeManager.themes` returns and the daemon edits directly, and loads, reloads, saves and deletes them. `ThemeManager.parse_theme`, `save_theme`, `rename_theme` and `delete_theme` keep their signatures for the daemon and call the store. `save_theme` and `delete_theme` then move or clear `config.theme`.

- `read_theme` migrates the file and old syntax (`config.md`), then calls `theme_from_file`, which resolves wallpaper paths against the theme directory, parses colors in the theme and mode styles, ignores `name`, `path` and `last_modified` keys, and validates a mode palette without `from_global` as a full `Palette` first, so its error names the missing color. `read_theme` sets `last_modified` from the file's mtime, in milliseconds. A mode `wallpaper` of `null` shares the theme's, as a missing one does.
- `ThemeStore.save(theme, old_name)` first checks that every wallpaper exists. Without `old_name` it creates a directory under a free name. With an `old_name` that differs from `theme.name` it first copies outside images into the old directory, then renames the theme directory and its thumbnail directory. Otherwise it overwrites in place.
- It then copies any wallpaper outside the theme directory into it, reusing a file there only when its contents match. `path_in_dir` decides "outside" on the absolute path as written, without following symlinks, and any `..` counts as outside, since after a symlink it can lead anywhere. An image in a theme subfolder stays in place, and `../shared/wall.png` or `sub/../wall.png` is copied in, or reused when the content matches. It then writes the output of `dump_theme`, reads the theme back from disk into `themes` and, after a rename, drops the old entry. `ThemeManager.save_theme` then moves `config.theme` along.
- Nothing is rolled back. Before changing the disk, `ThemeStore.save` checks only that the wallpapers exist and, for a rename, that the old directory exists and the new one does not. `rename_theme` saves a deep copy, so a failed rename leaves the loaded theme as it was. A rename that fails while copying images in, before the move, leaves the copies already made in the old directory, unreferenced. A failure after the directory was created or renamed, while copying a wallpaper, writing `theme.yaml` or re-parsing, leaves the directory and thumbnails on disk under the new name, while `tm.themes` and `config.theme` keep the old name until the next load.
- `dump_theme` writes wallpaper paths relative to the theme folder. A path outside it stays absolute, which only a theme read for the app (`theme file`) has, since `save` copies outside images in first. It drops `name`, `path`, `last_modified`, an empty `style` or `tags`, the default wallpaper `mode` and `focus`, and any mode wallpaper equal to the theme's, and sorts `tags`, a set, so saving the same theme twice writes the same file. `read_theme` gives such a mode the theme's own `Wallpaper` object, which `ThemeStore.save` relies on to move each wallpaper once. Colors serialize as `#rrggbb`, or `#rrggbbaa` when translucent (`colors.md`). `tests/test_theme_store.py` saves a theme that sets every field and checks that saving what it reads writes the same file; extend `full_theme` there with every field you add to `Theme`, `Mode` or `Wallpaper`.
- `valid_theme_name` turns any string into a directory-safe name. It keeps ASCII letters, digits and `-_.() `, cuts to 30 characters, lowercases and turns spaces into `_`. It prefixes a Windows reserved name such as `con` with `_` and cuts again, then strips trailing dots, which Windows drops. An empty result becomes `theme`, and a collision gets a `_2`, `_3` suffix.
- `tm.tags` is computed from the loaded themes on each access.
- `ThemeFile` (`theme_utils.py`) describes what `dump_theme` writes, for the JSON Schema only: the app reads that content with `theme file` and sends it back with `theme update` and `theme preview`. `json_schema_mode_override="validation"` gives every reader the schema with defaults optional, so the API schema has `Mode-Input`, `Wallpaper-Input` and `WallpaperFocus-Input` next to the `-Output` forms `Theme` uses. `tests/test_theme_store.py` checks that its fields stay `Theme`'s minus the derived ones.

## Changes and reloads

`ThemeManager(changes)` takes a `ChangeSink` (`changes.py`) and passes it to its `ConfigFile` and `ModuleManager`. The default drops every change. The daemon sends each change to the clients of `/v1/events`. A change names what changed and carries no content, except `applied`.

- `save_theme` reports `theme_saved`, and a rename reports `theme_deleted` for the old name first. `delete_theme` reports `theme_deleted`. `add_tags` and `remove_tags` save a theme once, and only when its tags change.
- `preview_theme` reports `previewed` with the theme, the mode and the palette, and never `applied` or `config_changed`, so a client that follows the current theme, such as the phone's wallpaper sync, ignores a preview.
- `apply_theme` reports `applied` once `config.yaml` is saved, with the theme, the resolved mode, `include_modules`, `exclude_modules` and the palette the modules got: the palette keys of the theme_dict, which styles can override. A style that makes them an invalid palette leaves the change out. An apply in which every module failed reports nothing. `export_theme` and `install_module` do not call `apply_theme`, so they report no `applied`.
- `ConfigFile` reports `config_changed` after a read or save that changes its copy in memory. A module's `enabled` follows `disabled_modules`, so enabling a module reports `config_changed`, not `module_saved`.
- `save_base_style` reports `base_style_changed` and applies the current theme. `save_theme_style` saves a theme's `style` and applies the theme when it is the current one. `save_global` (`style set`, `palette set`) writes a global file, reads it back with `reload_style` or `reload_palette`, which reports the change, and applies the current theme when the theme links it, also when the content is the same, so a save retries an apply that failed. `delete_global` refuses a global that any theme or mode links, and names the themes. With `unlink` it first saves each of those themes with a copy of the global in place of the link (`_copy_global_in`: the palette's colors, or the style's keys merged under the theme's or mode's own), then deletes it. A style copy that would change a theme's theme_dict in any mode refuses the unlink before any save: a global that resets a key to null cannot fold into a theme style that sets the key again (the same reason `theme share` does not merge globals).
- `reload_theme`, `reload_base_style`, `reload_style`, `reload_palette` and `ModuleManager.reload_module` read one file or folder again for a daemon that watches them. Each changes memory, reports and returns True only when the file differs from memory, so a file this process saved reloads as a no-op. A theme compares without `last_modified`. A missing theme, style, palette or module is dropped from memory; a missing `base_style.yaml` changes nothing, because an editor may be replacing it. A file that fails to parse raises and leaves the loaded copy as it was. A reload that drops the current theme leaves `config.theme` naming it, so an apply of the current theme fails with "not found" until the folder returns or another theme is applied.

## Styles

A style is a nested dict of keywords. Four kinds feed the theme_dict:

- `base_style.yaml` in the config root, with a default for every keyword. The first run copies it from `assets/default_base_style.yaml`.
- global styles, one per `styles/<name>.yaml`
- `style` in `theme.yaml`, for the whole theme or for one mode
- `--style=a,b` on the CLI, global styles applied on top of everything

A theme or mode style with `from_global: <name>` merges its own keys over that global style. The `from_global` key does not reach the theme_dict.

Loading any of these turns every string that starts with `#`, `rgb`, `hsl` or `hsv` and holds no `{{` or `{%` into a `Color`, except the top-level `from_global` of a theme or mode style, which names a style. A string that fails to parse stays a string and logs a warning.

## Style expressions

`resolve_refs` evaluates every string value in the merged dict that contains `{{` or `{%`. List items stay literal.

- Values resolve in dependency order, so a key can read another key that is itself an expression. A reference to a missing key, or a cycle, fails the apply with an error that names the keys.
- `keyword_references` finds the paths a value reads. A non-constant subscript ends a path, so `font[size]` reads all of `font`, and a method call reads the object it is called on, so `group.items()` reads all of `group`. A value never waits on itself: `font.selected: "{{ font[choice].size }}"` waits for the other values in `font`, and a value that does read itself sees it undefined.
- A value that is exactly one `{{ expr }}` keeps the result's Python type, so `"{{primary.bg.adjusted(val='+10')}}"` becomes a `Color`. A plain reference to a model, path or enum, such as `"{{ wallpaper }}"`, returns the original object. Any other value, `"{{a}} {{b}}"` included, renders to a string.
- Theme and style files are shared, so expressions run in `_KeywordSandbox`, an immutable Jinja sandbox. Conditions, loops, filters, `{% set %}` and calls to `Color` methods such as `adjusted()` and `contrasting()` work. Expressions read `keyword_data(theme_dict)`, a plain-data copy: models become dicts of their fields, without computed fields, and paths become `PurePath`s. They cannot do file or path I/O or reach Python modules or classes.
- `wallpaper.thumb` is a plain property, not a field, because reading it writes a thumbnail. Style expressions and JSON dumps leave it out. Module templates can read it.
- A result must be plain data: strings, numbers, `None`, colors and paths, alone or in dicts, lists and tuples. A function or a Jinja helper object raises.
- The size limits count expression results only, as items plus characters: 100,000 for one style key and 1,000,000 summed over every expression in one theme_dict. A result that returns an original model, such as `"{{ wallpaper }}"`, counts as its plain-data copy. Literal values and the rest of the merged theme_dict do not count. `*`, `+` and `**` refuse oversized strings, lists and integers before building them.
- Known gaps: nested loops in one value can keep pimp busy until the apply is cancelled, filters such as `center` are not size-capped, and keys that start with `_` cannot be read with dot access.

Module templates and commands are not sandboxed (`modules.md`).

## The theme_dict

`gen_theme_dict(theme, mode_name, base_style, styles, palettes, palette_name, styles_names)` builds the `AttrDict` that every module receives. It takes its sources as arguments, not the `ThemeManager`, so `tests/test_theme_dict.py` checks the layer order without loading anything. Later layers override earlier ones, and nested dicts merge key by key (`AttrDict.__add__`):

1. the mode palette, or the global palette named by `--palette`, giving `term`, `normal`, `primary` and `secondary`
2. `theme_name`, `mode`, and `wallpaper`, the mode's `Wallpaper` object
3. `base_style.yaml`
4. the theme style's `from_global` style, then the theme style
5. the mode style's `from_global` style, then the mode style
6. each `--style`, in order

Then `resolve_refs` evaluates the expressions, and each top-level key named `wallpaper_*` whose value is a dict with `path` becomes a `Wallpaper` object, with a relative path resolved against the theme directory.

`gen_theme_dict` raises on a mode the theme lacks. Callers resolve the mode first: `resolve_mode_name` returns the requested mode or, with a warning, the theme's first mode. `resolve_palette` returns the `--palette` palette or the mode's own, following a link to a global palette. `ThemeManager.palette_for` calls both without warnings and returns None where an apply would fail. The tray, `theme show` and `info` use it. Each module in stages 2 and 3 then layers `modules_styles.<module name>` over its own copy (`modules.md`).

## Applying

`apply_theme`, `export_theme` and `install_module` each resolve the mode once, then call `ThemeManager._run_theme`. It builds the theme_dict, logs it with `--print-theme-dict` and runs the modules. A build error is logged and raised as "error generating the theme_dict for theme ...".

The app's `theme dict` command builds the same theme_dict without running modules (`get_theme_dict`). It resolves the theme and mode as `theme show` does and returns the dict through `dump_style`, so colors are hex or hexa strings, paths are strings and models such as `Wallpaper` are their JSON form. For the current theme it uses the remembered overrides. The editors pass unsaved content: `file` (the theme's theme.yaml content, read with `theme_from_file`), `base_style`, and `styles`, global styles by name that replace the saved ones and merge last.

- `apply_theme` defaults to `config.theme` and `config.mode`, builds the theme_dict and runs the modules. An apply of the current theme (no theme name: `refresh`, `mode set`, `mode toggle`, the watcher) defaults `palette_name` and `styles_names` to `config.palette` and `config.styles`, dropping a global that is gone with a warning (`_remembered`); an apply of a named theme uses only what it gets. Either way the apply saves what it used with the theme and mode, so `--palette` and `--style` last until the next apply of a named theme. `update_theme` applies the current theme without its name, so a save and apply keeps them, and `preview_theme` uses them for the current theme. `palette_for` and `uses_global` count the remembered overrides for the current theme. When a module failed and none completed, it raises and leaves `config.yaml` unchanged. Otherwise it saves the theme and the requested mode, so a theme without that mode does not change `config.mode` for the next one.
- `set_random_theme` filters by name substring and tags, leaves out the current theme and applies a random match.
- `toggle_mode` switches between `dark` and `light`. `set_mode` applies any mode name.
- `export_theme` writes the modules' `file` actions into `<out_dir>/<theme>_<mode>/`, using the mode it applied, then copies the wallpaper and writes a README there, refusing files a module already wrote (`modules.md`, export).
- `update_theme` (`theme update`) builds a theme from theme.yaml content with `theme_from_file`, relative paths against the theme's folder, and saves it with `save_theme`, renaming it when asked. It refuses content with no mode, a new name another theme has after `valid_theme_name`, and a `last_modified` that is not theme.yaml's mtime on disk, so an editor does not overwrite a change made since it read the file, even one the watcher has not reloaded yet. `theme file` reads that mtime, then the file itself with `read_theme`, so its token and content match the disk, after a touch too, which `reload_theme` ignores. It leaves memory alone: a reload there would hide an outside edit of the current theme from the watcher, which then would not apply it. With `text`, theme.yaml as typed in the app, it writes that text over its own dump when the text reads as what the save wrote (`files.reads_back`), so typed comments stay, and text PyYAML cannot load is not written; `theme file` returns the file's `text` when it reads as the content it returns. With `apply` it then applies the theme; a failed apply raises `CommandFailed` with the `ThemeUpdateResult`, since the save happened.
- `preview_theme` (`theme preview`) builds the theme the same way and runs it through `_apply`, as `apply_theme` does, without saving it or the config. Its wallpapers must exist, and a mode named by the command must be in the content. Applying the current theme again ends a preview. `_run_theme` and `_gen_theme_dict` take a `Theme`, not a name, for it.
- `share_theme` (`theme share`) writes `<theme>.zip`, laid out as the config folder: `themes/<theme>/theme.yaml`, as `dump_yaml` updates the file, its wallpapers, and the files of the global styles and palettes it links under `styles/` and `palettes/`, as they are. Merging the globals into theme.yaml would not be exact, since a later style layer can reset a dict to null. An image outside the folder goes in by file name, and a link to a missing global stays, with a warning. `export_theme_zip` (`theme export zip`) runs `export_theme`'s steps into the archive's folder, packs `<theme>_<mode>/` and deletes it. Both write an archive (`cli.md`, routes). `import_theme` (`theme import`) reads a share file back: `theme_export.unpack_share_zip` unpacks only `themes/<name>/` and the `.yaml` files in `styles/` and `palettes/` into a temporary folder, skipping names that would leave it, up to 200 MB, and refuses a `.yaml` file with YAML aliases, whose shared nodes the readers would walk as a tree. Every wallpaper must lie in the unpacked folder. Each linked global in the file is reused when a file here has the same content under its name or `<name>_<n>`, and otherwise saved under the first free one, which the theme then links; a linked name the file has no global for is never taken. The globals are checked first, `save_theme` copies the theme in under a free name, and then the globals are written.
- `rewrite_themes(regen_colors=True)` reruns each palette generator on the wallpaper of the mode with its name and adds a mode for every generator the theme lacks. Modes with other names keep their palettes.

## Thumbnails

`Wallpaper.thumb`, a property for module templates, calls `get_thumbnail`, which writes a 512 px copy under `thumbnails/<theme>/`, or under `thumbnails/_external/` keyed by a hash of the path for images outside the themes directory. A thumbnail carries its image's mtime and is regenerated when the image changes. Renaming a theme moves its thumbnails, and deleting it deletes them.

# Config, paths and migrations

Code: `config_paths.py`, `files.py`, `schemas.py`, `migrations/`, `config_file.py` (`ThemeConfig`, `ConfigFile`), and `Lock` and `is_locked` in `utils.py`.

## Paths

`config_paths.py` computes every path once, when first imported.

- `HOME_DIR` is the user's home, or `./tests/files` resolved from the working directory when `PIMP_TESTING` is set.
- On Linux the config, cache and runtime roots come from `XDG_CONFIG_HOME`, `XDG_CACHE_HOME` and `XDG_RUNTIME_DIR`, with `HOME_DIR/.config`, `.cache` and `.local/run` as fallbacks. The config folder is `<config root>/pimpmyrice`.
- On Windows and macOS the config folder is `HOME_DIR/pimpmyrice`, where 0.4.3 kept it. The config root, `%APPDATA%` or `~/Library/Application Support`, is only `{{CONFIG_DIR}}` in module paths. The cache root is `%LOCALAPPDATA%` or `~/Library/Caches`.
- Under `PIMP_TESTING` the environment variables are ignored, so every root falls back under `HOME_DIR`, on every OS.
- The cache and runtime roots each get a `pimpmyrice/` subdirectory. macOS keeps runtime files in `~/Library/Application Support/pimpmyrice/run`, and Windows keeps them in the cache folder.
- `pimp info` shows the config folder.

```
<config folder>/
    config.yaml              current theme and mode, remembered overrides, disabled_modules, daemon settings
    base_style.yaml          a default for every style keyword
    theme_filters.yaml       the app's saved theme filters, shared by its clients
    themes/<name>/           theme.yaml and wallpapers
    styles/<name>.yaml       global styles
    palettes/<name>.yaml     global palettes
    palette_generators/<name>.py
    modules/<name>/          module.yaml, templates/, files/
    .json_schemas/           theme.json and module.json
<cache>/pimpmyrice/
    downloads/               images fetched by `pimp gen URL`
    thumbnails/<theme>/      512 px wallpaper thumbnails; _external/ for others
    fonts.json               font families for the theme schema, kept a day
    logs/daemon.log          output of the last daemon pimp started in the background, outside the systemd unit
    python/<tag>-<hash>/     packages modules list in python_dependencies (modules.md)
    uploads/<id>/            images and share files the app sent, kept until unused for an hour
    archives/<id>/<name>.zip theme share files and module exports for the app, kept an hour
    daemon_token             the daemon's token, mode 0600
<runtime>/pimpmyrice/
    server.pid               locked by the daemon while it runs
    server.json              the daemon's host, port, version and start time
    core.pid                 locked while modules run
                             git clones land here before moving to modules/
```

## What a ThemeManager writes at start

Every local command except `edit` builds a `ThemeManager`, and its constructor writes:

- missing directories, `base_style.yaml` (copied from `assets/default_base_style.yaml`) and `config.yaml`
- each file that needs a migration, JSON to YAML included

It then tries to write `.json_schemas/theme.json` and `.json_schemas/module.json`, each in its own `try`. An exception logs an error and the other still runs, so neither is guaranteed to exist after start. Shell completion scripts are written only by `pimp completions install` (`cli.md`).

## Reading and writing files

Read and write config files with `files.py`.

- `load_yaml` reads with PyYAML's safe loader (the C one when available), as YAML 1.1. It rejects a file whose top level is not a mapping and reads an empty file as `{}`.
- `save_yaml` keeps the comments of the file it replaces: it loads the file with ruamel.yaml round-trip, updates the changed keys and checks that PyYAML reads the result back as the data. When ruamel and PyYAML read the old file differently, or the updated text fails that read-back check, it logs a warning and writes a fresh dump, which drops every comment. A fresh dump that fails the check raises. It prepends a `yaml-language-server` schema comment to `theme.yaml` and `module.yaml` when `.json_schemas/<stem>.json` exists.
- `write_atomic` writes through a temporary file and a rename, so an interrupted save leaves the old file. A symlink keeps pointing at its target, which gets the new content, so dotfiles links survive. On POSIX the new file keeps the old one's mode; on Windows the mode is not copied.
- Core keeps JSON only for the schemas, the font cache and the files it migrates.

## config.yaml

`ThemeConfig` holds `theme`, `mode`, `palette`, `styles`, `disabled_modules` and `daemon`. `palette` and `styles` are the global palette and styles the last apply of a theme used, which applies of the current theme keep (`themes.md`, Applying); `_save` writes them only while they hold something. A module is enabled unless its name is in `disabled_modules`; `module.yaml` has no `enabled` key.

`daemon:` (`DaemonConfig`: `host`, default 127.0.0.1, `port`, default 5123, `tray`, default true) says how `pimp daemon start` and `restart` run the daemon. Their flags override it for one run, except while the systemd unit is enabled or running: the unit's daemon reads only this section, so `start` and `restart` refuse `--host`, `--port` and `--no-tray`. A missing section means the defaults, and `ConfigFile` writes the section only when the file has one, so pimp adds nothing to a user's file. The daemon does not act on it: a change takes effect at the next start or restart. The watcher's reload of `config.yaml` takes only `disabled_modules`.

`ConfigFile` owns the file and the copy in memory, `ConfigFile.config`, which is also `ThemeManager.config`. The CLI and the daemon can both save the file, so `ConfigFile` never writes its copy over it. Each change reads the file, edits it and saves it:

- `save_theme_and_mode(theme, mode, palette, styles)` saves the four, then sets them in the copy. Without `palette` and `styles` it clears them.
- `set_disabled` adds or removes one name in `disabled_modules`.
- `reload` saves nothing. `load_module` calls it, so a daemon that loads a new module sees the current list.

After each read or save, the copy takes the file's `disabled_modules` and tells its listeners. `ModuleManager` listens and sets each module's `enabled`. A failed read or save changes nothing in memory, so the daemon never reports a theme the file does not hold. `ThemeManager` clears `config.theme` in memory when that theme is not loaded. `tests/test_config_file.py` uses two `ConfigFile`s to check these rules the way two processes would meet them.

## theme_filters.yaml

`ThemeFilters` (`theme_filters.py`) holds `filters`, a list of `{name, expression}`, and `default`, None or one of their names. Names are stripped, non-empty and unique. The expression is the app's tag expression language, which core stores without reading. A missing file means no filters. `ThemeManager` reads the file at start and keeps it in `theme_filters`. `save_theme_filters`, which `filters set` calls, validates and saves the whole set. `reload_theme_filters` logs an error for an invalid file and keeps memory.

## JSON schemas

`schemas.py` regenerates both schemas on every start, and `save_base_style` regenerates the theme schema. `theme_json_schema` and `style_json_schema` build them for `schema get` too, which the app's YAML tab validates against. The theme schema joins the `Theme` model with a style model built from `base_style.yaml`, plus an entry per installed module under `modules_styles` when the base style has that dict, the known tags, and, when the base style has `font.normal` or `font.mono`, the font families from `fc-list` (PowerShell on Windows), cached in `fonts.json` for a day. The module schema is `Module.model_json_schema()` with each action's `action` required (`require_tags`), since it has a default in Python. Users' editors validate their files against these, so a model change reaches those editors on the next run.

## Migrations

File formats move one way, where the file is read. The models describe only the current shape.

### JSON to YAML

Before 0.5.0 every config file was JSON. Each loader calls `migrate_json_to_yaml(<yaml path>)` before it reads, and `migrate_json_files(dir)` does the same for each `*.json` in `styles/` and `palettes/`. `edit` calls it too, so the editor opens the YAML.

- It writes the YAML to a private temporary file, checks that it loads back as the JSON's data, gives it the JSON's mode plus owner write, renames it into place, then renames the JSON to `<name>.json.bak` (`.bak.1`, `.bak.2` when taken). `$schema` becomes the schema comment. Until the rename, a failure leaves every file as it was and raises.
- When both files exist, the checks run in this order:
  1. A JSON with a backup next to it, `<name>.json.bak` or any `<name>.json.bak.N`, was already migrated. If the backup is a hard link to the JSON, an earlier migration stopped mid-rename and the JSON name is removed. Otherwise the JSON reappeared, for example from a dotfiles manager, and is ignored with one warning per process.
  2. A YAML that holds the JSON's data finishes an interrupted migration: the JSON moves to a backup.
  3. Otherwise the JSON wins and a losing YAML moves to `<name>.yaml.bak`. For modules `module.yaml` wins: a `module.json` with other data, or one that does not parse, is warned about and left in place.

### Config from 0.4.3

0.4.3 kept the config in `~/pimpmyrice` on Windows and macOS, and in `~/.config/pimpmyrice` on Linux whatever `XDG_CONFIG_HOME` said. On Windows and macOS this version reads the same folder, and the JSON to YAML migration converts its files on load. 0.4.3's `venv/`, `.tmp/`, `pimpmyrice.log` and `remote_repos/` stay in the folder, unused. `test_reads_a_0_4_3_config_in_place` runs `pimp info` on files 0.4.3 wrote (`tests/legacy_0_4_3/`).

On Linux with another `XDG_CONFIG_HOME`, `create_config_dirs` warns with both paths while `~/.config/pimpmyrice` exists and `$XDG_CONFIG_HOME/pimpmyrice` doesn't. It moves nothing, since that folder is often a link into a dotfiles repository. The warning shows once: the same call creates the new folder.

### Dict migrations

Each `migrate_*_dict` returns the converted dict, or `None` when the data is already current. The loader saves the result over the file and continues with it.

| Function | Called from | Converts |
| --- | --- | --- |
| `migrate_theme_dict` | `theme_store.read_theme` | `$var` and `$a.b` references to `{{var}}` and `{{a.b}}`, leaving existing Jinja alone |
| `migrate_style_dict` | `style_files.read_styles` and `read_style` | the same references, in global styles |
| `migrate_module_dict` | `module_manifest.load_manifest` | `init`, `pre_run` and `run` to `on_events.module_install`, `before_theme_apply` and `theme_apply`; `commands` to `scripts`, wrapping a single action in a list; a `python` action's `function` to `py_file_path` and `function_name`; `wait_for` actions to `after` (`modules.md`); lowercase path variables such as `config_dir` to uppercase where Jinja's lexer reads them as names, so attributes, strings, comments and raw blocks stay |
| `migrate_module_enabled` | `module_manifest.load_manifest` | the legacy `enabled` key, read as pydantic reads a bool. A false value adds the module to `disabled_modules` and saves the config before the key leaves `module.yaml`; a true value is only removed. A read-only `module.yaml` keeps the key, logs a warning and loads. |

To change a format, add the conversion here and call it from the loader. The check runs on every load of every file, so detect the old shape exactly. `config.yaml`, `base_style.yaml` and palettes have no dict migration yet.

## Locks

`Lock(path)` takes an exclusive OS advisory lock on the file (`flock`, `msvcrt` on Windows), writes the current PID into it and holds it for a `with` block. It retries for 0.2 s, then raises with the holder's PID. The OS releases the lock when the holder dies, however it dies. `Lock` opens the file with `O_NOFOLLOW`, so it refuses a symlink where that flag exists; on Windows there is no such flag and the check does nothing. It never deletes the file. A forked child closes its copy, so it does not keep the lock alive.

`is_locked(path) -> (locked, pid)` probes that lock, so a stale, garbled or reused PID never counts as locked. `core.pid` guards `run_modules`; in the daemon the queue already runs one command at a time. `server.pid` belongs to the daemon, and a daemon from another install, such as the separate `pimp-daemon` of earlier versions, holds the same lock: `pimp daemon stop` stops it too.

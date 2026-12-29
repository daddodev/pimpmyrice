# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).


## [0.5.0] - Unreleased

### Added

- Tab completion in bash, zsh and fish for every command and option, and for theme names, the modes of the theme typed before, modules (`module enable` offers disabled ones, `module disable` enabled ones), module scripts, styles, palettes, tags and image files. zsh and fish mark the current theme and mode. New themes and modules complete right away
- `pimp completions print SHELL` prints a completion script. `pimp completions install [SHELL]` writes it where the shell loads it, edits no rc file, prints the line to add when the shell needs one, and removes the `_pimp` script older versions wrote to the oh-my-zsh cache. The Nix flake and the AUR packages install the scripts
- Help with descriptions and examples on every command and command group (`pimp theme set --help`), and a "did you mean" suggestion for a mistyped command, theme, module, mode, style, palette or script
- `--json` on every command prints its result as JSON on stdout, `null` for a command without one, and `{"error": {"message": ...}}` when it fails or logs an error, with a `result` key when it got that far, such as the report of an apply in which modules failed
- `pimp theme show [THEME] [MODE]` shows a theme's wallpaper, palette with hex values, tags, modes and styles. The wallpaper uses the kitty graphics protocol (kitty, Ghostty), sixel (foot, WezTerm) or half blocks, and `--no-image` turns it off
- `pimp daemon start|stop|restart|status`. `start` runs the daemon in the terminal, and `--detach` runs it in the background. `restart` stops it and starts it the same way, with `config.yaml` read again. When the `pimpmyrice.service` systemd user unit is enabled or running, `start`, `restart` and `stop` go through `systemctl --user`, and the unit's own `pimp daemon start` runs the daemon
- `pimp daemon enable` starts the daemon at login, and now, for installs without a packaged unit. On Linux it writes the systemd user unit `~/.config/systemd/user/pimpmyrice.service` with the path of the running `pimp` and enables it. A packaged unit stays with `systemctl`. On Windows it adds the `PimpMyRice` value to the current user's Run key, which starts the daemon through `pythonw.exe`, without a console window. `pimp daemon disable` removes the entry and stops the daemon. `pimp daemon status`, `pimp info` and their `--json` gain `login`
- `pimp daemon enable` on macOS writes the LaunchAgent `~/Library/LaunchAgents/com.pimpmyrice.daemon.plist`, which runs the `pimp` that wrote it with the shell's PATH, restarts the daemon when it crashes, and leaves it stopped after `pimp daemon stop` or once `pimp` is removed. `start` and `restart` go through `launchctl kickstart`, and `disable` unloads the agent and removes the file
- The tray's "Open GUI" runs the app whose path the app wrote to `gui_path` in the cache directory, before it looks for `pimp-tauri` on PATH. The item is greyed out while it finds neither
- `daemon:` in `config.yaml` sets the daemon's `host`, `port` and `tray` (defaults `127.0.0.1`, `5123`, `true`). `--host`, `--port` and `--no-tray` override it for one run. pimp does not write the section into your file
- `pimp daemon pair` prints a `pimpmyrice://pair?url=...&token=...` link and its QR code, which pair the app on a phone with the daemon. It fails while the daemon listens only on `127.0.0.1` and says to set `host: 0.0.0.0` under `daemon:`. `--url` sets the address the phone uses, and `--reset` replaces the token, which unpairs every device, and restarts the daemon
- The daemon warns at startup when neither `DISPLAY` nor `WAYLAND_DISPLAY` is set, since module commands run in its environment
- The AUR, COPR, PPA and Nix packages ship the systemd user unit `pimpmyrice.service`, which runs the daemon with the graphical session. The AUR, COPR and PPA packages enable it for every user, and `systemctl --user mask pimpmyrice.service` turns it off for one. On NixOS, add the package to `systemd.packages` and set `systemd.user.services.pimpmyrice.wantedBy` and `enableDefaultPath = false`. Module commands run in the unit's environment, so the session has to export its variables to systemd, as `dbus-update-activation-environment --systemd --all` and UWSM do. A stop or restart of the unit leaves running the programs that modules started, such as a bar
- `daemon` and `tui` extras: `pip install "pimpmyrice[daemon]"`
- `theme delete` and `module delete` ask first in a terminal. `--yes` skips the question, and without a terminal they need it
- `pimp info` shows the current theme and mode, a palette strip, theme and module counts, the core version, the daemon's state and the config folder
- `module enable` and `module disable` CLI commands
- `pimp theme set THEME [MODE]` takes the mode as a positional argument
- `append` module action, which appends text to an existing file
- `python` module actions can call non-async functions
- Wallpapers take a `focus` point to keep in view when cropping, with `x` and `y` in `%` of the image or `px` of the original file (default `50%`)
- Style keywords named `wallpaper_*` that hold a wallpaper object (for example `wallpaper_portrait`) reach modules as wallpapers, with paths relative to the theme directory
- `TEMP_DOWNLOADS_DIR` and `THUMBNAILS_DIR` config paths
- `python_dependencies:` in `module.yaml` lists the Python packages a module's `python` actions import, such as `httpx>=0.27`. pimp installs them with uv into its cache directory before the module runs, keeping the versions of the packages pimp itself uses, so they work with the Nix package, pipx and distro packages alike. A failed install fails only the modules that list packages. `uv` is a new dependency of the PyPI and AUR packages and a recommended one of the Fedora and Ubuntu packages
- `after:` in `module.yaml` orders modules: a module starts a stage once the modules it lists have finished that same stage, never waiting for a later one. Stages 1 and 3 follow that order, ties broken by name, and a cycle fails the apply before any module runs
- Style values can use full Jinja logic (`{% if %}`, loops, filters), and a value can reference another value that is itself an expression
- `#rgb` and `#rgba` shorthand colors
- The default base style sets `style` and `weight` for `font.normal` and `font.mono`, which the starter templates read
- Commands for the app on the daemon's `/v1/command`: `theme get`, `module get`, `config get` and `base style get` return themes, modules, the config and the base style. `base style set` saves the base style and applies the current theme, and `theme style set` saves a theme's style and applies it when it is the current theme
- More app commands. `theme dict` returns the theme_dict of a theme in one mode as JSON, with colors as hex strings. `filters get` and `filters set` read and replace the saved theme filters in `theme_filters.yaml` in the config folder, which every client of the daemon shares. The daemon sends `theme_filters_changed` when they change, and its watcher reloads the file without applying anything
- App commands for its theme editor. `theme file` returns a theme's theme.yaml content and mtime. `theme update` saves such content in one command, renames the theme and applies it when asked, and refuses an edit that started before the theme last changed. `theme preview` applies unsaved content to the modules without saving it or changing the current theme, and the daemon reports it as `previewed`, not `applied`. A newer preview replaces one that waits, and so does a full apply or `refresh`. `palette generate` runs every palette generator on a theme's wallpaper, `palette adjust` shifts every color of a palette in hue, saturation, lightness and contrast, and `schema get` returns the JSON Schema of theme.yaml or of a style
- `theme share` packs a theme's theme.yaml and wallpapers, with the files of the global styles and palettes it links, into a .zip laid out as the config folder. `theme export zip` packs what `theme export` writes. The app downloads either from `GET /v1/archives/{id}`, a new route, for an hour
- The app can show an upload from `GET /v1/uploads/{id}`, a new route, and name it as `upload:<id>` in the wallpapers of `theme update`, `theme preview` and a `theme dict` draft, and in `palette generate`'s new `image`, which reads another image than the wallpaper. A theme made from an upload names its image `wallpaper.<ext>`
- `pimp module list --json` gives each module's `scripts` and `last_run`: how the module ended its last run, in an apply, a preview or an install, or null before that, kept in `last_runs.json` in the cache folder. App commands without a `pimp` subcommand: `module official` lists the modules of the pimpmyrice-modules GitHub organization with their descriptions and OSes, `module update` pulls a module cloned from git and applies the current theme to it, and `module file` returns a module's module.yaml and templates. `GET /v1/activity`, a new route, returns the last 100 commands the daemon ran, previews left out, with the errors each logged and what each acted on, kept in `activity.json` in the cache folder
- `theme import`, an app command, adds the theme of a share file under a free name, with the global styles and palettes it links. A global whose name is taken by a file with other content comes in as `<name>_2`, and the theme links that; an identical one is reused. A share file whose YAML uses aliases is refused. `POST /v1/uploads` takes the share file as `application/zip`
- `pimp style get|set|delete` and `pimp palette get|set|delete` manage the global styles and palettes. `get NAME` prints one as YAML. `set NAME FILE` writes one from a YAML or JSON file, or from stdin with `-`, and applies the current theme when it links it. A palette must have every color. `delete NAME` refuses a global that a theme links, and names the themes. It asks first in a terminal, and needs `--yes` without one
- `pimp style get-base` and `set-base`, `pimp theme get` and `replace` (the daemon's `theme file` and `theme update`), and `pimp filters get` and `set` print the base style, a theme's theme.yaml content and the saved theme filters as YAML, and replace them from a file or stdin. `theme replace --apply` applies the theme once saved
- A `pimp` command that replaces a whole file, such as `style set` with the name of a style that exists, asks first in a terminal, and needs `--yes` without one. On `/v1/command`, `style set` and `palette set` take `replace`, true by default, and refuse to write over a file when it is false
- `--palette` and `--style` last: `config.yaml` remembers the global palette and styles an apply of a theme used, and `refresh`, `mode set`, `mode toggle` and the watcher's applies of the current theme keep them until the next `theme set` or `random`. A save and apply of the current theme and a preview of it keep them too. A remembered global that is gone is dropped with a warning at the next apply. `info`, the tray and the app's colors show the remembered palette
- `style delete` and `palette delete` take `--unlink`, which first gives each theme that links the global a copy of it: the palette's colors, or the style's keys under the theme's own. A theme the copy would change, as when the style resets a key to null that the theme sets again, refuses the unlink
- `theme dict` resolves unsaved content for the app's editors: a theme's theme.yaml content, a base style, and global styles that replace the saved ones and merge last
- `theme file` returns theme.yaml's text when it reads as the content, and `theme update` takes typed text, which it writes in place of its own dump when it reads as the saved content, so comments typed in the app stay
- `schemas/api-v1.json`, the JSON Schema of the daemon's `/v1` API: the command request, the events of both streams and the other response bodies. Clients can generate their types from it
- The daemon checks a token on every request. It makes one on its first start in `pimpmyrice/daemon_token` in the cache directory, readable only by your user, and `pimp` sends it
- The daemon runs commands that change something one at a time, whoever sends them, and reads at once. A newer `theme set` or `random` replaces one that waits, and a `refresh` that arrives while an apply waits is dropped; `pimp` exits 1 for either, with the reason. `pimp` says what a command waits for
- The daemon's file watcher also reloads global styles, palettes, palette generators and `config.yaml`. A style or palette the current theme names with `from_global` applies it again; `config.yaml` never applies anything
- `ThemeManager`, `ModuleManager` and `ConfigFile` take a change sink and report each theme, module, style, palette and config change and each apply to it. `ThemeManager.reload_theme`, `reload_base_style`, `reload_style`, `reload_palette` and `ModuleManager.reload_module` read a file again and report only when it differs from memory
- A Windows installer, `pimpmyrice-<version>-windows-x86_64-setup.exe`, installs `pimp.exe` for the current user in `%LOCALAPPDATA%\Programs\pimpmyrice` without admin and adds that folder to the user `Path`. On a fresh install, a checkbox runs `pimp daemon enable`. An upgrade keeps whether the daemon starts at login. Uninstalling it runs `pimp daemon disable`, removes the `Path` entry and deletes the Python that the executable unpacked. It is unsigned
- The Nix flake has packages for aarch64-linux and aarch64-darwin
- A macOS installer, `pimpmyrice-<version>-macos-arm64.pkg`, puts the `pimp` executable in `/usr/local/bin` and runs `pimp daemon enable` for the user at the screen, a choice in its Customize pane that is on by default. It is unsigned and needs an admin password. To remove it, run `pimp daemon disable`, `sudo rm /usr/local/bin/pimp` and `sudo pkgutil --forget com.pimpmyrice.pimp`

### Changed

- `pimp` parses its arguments with cyclopts instead of docopt. Command names and positional arguments stay the same, with these changes to scripts and keybinds:
  - Comma-separated lists are repeatable flags with one value each: `--tags a,b` becomes `--tag a --tag b`, and likewise `--exclude-tags` becomes `--exclude-tag`, `--modules` becomes `--module`, `--exclude-modules` becomes `--exclude-module`, and `--style a,b` becomes `--style a --style b`
  - `pimp rewrite themes|modules` is removed. `pimp theme rewrite` and `pimp module rewrite` take its `--name` filter
  - `pimp gen IMAGE... --apply` applies the last generated theme once, instead of each theme in turn, and still applies it when a later image fails
- Results go to stdout and logs to stderr. In a terminal, lists print as tables. Piped, `theme list` and the other name lists print one name per line, and `module list` prints tab-separated name, status and origin
- Applying a theme shows a live list of modules with their status and time, which collapses into one summary line with the module count, the total time and the failed modules, followed by their errors. `-v` keeps the list, with each module's log lines under it. The per-module "done in" lines are gone
- Exit status 1 means the command failed and 2 a usage error. While a command runs, anything its modules print goes to stderr. `edit` refuses to start without a terminal
- `pimp` no longer writes a zsh completion file on every start. If you do not run `pimp completions install`, delete `~/.cache/oh-my-zsh/completions/_pimp`, which shadows the new script
- The daemon ships in core and starts with `pimp daemon start`; the `pimp-daemon` package and command are gone. It writes its address to `server.json` next to its lock, and `pimp` connects to whatever host and port it listens on. It listens on port 5123 by default instead of 5000, which AirPlay Receiver takes on macOS. A daemon of another core version refuses `pimp`'s commands, so `pimp` restarts it when it is idle and sends the command again. A busy one is left running, and the command fails with a note to retry once it is done
- The daemon's API is `POST /v1/command`, which takes a command model and streams JSON lines, `GET /v1/events` (server-sent events with every change and command, replayed after a reconnect), `GET /v1/themes/{name}/wallpaper`, `POST /v1/uploads` for images sent to `gen` as `upload:<id>`, and `GET /v1/hello`. `/v1/cli_command`, the other routes and the websocket are gone, so the app needs its next release. An unknown `/vN` path answers 404 with the API versions the daemon serves
- The `daemon` extra installs starlette, uvicorn and watchfiles instead of fastapi, `uvicorn[standard]` and watchdog, and segno for the QR code of `pimp daemon pair`
- The daemon's tray uses traykit instead of pystray. On Linux it is a StatusNotifierItem on D-Bus, so it needs no GTK or AppIndicator libraries and shows on Wayland bars such as waybar and quickshell. It appears when the bar starts after the daemon and comes back when the bar restarts. macOS gets the tray too. Bars that only speak XEmbed, such as i3bar and polybar, need snixembed. The PPA and COPR packages bundle traykit and dbus-fast, and the AUR package depends on `python-traykit`
- pimpmyrice needs pydantic 2.12 or newer
- pimpmyrice needs Python 3.12 or newer. On a distribution with an older Python, install it with `uv tool install pimpmyrice`
- The COPR and PPA packages bundle cyclopts, rich-rst and textual-image, which Fedora and Ubuntu package too old or not at all, in `/usr/share/pimpmyrice/vendor`, and recommend the daemon's packages. COPR builds for Fedora 43 and 44 and the PPA for Ubuntu 26.04
- Importing `pimpmyrice` does not set up logging; `pimp` and the daemon do
- `ThemeManager.apply_theme`, `set_random_theme`, `set_mode`, `toggle_mode`, `export_theme`, the `list_*` methods and `ModuleManager.list_modules` return result models instead of logging, and `generate_theme` returns the new theme's name
- Modules list their actions under `on_events` (`module_install`, `before_theme_apply`, `theme_apply`, `after_theme_apply`, `theme_applied`, `themes_changed`) and their commands under `scripts`. `module.yaml` files that use `init`, `pre_run`, `run` or `commands` are rewritten on load
- Theme files that use `$var` references are rewritten to `{{var}}` on load
- Config files are YAML: `config.yaml`, `base_style.yaml`, `theme.yaml`, `styles/*.yaml`, `palettes/*.yaml` and `module.yaml`. pimp converts each JSON file the first time it reads it and renames the JSON to `<name>.json.bak`. A JSON file that reappears next to its migrated YAML (any `.json.bak` or `.json.bak.N` next to it counts as migrated), for example from a dotfiles manager, is ignored with a warning. A `module.json` that differs from an existing `module.yaml` is warned about and left in place. Saves keep the comments in YAML files, except when the updated file would not read back as the saved data: then pimp writes a fresh file without comments and logs a warning
- Disabled modules are listed in `config.yaml` as `disabled_modules`. On load, `enabled: false` in `module.yaml` adds the module to that list and `enabled: true` is just removed
- Modules installed or cloned into the modules directory from outside the `pimpmyrice-modules` GitHub organization start disabled, without init or apply. pimp prints the commands to review, init and enable them. `module clone --out` to another directory only clones
- `module install` and `module clone` take git sources only. To install a local folder, copy it into the modules directory and run `pimp module init NAME`
- `after:` replaces the `wait_for` action. A `wait_for` at the start of a stage moves to `after:` on load, and one that follows another action fails to load with a message
- Style expressions run in a Jinja sandbox against a plain-data copy of the theme_dict, so they cannot touch files or reach Python modules or classes. Color methods such as `adjusted()` still work. A result must be plain data (text, numbers, `None`, colors, paths, and lists, tuples or dicts of those). Expression results are capped at 100,000 items and characters per style key and 1,000,000 summed over one theme; literal values do not count. `{{ wallpaper.thumb }}` is not available in styles. Module templates and commands are not sandboxed
- A style value with several expressions, such as `"{{primary.bg}} {{secondary.bg}}"`, renders to a string, and a reference to a missing key fails the apply with an error naming the style key
- `str()` of a translucent color prints `#rrggbbaa`, so `{{ panel.bg }}` in a template keeps the alpha. Opaque colors still print `#rrggbb`. Use `.hex` to drop the alpha
- `.rgba` prints alpha from 0 to 1, as CSS expects
- Module path variables are uppercase: `HOME_DIR`, `CONFIG_DIR`, `PIMP_CONFIG_DIR`, `MODULE_DIR`, `TEMPLATES_DIR` and `FILES_DIR`. `module.yaml` files that use the lowercase names are rewritten on load. Templates and `python` files are not, so update those by hand
- The alpha of a 4-int color tuple is read as 0-255 like the other channels, so `(255, 0, 0, 128)` is half transparent
- 5- and 7-digit hex colors are refused instead of parsed into wrong colors
- Unknown keys in `module.yaml`, `on_events` and actions fail to load with an error naming the key, and every action needs an `action:` key
- `pimp` exits with status 1 when a command logs an error or raises, including errors replayed from the daemon
- When the daemon holds its lock but cannot be reached, `pimp` reports an error instead of running the command a second time locally
- `core.pid` and `server.pid` use OS advisory locks, which the OS releases when the holder dies, so a stale or reused PID no longer blocks `pimp`
- Cancelling an apply kills running shell commands with their child processes (detached commands keep running) and waits for synchronous Python actions before releasing the lock. Module commands keep the terminal, so `sudo` and `ssh` can prompt
- `theme export` runs only file actions, in every stage, and writes every file under the output directory: home paths relative to it, other paths under `_root/`. A mode name with a path separator is refused, and the wallpaper copy and README never overwrite a file a module exported
- An apply in which modules failed and none completed raises and leaves the config unchanged
- A theme without the requested mode applies its first mode with a warning, and the config keeps the requested mode for the next theme
- `pimp gen` fails when no palette generator succeeds, instead of saving a theme with no modes
- The font list for the theme schema is cached for a day instead of running `fc-list` on every command
- Downloaded wallpapers get names made of letters, digits, `.`, `_` and `-`, a `_2` suffix instead of overwriting a file, and a 30 s timeout
- Theme names avoid Windows reserved names such as `con` and never end in a dot
- Config files are written through a temporary file and a rename, and saves write through symlinks to their targets
- YAML files load with the safe loader, so a `module.yaml` cannot run Python
- `edit` runs `$EDITOR` without a shell and accepts only plain names
- `if_running` matches Nix wrappers (`.NAME-wrapped`), the executable name and argv[0]
- Cache and runtime files follow the OS conventions. On Linux the log moves to `$XDG_CACHE_HOME/pimpmyrice` and the PID files to `$XDG_RUNTIME_DIR/pimpmyrice`. On Windows the cache, the logs and the PID files go to `%LOCALAPPDATA%\pimpmyrice`; on macOS the cache and logs go to `~/Library/Caches/pimpmyrice` and the PID files to `~/Library/Application Support/pimpmyrice/run`. The config stays in `~/pimpmyrice` on Windows and macOS, where pimp reads a 0.4.3 config in place and converts it to YAML
- On Linux the config follows `XDG_CONFIG_HOME`, which 0.4.3 ignored. When `~/.config/pimpmyrice` exists and `$XDG_CONFIG_HOME/pimpmyrice` doesn't, pimp warns with both paths and moves nothing
- Colors in styles are parsed and validated as `Color`
- Theme names can be up to 30 characters, up from 20
- A module that fails or is skipped in one stage does not run its later stages
- Event publishing moved from core to the daemon; `pimpmyrice.events` is removed
- Development and release builds use `uv`; the release workflow takes its notes from this file
- The release's executables are PyApp builds for Linux x86_64 and aarch64, Windows x86_64 and macOS arm64, instead of PyInstaller builds. Each holds Python 3.12, pimpmyrice with the daemon extra and the dependency versions CI tests, so the first run needs no network, and the daemon and modules' `python_dependencies` work. Linux and macOS get a `.tar.gz` with the `pimp` executable. Module commands run without the executable's Python on `PATH`. The macOS `.dmg` is gone for now
- Wallpapers in the daemon's theme JSON have no `thumb` field, so listing 1000 themes no longer writes up to 1000 thumbnails in one request. Module templates can still read `wallpaper.thumb`
- `ThemeManager.save_base_style` applies the current theme
- `tags add` and `tags remove` save each theme once, and leave a theme whose tags do not change as it is

### Fixed

- A theme.yaml with a `name` or `path` key failed to load. Those keys and `last_modified` are ignored, since the folder gives them, and the theme schema no longer lists `last_modified`
- The `.bkp` copy that `module init` makes of a config file keeps the file's permissions, so a private file no longer gets a world-readable backup
- A mode whose `wallpaper` is `null` uses the theme's wallpaper, as a mode without the key does, instead of failing to load
- The error for an invalid theme names the value's key, such as `modes.dark.palette.term.color3`, and for a full palette no longer asks for the `from_global` of a linked one
- The daemon exits with status 0 on SIGTERM. It used to end by the signal after shutting down, and skipped removing `server.json`
- `pimp theme rewrite` and `pimp module rewrite` did nothing
- The daemon applied a theme again when it saved that theme's file itself, as `pimp tags add` on the current theme does. Its watcher now compares each file with memory
- Two applies sent to the daemon at once no longer fail with "another instance is applying a theme!": the second waits
- Saving a theme wrote its `tags` in a random order, so saving it again could change `theme.yaml`. Tags are now written sorted
- Generating a palette from a very thin image, such as one 1000×1 pixels, failed: reading its colors resized the short side to 0 pixels
- The config keeps the current theme when that theme is renamed, and drops it when that theme is deleted
- Migration of dotted references such as `$primary.bg` and of strings that mix `$var` with Jinja
- Migration of `commands` that hold a list of actions
- Merging a style dict over a keyword that holds a non-dict value no longer crashes
- `pimp theme gen`, `pimp theme regen` and `pimp mode list` logged "not implemented"
- `pimp theme rewrite`, `theme regen` and `module rewrite` with names acted on every item; they act on the named ones, and an unknown name is an error
- Log records from the daemon that arrived split across chunks, or joined in one, were lost
- `--out` was forwarded to the daemon as a relative path
- The wheel installed a second, unused copy of the assets in `<prefix>/pimpmyrice/assets`, which failed the `.rpm` build
- The Nix package showed no tray icon on Wayland, because its `pimp` wrapper set no `GI_TYPELIB_PATH` for Gtk and AyatanaAppIndicator3
- `pimp module install` in the Nix package failed on systems without git. The package brings its own git, and a git on `PATH` comes first
- `module init` overwrote an existing `.bkp` copy of the original config
- `module enable`, `disable`, `rewrite` and `create` saved default values, and could save a module skipped for its `os` list as disabled
- Installing a module without apply actions reported "no modules to run!"
- A base style without a dict under `modules_styles` made every module fail
- Python actions could not read or set `theme_dict.wallpaper` in every stage
- A failed clone left temporary and partial directories behind
- Removing `wait_for` fixes its bugs: it stopped waiting when the other module finished stage 2 even with stage 3 work left, waited out its timeout for modules without stage 2 work, and crashed on an unknown module name
- Colors in theme and mode styles were not parsed as colors
- Saving a theme dropped the alpha of translucent colors. Alpha is saved with 8 bits, so a value that rounds to 255 saves as opaque
- `adjusted()` with no arguments changed the color, and HSV math truncated to integers
- Palette generation computed k-means distances in integers, so dark pixels landed in light clusters
- Importing a wallpaper reused a file in the theme folder with the same name but different contents
- Renaming a theme checks its wallpapers before moving the folder, and a failed rename leaves the loaded theme unchanged. A failure after the move still leaves the folder renamed
- Added or removed tags showed up only after a restart
- Theme names could be empty, `.` or `..`, or pass 30 characters with a collision suffix
- The theme_dict gained a `from_global` key, and styles merged twice
- Thumbnails could land outside the cache folder, did not follow a renamed theme, stayed after the theme was deleted, and kept the old image when a wallpaper changed
- One failing schema or completion step skipped the others
- `theme export` failed when the output folder did not exist before the wallpaper was copied
- The release workflow ranked `0.5.0rc1` above `0.5.0` and treated a failed PyPI or AUR lookup as nothing published
- A `python` action could see another module's `module_dir`, `templates_dir` and `files_dir`, left in the theme_dict by a stage 1 module, and saw its own only after a `shell` or `file` action. Every `python` action now finds its own module's path variables in the theme_dict while it runs, and they leave the theme_dict when it returns
- A `detached: true` shell command on Windows lost the backslashes in its paths, because pimp split it by POSIX rules. Windows now gets the command line whole
- On Windows, every module shell command run by the daemon opened a console window, because the daemon has no console. Module commands now start with `CREATE_NO_WINDOW`
- `pimp module install` failed on Windows accounts without Developer Mode, because init could not create the `<target>.j2` symlink. Init now logs a warning and goes on. A failed `link` action still fails, and on Windows both messages name Developer Mode
- `pimp module delete` failed on Windows for a module cloned with git: git marks its object files read-only, and Windows refused to delete them
- On Windows, `pimp daemon stop` and the tray's "Stop server" ended the daemon with TerminateProcess, which left the module commands of a running apply behind. Both now ask the daemon to stop through `POST /v1/shutdown`, a new route that needs the token, and `pimp daemon stop` terminates it only when it is still running 10 s later

## [0.4.3] - 2025-08-15

### Added

- Added `copr_publish` to release workflow for Fedora COPR repository
- Added `workflow_dispatch` trigger to release actions

### Changed

- Refactored `Color` class with improved parsing and new `_parse_rgb_tuple` method
- Changed `utils.Timer.elapsed` to a property
- Enhanced `FileAction` to allow Jinja2 imports from file system
- Moved GitHub Actions from `test.yaml` to `push.yaml` with separate job steps

### Fixed

- Fixed CLI minor issues

## [0.4.2] - 2025-08-02

### Added

- Added `.rpm` packages to GitHub releases for Fedora/RHEL support
- Added `ppa_publish.sh` script for Ubuntu PPA automation
- Added PyInstaller spec for building standalone binaries
- Added Windows installer (Inno Setup) to release workflow
- Added `module install` CLI command
- Added `--out` option to `module clone` command

### Changed

- Refactored `module init` command
- Enhanced template variable parsing with `PIMP_CONFIG_DIR` in context
- Refactored theme management to support asynchronous theme deletion
- Added event publishing on theme changes and base style saves
- Changed logger usage instead of print for help messages
- Re-added OS check on module initialization

### Fixed

- Fixed Ubuntu PPA upload issues
- Fixed PPA upload issues in GitHub Actions
- Fixed various GitHub Actions workflow issues

## [0.4.0] - 2025-04-15

### Added

- Migrated from `setup.py` to `pyproject.toml` for modern Python packaging
- Added `flake.nix` for Nix development environment
- Added AUR (Arch User Repository) publish to release workflow
- Added `.deb` packages to GitHub releases
- Added PPA publish to release workflow
- Added `pylsp` (Python LSP) to dev dependencies
- Added thumbnail generation using Pillow
- Added `@cache` decorator to `extract_colors` for performance
- Added `returncode` to `run_shell_command` output
- Added `create module` CLI command
- Added type annotations throughout codebase

### Changed

- Refactored palette generation algorithm
- Refactored `Color` class: added `.adjust` method, removed `.alt` and `.maxsat`
- Changed style JSON template syntax from `$var` to Jinja2 `{{var}}` format
- Refactored logging system with improved error handling
- Removed `Result` type in favor of direct error handling
- Moved default base style to `assets/default_base_style.json`
- Switched from scikit-learn & OpenCV to numpy & Pillow for color extraction
- Switched from pylint and black to ruff for linting and formatting
- Moved non-essential palette keywords to style configuration
- Updated dependencies in PKGBUILD

### Fixed

- Fixed mypy type checking errors
- Fixed color generation issues
- Fixed release workflow configuration
- Fixed false pylint errors
- Fixed file permissions (set to 644)
- Fixed various import and formatting issues

### Removed

- Removed `colour` dependency
- Removed unused imports and arguments
- Removed pydantic-extra-types dependency

## [0.3.2] - 2024-12-14

### Added

- Added Discord link to README
- Added installed fonts to editor hints and schema
- Added cursor to default keywords

### Changed

- Changed font keywords structure

### Fixed

- Fixed cloning module from local path

## [0.3.1] - 2024-12-09

### Added

- Added AUR install instructions to README
- Added error message if server package not found
- Added `__version__` attribute to package

### Changed

- Refactored for Python 3.10 compatibility
- Removed `infi.docopt_completion` dependency (to be refactored)

### Fixed

- Fixed various minor issues

## [0.3.0] - 2024-12-06

### Added

- Added basic theme export functionality (WIP)

### Changed

- Changed config directory on Linux to `~/.config/pimpmyrice` (via `PIMP_CONFIG_DIR`)
- Updated zsh suggestions

## [0.2.2] - 2024-12-06

### Changed

- Updated zsh shell suggestions
- Changed required Python version to 3.10

## [0.2.1] - 2024-12-04

### Fixed

- Fixed CLI generation issues
- Fixed video embed in README

## [0.2.0] - 2024-12-04

### Added

- Added `WaitForAction` for conditional delays
- Added `ShellAction.detached` for background process execution
- Added CLI commands for adding/removing theme tags (`pimp theme add-tags/remove-tags`)
- Added zsh shell completions with suggestions for `THEME`, `MODULE`, and `--tags`
- Added isort to GitHub workflow with black profile
- Added mypy and black to test action
- Added `py.typed` marker for PEP 561 compliance
- Added module reinitialization CLI command (`pimp module reinit`)
- Added theme export functionality (initial)

### Changed

- Moved `mypy.ini` and `pytest.ini` to `pyproject.toml`
- Changed `--include-modules` flag to `--modules`
- Changed `--include-tags` flag to `--tags` / `-t`
- Refactored `IfRunningAction` to have `should_be_running` default to `true`
- Refactored `clone module` command to accept list of modules
- Refactored theme and module parsing with Pydantic models
- Changed to always use long hex format for colors
- Updated GitHub Actions versions
- Changed config file path structure
- Changed CLI entrypoint from "rice" back to "pimp"

### Fixed

- Fixed `Result` missing name after `__add__` operation
- Fixed shell file autocomplete
- Fixed color generation issues
- Fixed circular import in CLI
- Fixed theme rewrite functionality
- Fixed JSON encoding errors on Windows paths
- Fixed module OS parsing
- Fixed git clone on Windows

### Removed

- Removed empty or default values from theme.json dump
- Removed infi.docopt_completion print statements
- Removed `Style` class (refactored)
- Removed `albums` feature
- Removed old `demo.gif`

## [0.1.0] - 2024-11-16

### Added

- Initial stable release with core functionality
- Added theme management system with modes (dark/light)
- Added module system with action pipelines
- Added CLI with docopt argument parsing
- Added zsh shell completions
- Added file watchers for themes and modules
- Added websocket server support (moved to separate package)
- Added `--print-theme-dict` CLI option
- Added tags support for theme categorization
- Added server stop/reload commands
- Added GitHub workflow for CI/CD

### Changed

- Changed config directory structure
- Changed template file extension from `.base` to `.j2`
- Changed template directory from "files" to "templates"
- Refactored `IfAction` logic
- Changed `FileAction` template to string with variable parsing

### Fixed

- Fixed module command execution
- Fixed `Style` dump functionality
- Fixed JSON decoding errors on Windows
- Fixed various minor bugs

### Removed

- Removed unused `global_style`
- Removed PKGBUILD (moved to separate repo)

## [0.0.1] - 2024-11-16

### Added

- First public commit
- Initial project structure and core files
- Basic theme management functionality
- Module execution system
- CLI interface
- Initial documentation and README

[0.5.0]: https://github.com/daddodev/pimpmyrice/compare/0.4.3...0.5.0
[0.4.3]: https://github.com/daddodev/pimpmyrice/compare/0.4.2...0.4.3
[0.4.2]: https://github.com/daddodev/pimpmyrice/compare/0.4.1...0.4.2
[0.4.1]: https://github.com/daddodev/pimpmyrice/compare/0.4.0...0.4.1
[0.4.0]: https://github.com/daddodev/pimpmyrice/compare/0.3.2...0.4.0
[0.3.2]: https://github.com/daddodev/pimpmyrice/compare/0.3.1...0.3.2
[0.3.1]: https://github.com/daddodev/pimpmyrice/compare/0.3.0...0.3.1
[0.3.0]: https://github.com/daddodev/pimpmyrice/compare/0.2.2...0.3.0
[0.2.2]: https://github.com/daddodev/pimpmyrice/compare/0.2.1...0.2.2
[0.2.1]: https://github.com/daddodev/pimpmyrice/compare/0.2.0...0.2.1
[0.2.0]: https://github.com/daddodev/pimpmyrice/compare/0.1.0...0.2.0
[0.1.0]: https://github.com/daddodev/pimpmyrice/compare/0.0.1...0.1.0
[0.0.1]: https://github.com/daddodev/pimpmyrice/releases/tag/0.0.1

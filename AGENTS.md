# pimpmyrice core

This repository is `pimpmyrice` on PyPI, the `pimp` CLI and the library behind it. A theme holds a wallpaper, styles, tags and modes, and each mode has a palette. Applying a theme merges the palette and the styles into one dict, the theme_dict, and hands it to every enabled module. Modules render app configs from Jinja templates and run commands.

## How a command runs

1. `__main__.py` calls `cli()` in `cli.py`, which parses the docopt usage in `doc.py`.
2. `edit` runs locally without a `ThemeManager`. For any other command, if a live daemon holds the `server.pid` lock, `cli()` posts the parsed args to it and replays the log records it streams back. The daemon runs them through `args.process_args` with the core code it imported at startup.
3. Otherwise `cli()` builds a `ThemeManager` (`theme.py`) and calls `process_args` itself.
4. Applying a theme calls `gen_theme_dict` (`theme_utils.py`), then `ModuleManager.run_modules` (`module.py`), which hands the modules to `run_stages` (`module_utils.py`) to run their actions.

`ThemeManager` loads every theme, style, palette and module in its constructor. The daemon (`pimp_daemon`) keeps one alive for its whole run and calls its methods directly. Its file watcher reloads the base style, a theme or a module when its file changes; global styles, palettes and palette generators stay as loaded until the daemon restarts. Change files through `ThemeManager` and `ModuleManager` methods, which update memory and disk together.

## Specifics

Read the file for an area before changing it:

- `agents_docs/themes.md`: `theme.yaml`, styles, style expressions and their sandbox, the theme_dict pipeline, applying, saving and renaming themes.
- `agents_docs/colors.md`: the `Color` class, palettes, palette generators and color extraction.
- `agents_docs/modules.md`: `module.yaml`, `after:` and the three apply stages, actions, install, init, scripts and export.
- `agents_docs/cli.md`: adding or changing a command, docopt routing, daemon forwarding, `edit`, completions.
- `agents_docs/config.md`: config, cache and runtime paths, `config.yaml`, YAML reading and saving, the JSON to YAML migration and other migrations, JSON schemas, locks.
- `agents_docs/release.md`: version bumps, the changelog and the release workflow.

## Contracts

Users' config files, module repositories and the daemon depend on these:

- the CLI usage in `doc.py`
- the file formats: `config.yaml`, `base_style.yaml`, `theme.yaml`, styles, palettes, `module.yaml`
- the theme_dict keys, and the `Color` methods and properties that styles and templates call
- every `pimpmyrice` name the daemon imports, `ThemeManager` and `ModuleManager` methods included. In the workspace, list them with `grep -rn 'pimpmyrice\.\|tm\.' ../pimp_daemon/src`.

When you change a contract:

- Convert old files with a one-way migration on load (`agents_docs/config.md`), so the models describe only the new shape.
- Add a line to the Added, Changed or Fixed list of the top `CHANGELOG.md` section, the one whose heading says `Unreleased`.
- In the workspace, update the user docs in `../pimp_website/content/docs`.

## Conventions

- Report to the user through `log = logging.getLogger(__name__)`. When the daemon runs a command, it streams log records back to `pimp`, and `print` output stays in the daemon.
- Fail by raising `Exception` with a short lowercase message. `cli()` logs `str(e)` as the error line, and `-v` adds the traceback. `pimp` exits with status 1 when a command logs an error or raises.
- Write config files with `save_yaml` or `write_atomic` from `files.py`, never with `open(..., "w")` (`agents_docs/config.md`).

## Checks

`nix develop`, from the repository root, runs `uv sync --dev` and activates `.venv`. Its shell hook exits unless `.git` is a directory, so in a linked git worktree, where `.git` is a file, run `uv sync --dev` once and prefix commands with `uv run`. These are the local equivalents of the CI jobs in `.github/workflows/push.yaml`, which add `--diff` to the ruff format and isort checks and `--junitxml` to pytest:

```sh
uv run ruff check src/pimpmyrice tests
uv run ruff format --check src/pimpmyrice tests
uv run isort --check src/pimpmyrice tests
uv run mypy src/pimpmyrice tests
uv run pytest
```

- mypy runs in strict mode.
- Run pytest from the repository root. `tests/conftest.py` sets `PIMP_TESTING` and points every config, cache and runtime path into `tests/files` before any `pimpmyrice` import, and stops the session if a path lands outside it. Leave that setup in `conftest.py`; a test file that imports `pimpmyrice` relies on it.
- `test_install_module` in `tests/test_theme.py` clones `alacritty` from GitHub, so pytest needs network. `conftest.py` deletes `tests/files` when a session starts, without following symlinks, and `test_theme.py` deletes it when the session ends; after running other test files alone, delete it yourself.

## Running pimp by hand

Run `pimp` in the test home, from the repository root:

```sh
PIMP_TESTING=1 uv run pimp info
rm -rf tests/files    # when done
```

- `PIMP_TESTING` puts the home directory at `./tests/files` and pimp's own config, cache and runtime directories under it, on every OS. It ignores `XDG_*`, `APPDATA` and `LOCALAPPDATA`. The runtime directory moves too, so `pimp` does not see the user's daemon and runs the command itself.
- In module paths, only a leading bare `~` or `~/` expands to the test home. `~user`, absolute targets in `file` actions, shell commands and `python` actions still read and write real paths and reach the real desktop: compositor reloads, wallpaper setters, `pkill`.
- Never apply a real module in the test home. Test module behaviour with a module written for the test, whose actions stay inside `tests/files`. `test_install_module` is the one exception: it clones `alacritty` and runs only its init, which links a template under `{{config_dir}}`.

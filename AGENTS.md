# pimpmyrice core

This repository is `pimpmyrice` on PyPI, the `pimp` CLI and the library behind it. A theme holds a wallpaper, styles, tags and modes, and each mode has a palette. Applying a theme merges the palette and the styles into one dict, the theme_dict, and hands it to every enabled module. Modules render app configs from Jinja templates and run commands.

## How a command runs

1. `__main__.py` calls `main()` in `cli/app.py`, a cyclopts app that turns argv into a command model from `commands.py`, or into a local action (`edit`, `daemon`, `completions`) that runs in the `pimp` process.
2. `dispatch()` (`dispatch.py`) sends the command to the daemon when a process holds the `server.pid` lock, and replays the logs and progress it streams back. The daemon runs it with the core code it imported at startup.
3. Otherwise `dispatch()` builds a `ThemeManager` (`theme.py`) and calls `execute()` (`execute.py`) itself. The daemon calls the same `execute()`.
4. Applying a theme calls `gen_theme_dict` (`theme_utils.py`), then `ModuleManager.run_modules` (`module.py`), which hands the modules to `run_stages` (`module_utils.py`) to run their actions.
5. `cli/render.py` prints the result on stdout.

`ThemeManager` loads every theme, style, palette and module in its constructor. The daemon (`daemon/`, started by `pimp daemon start`) keeps one alive for its whole run. It runs reads at once and every other command in one queue, one at a time, and its file watcher reloads a file that changed and differs from memory (`agents_docs/cli.md`). Change files through `ThemeManager` and `ModuleManager` methods, which update memory and disk together, so the watcher sees no difference.

## Specifics

Read the file for an area before changing it:

- `agents_docs/themes.md`: `theme.yaml`, styles, style expressions and their sandbox, the theme_dict pipeline, applying, saving and renaming themes.
- `agents_docs/colors.md`: the `Color` class, palettes, palette generators and color extraction.
- `agents_docs/modules.md`: `module.yaml`, `after:` and the three apply stages, actions, install, init, scripts and export.
- `agents_docs/cli.md`: adding or changing a command, results and rendering, the live apply display, the dispatcher and the event stream, the daemon and `pimp daemon`, `edit`, completions.
- `agents_docs/config.md`: config, cache and runtime paths, `config.yaml`, YAML reading and saving, the JSON to YAML migration and other migrations, JSON schemas, locks.
- `agents_docs/release.md`: version bumps, the changelog and the release workflow.

## Contracts

Users' config files, scripts, module repositories and the app depend on these:

- the commands, arguments and options of `cli/app.py`, the `--json` output (`results.py`) and the exit codes
- the file formats: `config.yaml`, `base_style.yaml`, `theme.yaml`, styles, palettes, `module.yaml`
- the theme_dict keys, and the `Color` methods and properties that styles and templates call
- the daemon's `/v1` API: its routes, the `Command` and `Result` unions and the events. The app generates its types from `schemas/api-v1.json` (`agents_docs/cli.md`).

When you change a contract:

- Convert old files with a one-way migration on load (`agents_docs/config.md`), so the models describe only the new shape.
- Write `schemas/api-v1.json` again after a change to the `/v1` API: `uv run python -m pimpmyrice.daemon.api_schema > schemas/api-v1.json`.
- Add a line to the Added, Changed or Fixed list of the top `CHANGELOG.md` section, the one whose heading says `Unreleased`.
- Update the user docs in the website repository's `content/docs`.

## Conventions

- Return what a command produces as a model from `results.py`, and report progress through `log = logging.getLogger(__name__)`, which goes to stderr. When the daemon runs a command, it streams log records back to `pimp`, and `print` output stays in the daemon.
- Fail by raising `Exception` with a short lowercase message. `pimp` logs `str(e)` as the error line, and `-v` adds the traceback. For a missing name, raise `utils.not_found(kind, name, names)`, which suggests the closest one. `pimp` exits with status 1 when a command logs an error or raises, and 2 on a usage error.
- Write config files with `save_yaml` or `write_atomic` from `files.py`, never with `open(..., "w")` (`agents_docs/config.md`).

## Checks

`nix develop`, from the repository root, runs `uv sync --dev --extra daemon` and activates `.venv`. Without Nix, run `uv sync --dev --extra daemon` once. The tests and mypy need the daemon extra. These are the local equivalents of the CI jobs in `.github/workflows/push.yaml`, which add `--diff` to the ruff format and isort checks and `--junitxml` to pytest:

```sh
uv run ruff check src/pimpmyrice tests
uv run ruff format --check src/pimpmyrice tests
uv run isort --check src/pimpmyrice tests
uv run mypy src/pimpmyrice tests
uv run pytest
```

- mypy runs in strict mode.
- The `nix` CI job runs `nix flake check`, which builds the flake's package with nixpkgs' Python packages, not uv.lock's. Run it after changing `flake.nix`, `flake.lock` or the dependencies in `pyproject.toml`. The locked nixpkgs must have every dependency, at a version that meets its bounds.
- Run pytest from the repository root. `tests/conftest.py` sets `PIMP_TESTING` and points every config, cache and runtime path into `tests/files` before any `pimpmyrice` import, and stops the session if a path lands outside it. Leave that setup in `conftest.py`; a test file that imports `pimpmyrice` relies on it.
- `test_install_module` in `tests/test_theme.py` clones `alacritty` from GitHub, so pytest needs network. `conftest.py` deletes `tests/files` when a session starts, without following symlinks, and `test_theme.py` deletes it when the session ends; after running other test files alone, delete it yourself.

## Running pimp by hand

Run `pimp` in the test home, from the repository root:

```sh
PIMP_TESTING=1 uv run pimp info
rm -rf tests/files    # when done
```

- `PIMP_TESTING` puts the home directory at `./tests/files` and pimp's own config, cache and runtime directories under it, on every OS. It ignores `XDG_*`, `APPDATA` and `LOCALAPPDATA`. The runtime directory moves too, so `pimp` does not see the user's daemon and runs the command itself.
- A test daemon, `PIMP_TESTING=1 uv run pimp daemon start --detach --port <free port> --no-tray`, has its own lock in the test home, but the user's daemon may already listen on the default port, 5123, so pass a different free port. Without `--detach` it runs in the foreground. Stop it with `pimp daemon stop` before deleting `tests/files` or running pytest, which deletes it too. Under `PIMP_TESTING` the systemd unit is `pimpmyrice-testing.service`, so `pimp daemon` never reaches the user's `pimpmyrice.service`.
- In module paths, only a leading bare `~` or `~/` expands to the test home. `~user`, absolute targets in `file` actions, shell commands and `python` actions still read and write real paths and reach the real desktop: compositor reloads, wallpaper setters, `pkill`.
- Never apply a real module in the test home. Test module behaviour with a module written for the test, whose actions stay inside `tests/files`. `test_install_module` is the one exception: it clones `alacritty` and runs only its init, which links a template under `{{CONFIG_DIR}}`.

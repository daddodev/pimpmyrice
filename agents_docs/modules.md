# Modules

Code: `module.py` (`ModuleManager`), `module_utils.py` (`Module`, `OnEvents`, actions, `run_order`, cloning), `module_manifest.py` (`has_manifest`, `load_manifest`, `save_manifest`, `hash_templates`, `create_module_dir`), `migrations/module_migrations.py`. User docs in the website repository: `content/docs/config/module.mdx` and `guides/creating-modules.mdx`. Starter modules live in the `pimpmyrice-modules` GitHub org.

## Module files

A module is a directory `modules/<name>/` with `module.yaml`, Jinja templates in `templates/` and static files in `files/`. The directory name is the module name. A `module.json` is migrated to `module.yaml` on load (`config.md`). Whether a module is enabled lives in `config.yaml` (`disabled_modules`), not here.

```yaml
os: [linux, mac]              # default: all three
after: [pywal]                # or `after: pywal`
python_dependencies:          # packages its python actions import
    - httpx>=0.27
on_events:
    module_install:
        - action: link
          origin: kitty.conf  # relative to files/
          destination: "{{CONFIG_DIR}}/kitty/kitty.conf"
    theme_apply:
        - action: if_running
          program_name: kitty
        - action: file
          target: "{{CONFIG_DIR}}/kitty/theme.conf"  # template: templates/theme.conf.j2
        - action: shell
          command: pkill -USR1 kitty
scripts:
    reload:
        - action: python
          py_file_path: reload.py
          function_name: main
```

## Loading and saving module.yaml

`module_manifest.py` owns both directions. `load_manifest(module_path, disable_module)`:

1. refuses a `module.yaml` or `module.json` that is a symlink resolving outside the module folder, because migrations write the manifest
2. migrates `module.json`, old keys, `wait_for` and lowercase path variables (`config.md`), and writes the file back
3. removes a legacy `enabled` key; a false value first adds the module to `disabled_modules` in `config.yaml`
4. builds `Module`. `Module`, `OnEvents` and every action reject unknown keys, and every action needs an `action:` key.
5. warns when the module's `os` list lacks the current OS. `Module.compatible` is then false and `run_modules` skips it; `enabled` stays as the config says.

`load_modules` logs a module that fails to load and loads the rest. `load_module` rereads `disabled_modules` from disk each time, and keeps a SHA-256 of each file in the module's `templates/` (`module_manifest.hash_templates`). `reload_module` compares the manifest and those hashes with the loaded module and reports `module_saved` only on a difference (`themes.md`, changes and reloads). `create_module`, `clone_module` into the modules folder and `rewrite_modules` report `module_saved`, and `delete_module` reports `module_deleted`.

`save_manifest(module, module_dir)`, which `rewrite_modules` and `create_module_dir` call, writes `module.yaml` from `model_dump(exclude_defaults=True)`, which drops defaults at every level. `_dump_actions` puts each action's `action` key back first, since it is a default but every action needs it. The dump is then cleaned on the top level and in `on_events`: `name`, `enabled`, an `os` list naming every OS, empty events, an empty `scripts` and other empty top-level lists and dicts go. An explicit `os: []` stays, since without it the module would load as compatible with every OS, and so does an empty action list inside `scripts`. `tests/test_module_manifest.py` saves a module that sets every field and loads it back equal; extend its `FULL` dict when you add a field to `Module`.

## Stages and `after`

| Event | Runs on | Actions |
| --- | --- | --- |
| `module_install` | `module install` (official sources), `module init`, `module create` | `link`, `append` |
| `before_theme_apply` | stage 1 of every apply, one module at a time | `shell`, `file`, `python`, `if_running` |
| `theme_apply` | stage 2, modules in parallel | the stage 1 actions |
| `after_theme_apply` | stage 3, one module at a time | the stage 1 actions |
| `theme_applied`, `themes_changed` | nothing in core runs these yet | the stage 1 actions |

`after` lists modules that must finish a stage before this module starts that stage. It sets order, not a requirement:

- Stages 1 and 3 run in `run_order`: a topological sort of the `after` lists, ties broken by module name. Each stage sorts only the modules that run in it and have not failed, so the order is the same on every machine.
- In stage 2 each module awaits the modules in its `after` list, then starts. There is no timeout.
- A listed module that is missing, disabled, skipped, incompatible or has no actions in that stage holds nothing up. One that failed lets its dependents run with a warning.
- A cycle fails the apply before any module runs, and the error names the modules in it.

`wait_for` is gone. The migration moves `wait_for` actions at the start of a stage into `after` and drops them from `theme_applied` and `themes_changed`. A `wait_for` after another action in its stage fails to load with a message to use `after`.

## run_modules and run_stages

`ModuleManager.run_modules(theme_dict, include_modules, exclude_modules, out_dir)` owns what needs the registry:

- Raises if another process holds the `core.pid` lock, and holds it until the run ends.
- Raises on an unknown name in `include_modules` or `exclude_modules`.
- Marks `SKIPPED` every module that is filtered out, disabled, incompatible or without actions in stages 1 to 3, and raises "no modules to run!" when none is left.
- Takes a snapshot of the modules to run, so a daemon that reloads a module mid-run does not change the run.
- Hands the snapshot to `run_stages`, logs one summary line and returns `dict[str, ModuleState]` for every module it started with.
- Keeps how each module it ran ended in `last_runs`, as a `ModuleRun`, which `module list` returns as `last_run`. An export leaves it alone. `ModuleManager` reads them from `<cache>/pimpmyrice/last_runs.json` when it starts and saves them after each run, so they outlast a daemon restart.

`module_utils.run_stages(modules, theme_dict, out_dir)` runs the stages for a plain dict of modules and returns their states, so tests of the stage rules need no `ModuleManager`. Each module runs a stage with `Module.run_stage(stage, theme_dict, out_dir)`.

- Stage 1 hands each module a deep copy of the theme_dict. When the module completes, its copy becomes the theme_dict for every later module and stage. A `python` action changes it by mutating its argument or by returning a nonempty `AttrDict`. Any other return value, a plain `dict` included, is dropped. Stage 1 does not layer the module's `modules_styles` entry; a stage 1 module reads `theme_dict.modules_styles.<name>` itself.
- Stages 2 and 3 give each module a copy with `modules_styles.<module name>` layered over it, when the theme_dict has that dict.
- A module's actions run in order. An exception marks the module `FAILED`, and a failed `if_running` check raises `IfCheckFailed`, which marks it `SKIPPED`. Either one stops that module's remaining actions and later stages, and the other modules carry on.
- On cancellation it kills each awaited shell command with its process tree, waits for synchronous `python` actions to return and cancels waiting stage 2 modules before `run_modules` releases the lock. A `detached: true` command is not tracked and keeps running.

`module_context_wrapper` sets the `current_module` context variable around each module, which prefixes its log lines with `[name]`.

## Actions

Every action runs as `run(ctx)`, where `ctx` is an `ActionContext`: the module name, the theme_dict (None at install and in scripts), the export directory and the arguments a `python` function gets. The path variables are `HOME_DIR`, `CONFIG_DIR`, `PIMP_CONFIG_DIR`, `MODULE_DIR`, `TEMPLATES_DIR` and `FILES_DIR`, the last three for the module that runs. `ctx.variables` is the theme_dict with the path variables on top. `shell`, `file`, `link` and `append` render their paths and text with `ctx.render` (Jinja over `ctx.variables`, then `~` expansion), and `file` templates render with `ctx.variables`. A leading bare `~` or `~/` expands to `HOME_DIR`, so it follows `PIMP_TESTING`. At install time there is no theme_dict, so only the path variables exist.

`ctx.call` runs a `python` function. During an apply it adds the path variables to the theme_dict for the call, then removes them from the theme_dict and from an `AttrDict` the function returns, and puts back any theme keys they shadowed. The theme_dict stage 1 hands on never holds them, so no module sees another module's paths.

Module templates and commands render with plain Jinja and `StrictUndefined`, outside the style sandbox (`themes.md`): a module is code the user chose to install. Values reach a shell command unquoted, so a module quotes its own, as in `swww img "{{ wallpaper.path }}"`.

Shell commands run in pimp's environment. In a PyApp executable (`PYAPP` set), `command_env` first removes what PyApp added: its Python folder, and on Windows that folder's `Scripts`, from the front of `PATH`, and `PYAPP` and `PYAPP_COMMAND_NAME`. Otherwise `python3`, `uv` and `pimp` in a command would run the executable's bundled copies.

| `action` | Fields | Behaviour |
| --- | --- | --- |
| `shell` | `command`, `detached` | Runs through the shell, in pimp's session, so `sudo` and `ssh` can prompt. A non-zero exit fails the module, and stderr logs a warning. `detached: true` starts the command without a shell, so pipes, `&&` and redirects do nothing there. On Linux and macOS `shlex.split` splits it by POSIX rules. On Windows `Popen` gets the string whole, and Windows splits it by its own rules, so backslashes in paths stay. On Windows both forms run with `CREATE_NO_WINDOW`, so a command started by the daemon, which has no console, opens no console window. |
| `file` | `target`, `template` | Renders `templates/<template>` (default `<target file name>.j2`) and writes it to `target`, creating parent directories. The Jinja loader searches the template's directory, so a template can include its siblings. An undefined variable raises. |
| `python` | `py_file_path`, `function_name` | Executes the file, relative to the module directory, on every run and calls the function with the theme_dict, which holds the path variables during the call. A sync function runs in a thread. |
| `if_running` | `program_name`, `should_be_running` | Skips the rest of the module when the check fails. Matches the psutil process name, the basename of the executable or of argv[0], and the `.NAME-wrapped` name of Nix wrappers. |
| `link` | `origin`, `destination` | Symlinks `destination` to `origin`. A relative `origin` resolves against `files/`. Fails if `destination` exists or the symlink can't be created. On Windows a symlink needs Developer Mode or administrator rights, and the error says so. |
| `append` | `target`, `content` | Appends `content` to an existing file unless the file already contains it. |

A new action subclasses `BaseAction` with `action: Literal["<name>"] = "<name>"` and `async def run(self, ctx: ActionContext)`. `save_manifest` writes `action` into module.yaml although it is a default, and `schemas.require_tags` makes it required in `module.json`: the action union picks the model by it. Set `runs_on_export = True` only if it writes its output through `ctx.output_path`. Add it to the matching union: `ModuleInitAction`, `ModuleLifecycleAction` or `ModuleScriptAction`. `execute_script` runs only `python` actions and raises on the others.

## Install, clone, init and delete

- `module install` and `module clone` take git sources only. `_resolve_source` reads an `http://`, `https://` or `git@host:path` source as a URL and a single path component as `https://github.com/pimpmyrice-modules/<name>`. Anything that looks like a local path raises, with a hint to copy the folder into `modules/` and run `pimp module init NAME`.
- `clone_from_git` runs `git clone -- URL <runtime>/<uuid>` without a shell and with `GIT_TERMINAL_PROMPT=0`, then moves the checkout to `<out_dir>/<name>`, `modules/<name>` by default. It refuses a destination that exists and removes the checkout on failure. Logs redact credentials in URLs.
- A source outside `github.com/pimpmyrice-modules` can run any command. When it is cloned into `modules/`, `clone_module` adds it to `disabled_modules` before the directory appears, `install_module` skips `execute_init` and the apply, and a warning tells the user to review it, then run `module init` and `module enable`.
- `ModuleManager.install_module` clones, then runs `execute_init` for an official module. `ThemeManager.install_module`, which the CLI calls, then applies the current theme to that module alone when it is enabled, compatible and has apply actions.
- `clone_module(source, out_dir)`, which `module clone --out` calls, only clones when `out_dir` is not `modules/`: no `disabled_modules` entry, no load, no warning, whatever the source.
- `execute_init` runs `module_install`, then prepares each `file` action in `theme_apply`. It copies an existing target to `<target>.bkp`, created private and then given the target's mode, keeping a `.bkp` that already exists, and symlinks `<target>.j2`, next to the target, to the module's template. The link only points the user at the template, since applies read it from the module, so a failed link logs a warning and init goes on. On Windows the warning names Developer Mode.
- `create_module` checks the name, saves the module as disabled, then calls `module_manifest.create_module_dir`, which refuses a taken path and writes one action of each lifecycle type and an `apply.py`, `module.yaml` last. When the folder cannot be created, the module leaves `disabled_modules` again if `create_module` added it. `create_module` then runs `execute_init`.
- `delete_module` removes the module directory and its `disabled_modules` entry. The links and `.bkp` files from init stay.
- `list_official`, the `module official` command, reads the organization's repositories from the GitHub API (`REPOS_API_ADDR`), without archived ones and `.github`, for the app's install list. Each module's `os` comes from its repository's topics (`linux`, `mac`, `windows`), which the organization keeps in step with module.yaml by hand.
- `update_module`, the `module update` command, runs `git pull --ff-only` in a module cloned from git (`run_git`, without a shell, `GIT_TERMINAL_PROMPT=0`), loads it again, and backs up the targets of the `file` actions the update added (`Module.back_up_targets` with the targets it had before), as init does, unless the module is disabled and from outside the official organization, which waits for its init as after its install. `ThemeManager.update_module` then applies the current theme to it when it is enabled, as an install does. It refuses a local module and runs no `module_install` actions. A checkout with local changes makes git refuse, with its message; that includes a module.yaml that loading migrated in place, since a pull over it could lose edits, and the error then says how to drop that change. A checkout whose module.json loading converted (git sees it deleted) is refused before the pull, since a pull could bring back a module.json that loading ignores.
- `get_module_file`, the `module file` command, returns module.yaml's text and each text file under `templates/` for the app's module page. A template that is binary, over 256 KB or a link outside the module's folder stays out.
- Module names are one path component that does not start with `.` or `-` (`validate_module_name`).

## Python packages

`python_dependencies` lists PEP 508 requirements for the packages a module's `python` actions import. `python_packages.py` installs them; the field validator rejects an entry that does not start with a letter or digit or that holds a line break, since each entry becomes one line of a requirements file.

- The requirements in use are those of every enabled, compatible module, plus the module being initialized or running a script, sorted and deduplicated (`ModuleManager.python_requirements`). All modules share one set: the daemon runs every module in one process, which imports one version of each package. A disabled module whose script or init installed its packages stays in every later set of that process (`ModuleManager._kept`) until its requirements change, so an apply in the daemon never activates a set that leaves out a script that may still be running.
- Each set gets `PYTHON_PACKAGES_DIR/<sys.implementation.cache_tag>-<hash>/`, the hash covering the requirements, `pimp_constraints()` and the interpreter values environment markers test: full Python version, ABI flags, `sys.platform` and machine. It leaves out `platform_release` and `platform_version`, which change with every kernel update and which packages almost never test, and the interpreter's path, which Nix changes on every rebuild of the same Python. Deleting `PYTHON_PACKAGES_DIR` forces a fresh install. A directory that exists is complete: uv installs into a hidden `.tmp` sibling, which is renamed into place.
- `pimp_constraints()` pins every distribution on `sys.path` outside these directories as `name==version`, without a local `+label`. The resolver keeps pimp's own versions, and a module that needs another version fails at install. Duplicates of pimp's packages land in the directory too, never imported.
- The command is `uv pip install --python sys.executable --target <dir> --constraints constraints.txt --requirements requirements.txt`, both files kept in the directory. uv comes from the `uv` PyPI package (`find_uv_bin`), else from `PATH`, which is how the AUR, COPR and PPA packages get it. The PyApp executables bundle the `uv` package.
- The directory goes on `sys.path` after pimp's own packages and ahead of the package directories the process used before, which stay: in the daemon, a disabled module's script can still be running with a set that includes it. `.pth` files in the directory do not run. The daemon keeps the modules it has imported, so a changed version loads after `pimp daemon restart`.
- `run_modules` checks the `after` lists for a cycle, then installs before stage 1 when a module about to run lists requirements, never on export. A failed install marks those modules `FAILED`, with the error under each, and runs the rest. `run_module_script`, `init_module` and `install_module` (official sources) install before running when the module lists requirements, and raise on failure.
- After a new directory is built, directories not used for 30 days go, except those on the building process's `sys.path`. Using one updates its mtime, so a development checkout and an installed pimp, whose constraints differ, keep a directory each. When the daemon runs, it runs every command, so it never deletes a directory one of its scripts can import from.
- Logs and errors pass requirements and uv's output through `redact_url`, since a requirement can be a URL with credentials.

## Scripts

`scripts` maps a name to a list of actions. `pimp module script MODULE SCRIPT [SCRIPT_ARGS...]`, the `module script` command, runs them, on disabled modules too. Only `python` actions run, and other types raise. The function gets the `ThemeManager` first and is called as `fn(tm, script_args=[...])`, by `pimp` or by the daemon.

## Export

With `out_dir` set, as `pimp theme export` does, every stage runs only the actions with `runs_on_export` (`file`) and logs a warning for each other action. `ctx.output_path` maps a `file` target into `out_dir`. Stage 1 `python` actions do not run, so they cannot change the theme_dict. A target under the home directory keeps its path relative to it under `out_dir`; any other goes under `out_dir/_root/`, with the drive letter on Windows. A target that resolves outside `out_dir` raises, and so does a second write to the same output file.

`export_theme` writes into `<out_dir>/<theme>_<mode>/` (`theme_export.py`), which must not exist and must be a single path component, so a mode name with a separator raises. After the modules run it copies the wallpaper and writes `README.md` there; either one raises if a file action already wrote that file.

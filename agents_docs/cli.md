# CLI, dispatcher and daemon

Code: `cli/` (cyclopts app, launcher, renderers, live display, images, local commands), `commands.py` (command models), `results.py` (result models), `execute.py`, `dispatch.py`, `protocol.py` (event stream), `progress.py`, `completion_data.py`, `daemon_control.py`, `daemon/` (FastAPI server, watcher, tray), `edit_args.py`. User docs in the website repository: `content/docs/commands/`.

## A command's path

1. `cli/app.py` turns argv into what to run. Each command function returns a model from `commands.py` (runs on a `ThemeManager`) or a local action from `cli/local.py` (`Edit`, `Daemon`, `Completions`, which never reach the daemon).
2. The meta launcher in `cli/app.py` takes the global options (`--json`, `-v`, `--no-image`, `--yes`) anywhere on the line and calls `cli/run.py:launch`.
3. `launch` sets up logging on stderr, runs a local action itself, or asks before a delete and calls `dispatch`.
4. `dispatch` sends the command to the daemon when a process holds `server.pid`, and otherwise builds a `ThemeManager` and calls `execute`.
5. `execute(tm, command, progress)` runs any command and returns a result model or `None`. It is the only entry point, in the CLI process and in the daemon.
6. `cli/render.py` prints the result: Rich when stdout is a terminal, plain text when piped, JSON with `--json`.

Exit codes: 0, 1 when the command raised or logged at ERROR (replayed daemon records count), 2 for a cyclopts usage error. Under `--json` such a failure prints `{"error": {"message": ...}}` on stdout instead of the result, with a `result` key when the command produced one: the logged errors become the message, and a `CommandFailed` exception (`exceptions.py`) carries its result, as `apply_theme` does when every module failed.

## Adding or changing a command

1. Add the model to `commands.py` and to the `Command` union. The daemon validates that union, so the model is part of the `/v1/command` contract. Its `kind` tells the daemon how to queue it: subclass `_Read` for a command that changes nothing, `_Apply` for `theme set`, `random` and `refresh`, whose `kind` is `full_apply` unless `modules` or `exclude_modules` limits them, and `_Command` for any other write.
2. Add its case to `execute`. `mypy` fails on a missing case through `assert_never`.
3. A command that returns data returns a model from `results.py`, added to the `Result` union, with a `kind` literal. Add its rendering to `cli/render.py` in all three forms.
4. Add the command function to `cli/app.py`, unless only the app uses the command. `theme get`, `theme style set`, `config get`, `base style get`, `base style set`, `module get` and `gui config get` have no subcommand, and their results hold themes, modules and the config as JSON dicts: `pimp` validates every result model it gets from the daemon, and importing `Theme` or `Module` would add about 100 ms to each command it sends. Its docstring is the help: a summary, a description, a `For example:` block and a numpy-style `Parameters` section. A Google-style heading such as `Examples:` makes docstring_parser read the whole docstring as Google style, which drops that block and the parameter descriptions. Values that name things get a completer.
5. Run it in the test home (`AGENTS.md`), piped and in a terminal (`script -q -c "pimp ..." /dev/null` gives a pty).
6. Update the changelog and the website docs, as for any contract.

## cli/app.py and Tab speed

The shell script runs `pimp __complete <words>` only for values with a completer; command names, options and `Literal` choices complete inside the shell. Each such Tab imports `cli/app.py`, so its top level imports only cyclopts and `completion_data`, and every command function imports its models inside the body. A Tab takes about 130 ms. cyclopts evaluates every annotation at import, so command functions return `object` rather than a lazily imported model type.

Completers take a `CompletionContext`. `ctx.get("theme").raw` reads a value typed earlier on the line; `complete_mode` uses it to list the modes of that theme. `completion_data` reads the config folder directly with PyYAML and never builds a `ThemeManager`. Tags read every theme file.

cyclopts defaults: `negative=()` drops the `--no-x` and `--empty-x` flags, list options take one value per flag, positional lists end at the first option. A positional-only list without a default is required, so a missing value is a usage error.

## Output

stdout holds only the result. Logs, progress, warnings and errors go to stderr through the Rich handler from `logger.set_up_logging`, which `pimp` and the daemon call at start. Importing `pimpmyrice` configures nothing. While a dispatched command runs, `run.stdout_to_stderr` points file descriptor 1 and `sys.stdout` at stderr, so module `print()` calls and their child processes stay off the result.

An apply streams `ModuleProgress` events: `run_stages` reports `started` when a module's first stage begins and `finished`, `failed` or `skipped` when it runs no more stages. `cli/live.py` turns them into a Live list on stderr that collapses into one summary line, then prints the warnings and errors of failed modules. While it shows, a filter on the console handler keeps records that carry a `module_name` in their module's row; `-v` keeps the list and its log lines. With stderr piped there is no list, module logs print as they come, and the summary line prints at the end. `apply_theme` logs at DEBUG, so the summary is the only line an apply leaves.

`theme show` draws the wallpaper through `cli/image.py` only when stdin and stdout are terminals: importing textual-image queries the terminal and reads the answer from stdin.

Deletes ask on stderr when stdin is a terminal and fail without `--yes` otherwise. `edit` refuses to start without a terminal. No other command reads stdin.

## Local or forwarded

`dispatch` reads the daemon's host and port from `server.json` (`daemon_control.daemon_address`) when its PID matches the lock. It waits up to 2 s for the file, because a starting daemon takes the lock first, and then fails rather than guess an address that another daemon could hold. The old pimp-daemon writes no file, so the error suggests `pimp daemon restart`. `dispatch` makes the image, export and clone paths absolute, because the daemon runs in its own working directory, then posts `{"version": core version, "command": ...}` to `/v1/command` with `http.client`. It sends the address it reached as the `Host` header, so the daemon's host check passes whatever name the daemon was started with. Only connecting has a timeout.

- A daemon that holds its lock but refuses the connection is an error, and the command does not run locally: two processes could apply at once.
- The daemon sends `hello` first. A request from another core version gets `hello` and an `error`, and the command does not run. The route checks the version before it validates the command, so a command that only a newer pimp knows also gets the restart hint. `pimp` also stops on a `hello` with another version.

The daemon runs the command with the core code it imported at startup, so a daemon started before an upgrade needs a restart.

## Event protocol

`protocol.py`: each event is one JSON object per line: `hello` (core version), `log` (a record from `logger.logrecord_to_dict`), `progress` (a `ModuleProgress`), then `result` or `error`. `EventDecoder` takes chunks of any size, including ones that split an event or hold several. `dispatch.read_events` replays `log` records at or above the local level, passes progress on, and returns the result or raises the error.

In the daemon, `EventStream` is a logging handler that takes the records logged in its request's context (the `request_id` context variable), from any thread, and queues them with the progress and result events. Only its `end` marker closes the stream. A command keeps running when its client disconnects. The daemon's root logger is at DEBUG and only its console handler at INFO (DEBUG with `-v`), so a `pimp -v` command gets debug records, as it would locally.

## The daemon

`daemon/` installs with the `daemon` extra; nothing outside it imports fastapi, uvicorn, watchdog or pystray. `DaemonContext` keeps one `ThemeManager`, the websocket hub, the file watcher (`AGENTS.md`) and the tray. The app mirrors every `/v1` route and the websocket by hand, so those are a contract with the app; `/v1/command` is the only route `pimp` uses.

`daemon_control.py` imports none of the daemon's dependencies:

- `start` refuses when the lock is held or fastapi, uvicorn or watchdog is missing (it names the install command), spawns the daemon detached with its output in `<cache>/logs/daemon.log`, and waits until the lock holder has written the requested host and port and accepts connections there. It compares addresses, not PIDs, because on Windows a venv's `python.exe` runs the interpreter as a child process. The daemon binds its port before it writes the address, so it exits without one when another program holds the port. Stopping the daemon stops the watcher, then cancels the commands whose client disconnected and the applies the watcher started, which kills their module commands.
- The child runs `sys.executable -P -c` with a bootstrap that puts this process's `sys.path` in front: Nix wraps `pimp` in a script that sets `sys.path` itself, so `python -m pimpmyrice.daemon` would not find the package. `-P` keeps the working directory off the path. The child keeps the caller's working directory, which `PIMP_TESTING` resolves the test home from.
- `--foreground` replaces the process with the same command.
- `stop` sends SIGTERM to the lock's PID, never PID 0, and waits for the lock to go. uvicorn waits at most 5 s for open connections.
- `restart` keeps the host, port and tray setting from `server.json` unless given others.
- The daemon writes `server.json` (host, port, tray, pid, version, start time) while it holds `server.pid` and removes it on exit. `status` and `info` read it.
- `read_address` parses the file into `DaemonAddress` and returns None when it fails to validate or names another PID. Then `dispatch` waits and fails, `status` shows no address, and `restart` uses the defaults.

PyInstaller builds leave the daemon extra out, so `pimp daemon start` there prints the install hint.

## edit

`edit_args.edit(kind, name)` runs in the `pimp` process, daemon or not, without a `ThemeManager`. It migrates the file from JSON if needed and opens it with `open_editor`, without a shell. On Linux and macOS it splits `$EDITOR` with `shlex`; on Windows it passes `$EDITOR` as written, followed by the quoted path. `module edit` opens the module folder, not `module.yaml`. A name must be a single path component (`child_path`). A missing name raises with the closest existing one.

## Completions

`pimp completions print SHELL` prints the cyclopts script for bash, zsh or fish; the fish one gets one extra line that turns off file candidates at the top level. cyclopts names the zsh function `_cyclopts_pimp`, and zsh autoloads it only from a file of that name. `completions install` writes to `~/.local/share/bash-completion/completions/pimp`, `~/.zsh/completions/_cyclopts_pimp` (and prints the `fpath` line for `~/.zshrc`) or `~/.config/fish/completions/pimp.fish`, honouring `XDG_DATA_HOME` and `XDG_CONFIG_HOME` outside the test home. It edits no rc file, and removes `~/.cache/oh-my-zsh/completions/_pimp` when its first line is `#compdef pimp`: versions before 0.5.0 wrote that file, and it shadows the new one. The flake and the AUR template generate the scripts at build time.

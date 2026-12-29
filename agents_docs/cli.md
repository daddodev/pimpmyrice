# CLI, dispatcher and daemon

Code: `cli/` (cyclopts app, launcher, renderers, live display, images, local commands), `commands.py` (command models), `results.py` (result models), `execute.py`, `dispatch.py`, `protocol.py` (command request, event stream and hello), `progress.py`, `completion_data.py`, `daemon_control.py`, `daemon/` (Starlette server, queue, event log, watcher, uploads, tray, `/v1` JSON Schema), `edit_args.py`. User docs in the website repository: `content/docs/commands/`.

## A command's path

1. `cli/app.py` turns argv into what to run. Each command function returns a model from `commands.py` (runs on a `ThemeManager`) or a local action from `cli/local.py` (`Edit`, `Daemon`, `Pair`, `Completions`, which never reach the daemon).
2. The meta launcher in `cli/app.py` takes the global options (`--json`, `-v`, `--no-image`, `--yes`) anywhere on the line and calls `cli/run.py:launch`.
3. `launch` sets up logging on stderr, runs a local action itself, or asks before a delete and calls `dispatch`.
4. `dispatch` sends the command to the daemon when a process holds `server.pid`, and otherwise builds a `ThemeManager` and calls `execute`.
5. `execute(tm, command, progress)` runs any command and returns a result model or `None`. It is the only entry point, in the CLI process and in the daemon.
6. `cli/render.py` prints the result: Rich when stdout is a terminal, plain text when piped, JSON with `--json`.

Exit codes: 0, 1 when the command raised or logged at ERROR (replayed daemon records count), 2 for a cyclopts usage error. Under `--json` such a failure prints `{"error": {"message": ...}}` on stdout instead of the result, with a `result` key when the command produced one: the logged errors become the message, and a `CommandFailed` exception (`exceptions.py`) carries its result, as `apply_theme` does when every module failed.

## Adding or changing a command

1. Add the model to `commands.py` and to the `Command` union. The daemon validates that union, so the model is part of the `/v1/command` contract. Its `kind` tells the daemon how to queue it: subclass `_Read` for a command that changes nothing, `_Apply` for `theme set` and `random`, whose `kind` is `full_apply` unless `modules` or `exclude_modules` limits them, and `_Command` for any other write. `refresh` is `refresh` only without options, and `theme preview` is `preview`. The comment above `CommandKind` gives the rules, and "The queue" below applies them.
2. Add its case to `execute`. `mypy` fails on a missing case through `assert_never`.
3. A command that returns data returns a model from `results.py`, added to the `Result` union, with a `kind` literal. Add its rendering to `cli/render.py` in all three forms.
4. Add the command function to `cli/app.py`, unless only the app uses the command. `theme get`, `theme style set`, `config get`, `module get`, `module official`, `module update`, `module file`, `theme dict` and the editor's commands (`theme preview`, `palette generate`, `palette adjust`, `schema get`, `theme share`, `theme import`, `theme export zip`) have no subcommand, and their results hold themes, modules and the config as JSON dicts: `pimp` validates every result model it gets from the daemon, and importing `Theme` or `Module` would add about 100 ms to each command it sends. Some subcommands have another name than their command: `pimp style get-base` and `set-base` send `base style get` and `base style set`, `pimp theme get` sends `theme file`, and `pimp theme replace` sends `theme update`. The docstring of a command function is the help: a summary, a description, a `For example:` block and a numpy-style `Parameters` section. A Google-style heading such as `Examples:` makes docstring_parser read the whole docstring as Google style, which drops that block and the parameter descriptions. Values that name things get a completer. `launch` reports what a command function raises, so one can read a file, as `style set` does: the command then carries the content, and the daemon needs no path.
5. Run it in the test home (`AGENTS.md`), piped and in a terminal (`script -q -c "pimp ..." /dev/null` gives a pty).
6. Write `schemas/api-v1.json` again ("The API schema" below), and update the changelog and the website docs, as for any contract.

## cli/app.py and Tab speed

The shell script runs `pimp __complete <words>` only for values with a completer; command names, options and `Literal` choices complete inside the shell. Each such Tab imports `cli/app.py`, so its top level imports only cyclopts and `completion_data`, and every command function imports its models inside the body. A Tab takes about 130 ms. cyclopts evaluates every annotation at import, so command functions return `object` rather than a lazily imported model type.

Completers take a `CompletionContext`. `ctx.get("theme").raw` reads a value typed earlier on the line; `complete_mode` uses it to list the modes of that theme. `completion_data` reads the config folder directly with PyYAML and never builds a `ThemeManager`. Tags read every theme file.

cyclopts defaults: `negative=()` drops the `--no-x` and `--empty-x` flags, list options take one value per flag, positional lists end at the first option. A positional-only list without a default is required, so a missing value is a usage error.

## Output

stdout holds only the result. Logs, progress, warnings and errors go to stderr through the Rich handler from `logger.set_up_logging`, which `pimp` and the daemon call at start. Importing `pimpmyrice` configures nothing. While a dispatched command runs, `run.stdout_to_stderr` points file descriptor 1 and `sys.stdout` at stderr, so module `print()` calls and their child processes stay off the result.

An apply streams `ModuleProgress` events: `run_stages` reports `started` when a module's first stage begins and `finished`, `failed` or `skipped` when it runs no more stages. `cli/live.py` turns them into a Live list on stderr that collapses into one summary line, then prints the warnings and errors of failed modules. While it shows, a filter on the console handler keeps records that carry a `module_name` in their module's row; `-v` keeps the list and its log lines. With stderr piped there is no list, module logs print as they come, and the summary line prints at the end. `apply_theme` logs at DEBUG, so the summary is the only line an apply leaves.

`theme show` draws the wallpaper through `cli/image.py` only when stdin and stdout are terminals: importing textual-image queries the terminal and reads the answer from stdin.

Deletes, and writes that replace a whole file, ask on stderr when stdin is a terminal and fail without `--yes` otherwise (`run.confirm`). A new command that does either needs a case there. `style set` and `palette set` with a new name replace nothing, so they do not ask. The daemon can have another config folder than the shell, so `pimp` sends them with `replace` false unless it asked or got `--yes`, and `save_global` refuses a name that exists. `edit` refuses to start without a terminal. The commands that take a file of content read stdin when it is `-`, and refuse an empty one, so a failed command before the pipe does not blank a style. They also refuse the output of `--json`, and content that JSON changes, such as a number as a key, because the daemon gets commands as JSON. No other command reads stdin.

The `get` commands for styles, palettes, themes and filters print the content as YAML in a terminal and in a pipe, and the command that writes it reads it back. `style get` and `palette get` take several names, or none for all, but `pimp` asks for one, so the output always has the same shape.

## Local or forwarded

`dispatch` reads the daemon's host and port from `server.json` (`daemon_control.daemon_address`) when its PID matches the lock. It waits up to 2 s for the file, because a starting daemon takes the lock first, and then fails rather than guess an address that another daemon could hold. The old pimp-daemon writes no file, so the error suggests `pimp daemon restart`. `dispatch` makes the image, export and clone paths absolute, because the daemon runs in its own working directory, then posts a `CommandRequest` (`protocol.py`) with its core version and the source `cli` to `/v1/command` with `http.client`, with the token from `<cache>/pimpmyrice/daemon_token` as `Authorization: Bearer`. It sends the address it reached as the `Host` header, so the daemon's host check passes whatever name the daemon was started with. Only connecting has a timeout.

- A daemon that holds its lock but refuses the connection is an error, and the command does not run locally: two processes could apply at once.
- The daemon sends `hello` first. A request from another core version gets `hello` and an `error`, and the command does not run. The route checks the version before it validates the command, so a command that only a newer pimp knows also gets the restart hint. `daemon_control.version_mismatch` writes that message. The app sends no version; it checks `GET /v1/hello`.

The daemon runs the command with the core code it imported at startup, so a daemon started before an upgrade runs old code. `read_events` raises `VersionMismatch` on a `hello` with another version, and `send` calls `restart_for_version`: under the restart lock it asks `GET /v1/hello` whether the daemon is idle, restarts it with `daemon_control.restart_in_background` (the systemd unit, or a detached daemon with the settings in config.yaml), logs "restarted the daemon to load pimpmyrice X" and sends the command again. The daemon refused it unread, so it runs once. A busy daemon, or one that cannot say, is left alone and the command fails with "retry once it is done". A pimp that finds the daemon already on its version after waiting for the lock sends the command without restarting.

Every restart (`restart_for_version`, `pimp daemon restart`, `pair --reset`) holds `restart.lock` (`daemon_control.restarting`) from stopping the old daemon until the new one answers. `pimp daemon stop` holds it too, so it never signals the PID a reset writes into `server.pid` while it deletes the token. `dispatch` waits for that lock before it checks `server.pid`, so a command in the gap between the two daemons does not run locally. A failed connect raises `Unreachable`, and `send` sends again once a restart held the lock, or when `server.json` names another address by then: the daemon never got the request. A connection lost after the request is sent is not retried, since the daemon may have queued the command.

## Event protocol

`protocol.py`: each event is one JSON object per line: `hello` (core version), `queued` (the commands ahead, which `pimp` logs as "waiting for ..."), `log` (a record from `logger.logrecord_to_dict`), `progress` (a `ModuleProgress`), then `result` or `error`. `EventDecoder` takes chunks of any size, including ones that split an event or hold several. `dispatch.read_events` replays `log` records at or above the local level, passes progress on, and returns the result or raises the error.

In the daemon, `CommandStream` (`daemon/api.py`) is a logging handler that takes the records whose `request_id` context variable holds its command's log key, `command-<id>`, from any thread, and queues them with the progress and result events. It joins the root logger when the route creates it and leaves at `end`, since a short command can finish before its response starts. Only its `end` marker closes the stream. A command keeps running when its client disconnects. The daemon's root logger is at DEBUG and only its console handler at INFO (DEBUG with `-v`), so a `pimp -v` command gets debug records, as it would locally.

## The daemon

`daemon/` installs with the `daemon` extra: starlette, uvicorn, watchfiles, traykit and segno (the QR code of `pimp daemon pair`, imported only by `cli/render.py`). Nothing outside it imports the first four. `DaemonContext` (`context.py`) keeps one `ThemeManager`, the command queue, the event log, the file watcher and the tray. The `/v1` routes, the `Command` and `Result` unions and the events are a contract with the app, which generates its types from `schemas/api-v1.json`.

Routes (`api.py`), each behind the token:

- `POST /v1/command` takes a `CommandRequest`, `{"command", "source": "cli"|"app", "version"?}`, and streams the events above.
- `GET /v1/events` streams server-sent events from `event_log.py`.
- `GET /v1/activity` returns the last 100 state-changing commands `DaemonContext._run` ran, oldest first: id, command, source, status, start time, duration and the error lines it logged, a module's as `[module] message`, plus the exception that ended it, and its subject: the theme and mode an apply applied, else the theme, module, style or palette it names (`_subject`). `_ErrorLog` collects the lines by log key. Reads, previews (one per pause in the editor) and replaced commands stay out. The daemon saves the list to `<cache>/pimpmyrice/activity.json` after each command and reads it at start, and numbers its commands after the saved ones.
- `GET /v1/themes/{name}/wallpaper?mode=&size=thumb|full` serves a loaded theme's wallpaper, the theme's own for a missing mode, with `ETag` and a 304 for `If-None-Match`. Thumbnails come from `utils.get_thumbnail`.
- `POST /v1/uploads` takes a raw `image/*` or `application/zip` body up to 50 MB. A .zip is a share file for `theme import`, kept as `uploads/<id>/share.zip`. For an image, `daemon/uploads.py` decodes it, applies the EXIF orientation, saves it without metadata (only the color profile stays) as `uploads/<id>/wallpaper.<ext>`, and returns the id. Commands name it as `upload:<id>`: the images of `gen`, the wallpaper paths of `theme update`, `theme preview` and the `file` of `theme dict`, the `image` of `palette generate` and the `archive` of `theme import`. The command route replaces that with the file's path before it queues the command, so `ThemeManager` only sees paths, and a theme that copies the file in gets `wallpaper.<ext>`. `pimp` sends an `upload:<id>` image as it is. Each use of an upload touches its folder, and uploads unused for an hour go at startup and on the next upload, through the folder helpers of `archives.py`.
- `GET /v1/uploads/{id}` serves an upload, for the app's `<img src>`.
- `GET /v1/archives/{id}` serves the .zip of an `ArchiveResult` as an attachment, named after its `filename`. `theme share` and `theme export zip` write it into `<cache>/pimpmyrice/archives/<id>/` (`archives.py`), and archives older than an hour go at startup and on the next archive.
- `GET /v1/hello` returns the core version, the API versions (`[1]`) and whether the queue is idle.
- `POST /v1/shutdown` makes the daemon exit as it does on SIGTERM and answers 202. It sets uvicorn's `should_exit`, so the daemon shuts down as below and exits 0. The tray's "Stop server" calls the same function in the daemon. Windows has no SIGTERM: `os.kill` there is TerminateProcess, which skips the shutdown and leaves the module commands of a running apply behind.

Any other path gets a JSON 404 with `"api": [1]`, so a client of another `/vN` learns what this daemon serves.

The token is 32 random bytes in `<cache>/pimpmyrice/daemon_token`, mode 0600, made on the first start (`daemon_control.load_token`). The cache directory, not the config directory, because dotfiles repositories hold the config. Requests send it as `Authorization: Bearer`. `EventSource` and `<img src>` cannot set headers, so the events, wallpaper and upload routes also take `?token=`, and a filter drops query strings from uvicorn's access log. `RequestGuardMiddleware` runs first: an Origin outside the app's list, a Host that is not localhost or an IP address (DNS rebinding), or a body that is not JSON (an image or a .zip on the uploads route) is refused.

### The API schema

`schemas/api-v1.json` is the JSON Schema of the `/v1` API. `daemon/api_schema.py` builds it, and the app turns it into TypeScript with json-schema-to-typescript. Its root lists the messages (`command_request`, `command_event`, `daemon_event`, `hello`, `activity`, `upload`, `error`), its description lists the routes, and `$defs` holds every type. `tests/test_api_schema.py` fails when the file differs from the models, so each change to the API shows in review. Write it again with `uv run python -m pimpmyrice.daemon.api_schema > schemas/api-v1.json`.

- The unions `Command`, `Result`, `CommandEvent`, `Change` and `DaemonEvent` are `type` statements, so the schema gives each a definition and the app a named type.
- `command_request` is described as the daemon of this version validates it. The route reads `command` as any object and validates it as a `Command` only once the versions match, so a request from another version may not match the schema and still get the version error. What the daemon sends is described as pydantic serializes it, with every field required, since the daemon sends defaults too. A body dumped with `exclude_none` or `exclude_defaults` breaks that; a field left out when empty takes `exclude_if`, as `ApiError.api` does.
- Some fields hold plain dicts: `CommandRequest.command` until the version check, and the themes, modules and config of the app's read results, so that `pimp` never imports `Theme` or `Module`. Their annotations name the model the schema shows: `BeforeValidator(json_schema_input_type=Command)` and `results._JsonOf`.
- `api_schema` drops property titles, which json-schema-to-typescript turns into one type alias each. `schemas.require_tags` makes each tagged union's tag required in its models, since pydantic picks the model by it; `module.json` gets the same pass.
- `CommandRequest` and `DaemonHello` live in `protocol.py`, since `pimp` uses them too. `Upload` and `ApiError` live in `daemon/api.py`, next to the routes that build them.

### The queue

`daemon/queue.py`. Reads run at once. Every other command waits in one queue and runs alone, in arrival order, whoever sent it. Its `kind`:

- `full_apply` (`theme set` and `random` for every module) replaces a waiting `full_apply` or `refresh`, which ends with "replaced by a newer apply". `pimp` exits 1 for it.
- `refresh` (a bare `refresh`, also what the watcher sends) is dropped when a `full_apply` or `refresh` already waits, with "replaced by an apply that was already waiting", since that apply reads the current files anyway.
- `preview` (`theme preview`) replaces a waiting `preview`. A `full_apply` or `refresh` replaces a waiting `preview` too, since it would run after it and cover the whole desktop. The previews go before a `refresh` checks whether an apply covers it, so the apply that does runs after every preview. A preview never replaces an apply.
- `write` waits its turn and is never replaced: `mode set`, `mode toggle`, a refresh with options, applies limited to some modules, and every other change.

A command that waits gets `queued` on its stream. `run_modules` still takes `core.pid`; inside the daemon the queue means it never contends, so the lock only stops a `pimp` that runs without the daemon. Stopping the daemon cancels the running command, which kills its module commands, and ends the waiting ones with an error.

### Events

`ThemeManager` reports its changes to `DaemonContext._on_change`, which sends each to the event log, whatever started the command. The queue adds `command_queued`, `command_started`, `progress` and `command_finished` (`ok`, `failed` or `replaced`), each with the command's id, type and source (`cli`, `app` or `watcher`). A command that raised or logged an error is `failed`, as `pimp` exits 1 for both. Log records go only to the command's own stream. Event ids are `<start time in ms>-<n>`. The log keeps the last 1000. A client that reconnects with a `Last-Event-ID` of this run gets what it missed; one with an older or unknown id gets `resync` with the newest id. A client without an id gets a frame with only the newest id, which sets its `Last-Event-ID` without an event, then new events. So a client that reconnects before its first event still gets what it missed. A comment line every 30 s closes connections to clients that went away, and a client that stops reading loses its stream once 1000 events wait for it. Clients ignore types they do not know.

### Watcher

`daemon/watcher.py` runs `watchfiles.awatch` over the config directory, without `.json_schemas/` and the temporary files of `write_atomic`. Each batch is a set of paths. `_reload` calls the matching `reload_*` method, which changes memory and reports only when the file differs from it, so the daemon's own writes do nothing:

| File | Then |
| --- | --- |
| `base_style.yaml` | apply the current theme |
| the current theme's `theme.yaml`, or its folder | apply it, unless it is gone |
| another theme | nothing |
| `styles/<name>.yaml`, `palettes/<name>.yaml` | apply when the current theme or mode names it with `from_global` (`ThemeManager.uses_global`) |
| `palette_generators/*.py` | reload them, nothing else |
| a module's folder, `module.yaml` or a file under `templates/` | apply that module, if enabled, compatible and a theme is set |
| `config.yaml` | take `disabled_modules`, never apply |
| `theme_filters.yaml` | reload the saved theme filters, never apply |

"Current" also covers the theme and mode of a running `theme set`, which built its theme_dict before the change while the config still names the old theme. A batch reloads each module once and queues one apply: a `refresh`, or a refresh limited to the changed modules. A waiting refresh covers the next ones, so a burst of saves ends in at most two applies.

### Tray

The tray (`tray.py`) is a traykit `Tray` that `serve` enters with `async with` on the daemon's loop, so its menu actions run on that loop. traykit runs it on D-Bus on Linux, on a thread of its own on Windows and in a helper process on macOS. When traykit can't show a tray at all, such as without a session bus, the daemon logs it and runs without one. The tray follows `applied` changes for every module and `previewed` changes, and goes back to the default colors when `config_changed` leaves no current theme. `--no-tray` and `daemon.tray: false` turn it off. The `tray` job in `push.yaml` runs `.github/scripts/tray_smoke.sh` on Linux, Windows and macOS: a test daemon starts with the tray on and stops cleanly, and on Linux the script clicks "Stop server" over D-Bus.

"Open GUI" runs the app. On each click, `tray.find_gui` reads `<cache>/pimpmyrice/gui_path` and then looks for `pimp-tauri` on PATH. `gui_path` is a contract with the app: on every start the app writes the absolute path of its executable there, as UTF-8 text, so the tray finds an app that is not on PATH. The tray ignores a relative path or one that names no file. "Stop server" calls the function that `POST /v1/shutdown` calls, which `run_server` sets as `on_stop`. A click before that, while the tray starts, logs a warning and does nothing, since `os.kill` would be TerminateProcess on Windows.

traykit can't tell the tray when its menu opens, so the running tray calls `find_gui` every 5 s (`GUI_CHECK_INTERVAL`) and greys out "Open GUI" while it finds no app. The item is the default, run by a left click, only while it is on, so a left click opens the menu otherwise. An app installed or first started after the daemon turns the item on within that time.

`daemon_control.py` imports none of the daemon's dependencies. `cli/local.py` reads the `daemon:` section of config.yaml (`config_file.read_daemon_config`: host, port, tray) and lays the `--host`, `--port` and `--no-tray` flags over it for one run.

- `pimp daemon start` runs the daemon in the foreground: `run_foreground` replaces the process with the daemon's command (on Windows, which has no exec, it waits for it). `--detach` calls `start_detached`, which refuses when the lock is held or starlette, uvicorn or watchfiles is missing (it names the install command), spawns the daemon detached with its output in `<cache>/logs/daemon.log`, and waits until the lock holder has written the requested host and port and accepts connections there. It compares addresses, not PIDs, because on Windows a venv's `python.exe` runs the interpreter as a child process. The daemon binds its port before it writes the address, so it exits without one when another program holds the port.
- The child runs `sys.executable -P -c` with a bootstrap that puts this process's `sys.path` in front: Nix wraps `pimp` in a script that sets `sys.path` itself, so `python -m pimpmyrice.daemon` would not find the package. `-P` keeps the working directory off the path. The child keeps the caller's working directory, which `PIMP_TESTING` resolves the test home from.
- `stop` sends SIGTERM to the lock's PID, never PID 0, and waits for the lock to go. The daemon ends the event streams first, then uvicorn waits at most 5 s for commands still streaming. On Windows `stop_process` posts to `/v1/shutdown` instead, with the token, to the address in `server.json`. When the request fails, or the lock is still held 10 s later, it terminates the process and logs a warning for the second case. `tests/test_daemon_stop.py` stops a real daemon during a long module command and checks that the command is gone, on every CI OS.
- `restart` stops a running daemon under the restart lock and starts the next one as `start` does, with the config read again. `--detach` calls `restart_detached` inside `restarting()`. In the foreground, `restart_foreground` cannot exec, which would drop the lock before the daemon answers: it runs the daemon as a child, releases the lock once the child answers, and waits for it to exit. Ctrl+C reaches both. From before the old daemon stops, a SIGTERM for `pimp` is passed on to the child, as it would reach an exec'd daemon: before the child exists `pimp` exits 143 instead of starting it, and one that came while `Popen` ran terminates the child once it has a handle.
- The daemon writes `server.json` (host, port, pid, version, start time) while it holds `server.pid` and removes it on exit. `status`, `info` and `pair` read it.
- `read_address` parses the file into `DaemonAddress` and returns None when it fails to validate or names another PID. Then `dispatch` waits and fails, and `status` shows no address.
- At startup the daemon warns when `DISPLAY` and `WAYLAND_DISPLAY` are both unset (not on macOS or Windows): module commands run in the daemon's environment, whoever sends the command.

### The systemd unit

`packaging/systemd/pimpmyrice.service` is the user unit, with `ExecStart=/usr/bin/pimp daemon start`. Installs without a package get a copy from `pimp daemon enable` ("Starting at login"). The `pimpmyrice` AUR, COPR and PPA packages build from the sdist, which includes `packaging/systemd/`, and `pimpmyrice-git` (`packaging/aur/PKGBUILD-git`) from the git checkout. All four install the unit in `/usr/lib/systemd/user`. The flake installs it in `$out/lib/systemd/user` with its store path in `ExecStart`, since systemd does not search the user's PATH. The four distribution packages enable it for every user, on the first install and on the upgrade from a version without it: `packaging/aur/pimpmyrice.install` and the spec's scriptlets run `systemctl --global enable`, and debhelper's postinst does the same for the `.deb`. A user cannot disable a global enable for themselves, so `systemctl --user mask pimpmyrice.service` turns it off; a masked unit does not load, and `pimp daemon` then runs the daemon itself.

- `graphical-session.target` wants it, and it stops with that target (`PartOf=`). `Restart=on-failure`.
- Under the unit the daemon has the user manager's environment, not the compositor's. Module commands reach the desktop only when the session exports `DISPLAY` or `WAYLAND_DISPLAY` to systemd (`dbus-update-activation-environment --systemd --all`; UWSM does it). Otherwise the daemon logs the display warning. Once the unit is enabled, a `pimp daemon start` in a compositor's autostart goes through the unit too.
- `KillMode=process`: a stop or restart signals only the daemon. Detached module commands, such as a bar, run in the unit's control group, and the default would kill them with it. The daemon ends the module commands of a running apply itself.
- NixOS reads the unit from `systemd.packages`. Setting any `systemd.user.services.pimpmyrice` option, as `wantedBy` to enable it, writes a drop-in that sets `PATH` to coreutils, findutils, grep, sed and systemd, and module commands then find nothing else. `enableDefaultPath = false` leaves the session's `PATH`. The user docs need both settings:

  ```nix
  systemd.packages = [ pimpmyrice ];
  systemd.user.services.pimpmyrice = {
    wantedBy = [ "graphical-session.target" ];
    enableDefaultPath = false;
  };
  ```

`unit_state` asks `systemctl --user show` for the unit: "active" while it runs, starts, stops or waits to restart, "enabled" when it is enabled but stopped, None without systemd, a user manager or the unit. It is also None in the unit's main process (`MainPID`), so the unit's `pimp daemon start` runs the daemon itself instead of calling systemctl again. The control group cannot tell that process apart: a `pimp` run by a bar that a module started is in the unit's group too, and has to go through systemctl. Under `PIMP_TESTING` the unit is `pimpmyrice-testing.service`.

- `start` with the unit enabled or active runs `systemctl --user start` and waits for a daemon that answers. `restart` runs `systemctl --user restart`, after stopping a daemon started outside the unit. `stop` goes through systemctl only while the unit is active, so a daemon started by hand still stops when the unit is only enabled.
- `--host`, `--port` and `--no-tray` fail under the unit: systemd cannot pass them on, and the message points to the `daemon:` section. `--detach` changes nothing there.
- A start that does not answer within 15 s fails with `journalctl --user -u pimpmyrice.service`.

### Starting at login

`pimp daemon enable` starts the daemon at login, and starts it now unless it runs. `pimp daemon disable` removes the login entry and stops a running daemon, so an uninstaller can delete pimp's files afterwards. Both run in `pimp` (`Daemon`, `daemon_control.enable` and `disable`) and return `DaemonStatus`. `status` and `info` report `login`: the unit is enabled, the Run value exists and is not turned off, or the LaunchAgent's plist exists. On another OS both commands fail.

On Linux `enable` is for pip, uv and executable installs, which ship no unit. It writes `$XDG_CONFIG_HOME/systemd/user/pimpmyrice.service`, which matches the packaged unit apart from ExecStart and comments (`tests/test_daemon_enable.py` compares them), runs `systemctl --user daemon-reload` and `systemctl --user enable --now`, and waits for the unit's daemon to answer. ExecStart runs the `pimp` that ran `enable`, by absolute path: `sys.argv[0]`, or `PYAPP` when a PyApp executable passes its location, or else `python -P -m pimpmyrice`. A daemon started outside the unit stops first. A unit that is already active is enabled and keeps running.

- The first line of the file marks it as written by `pimp daemon enable`. `enable` and `disable` refuse a file at that path without the mark, since the user wrote it.
- A packaged unit (`FragmentPath` elsewhere) stays with systemctl: `enable` says to `systemctl --user unmask` or `enable --now` it, and `disable` says to mask it, since packages enable it for every user. `enable` also refuses a masked unit and points to `unmask`.
- Without a user manager, as in an ssh session, both fail.
- `disable` runs `systemctl --user disable --now`, removes the file and reloads.

On Windows `enable` writes the value `PimpMyRice` under `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`: `"<dir of sys.executable>\pythonw.exe" -P -m pimpmyrice daemon start --detach`. A uv or pip install has `pythonw.exe` next to `python.exe`, and so has the python-build-standalone inside the PyApp executable. `pythonw.exe` opens no console window. Windows skips a Run command line over 260 characters, so `enable` refuses one. The PyApp executable unpacks into a folder per version, so after replacing it by hand, run `enable` again.

- The value starts the daemon once and supervises nothing, so `unit_state` stays None and start, stop and restart work by PID.
- Turning the entry off in Task Manager's Startup tab or in Settings > Apps > Startup keeps the Run value. Windows records the choice as a binary value of the same name under `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run`, whose first byte is 02 for on and 03 for off. `login` is false when that byte is odd, and a missing value counts as on. `enable` and `disable` both delete it, so `enable` turns the entry back on and `disable` leaves nothing behind.
- Under `pythonw` the streams are None. `__main__.main` points `sys.stdout` and `sys.stderr` at `os.devnull`, and `run_foreground` sends the daemon's output to `daemon.log` when `sys.__stderr__` is None. `--detach` writes `daemon.log` anyway.
- Under `PIMP_TESTING` the value is `PimpMyRice-testing`, in both keys, and the unit `pimpmyrice-testing.service` in the test home, which systemd never reads.

On macOS `enable` writes the LaunchAgent `~/Library/LaunchAgents/com.pimpmyrice.daemon.plist` (`agent_plist`), loads it with `launchctl bootstrap gui/<uid>`, and waits for the daemon that `RunAtLoad` starts. A daemon started outside the agent stops first. An agent that already runs the daemon keeps running it, and launchd reads the rewritten plist at the next login; a loaded agent that runs nothing is unloaded and loaded again.

- `ProgramArguments` is `/bin/sh -c 'test -x "$0" || exit 0; exec "$0" "$@" daemon start' <pimp>`, where `<pimp>` is `pimp_command()`. For `python -P -m pimpmyrice`, `$0` is the interpreter and the rest goes in `$@`. sh and pimp exec in turn, so the job's PID is the daemon's.
- `KeepAlive` is `{SuccessfulExit: false}`: launchd restarts a daemon that crashes, and leaves one that exits 0 down. Once `pimp` is gone, the `test -x` exits 0, so the agent does not fail again every 10 seconds. The daemon exits 0 on SIGTERM (`daemon/__main__.py`): uvicorn raises the signal again after its shutdown, and without the daemon's handler the process would end by the signal, which launchd counts as a crash.
- `EnvironmentVariables` holds the PATH of the shell that ran `enable`. launchd would give `/usr/bin:/bin:/usr/sbin:/sbin`, and module commands would miss `/opt/homebrew/bin`. From the PyApp executable, `_without_pyapp` first drops the Python folders PyApp puts on PATH: `<data>/pimpmyrice/<distribution id>/<version>/python/bin`, for every id and version. The id changes with each build, and after an upgrade the new executable puts only its own folder first. `module_utils.command_env` (PR 2) strips only that one, so a saved older folder would give module commands the old `python3`, `uv` and `pimp`. With `PYAPP_INSTALL_DIR_PIMPMYRICE`, Python is in that folder, and only its `python/bin` goes. The daemon launchd starts lacks the variable and unpacks into the default folder, so `command_env` would not strip it. Run `enable` again after changing PATH, then `disable` and `enable` if the agent runs. Output goes to `daemon.log`, which launchd appends to. `ProcessType` is `Interactive`.
- `unit_state` reads the top-level `state`, `pid` and `path` of `launchctl print gui/<uid>/com.pimpmyrice.daemon`, whose output Apple calls "NOT API": "active" while `state` is `running`, "enabled" while the agent is loaded and runs nothing, None when it is not loaded or `pid` is this process, as in the agent's own `pimp daemon start`. `start` runs `launchctl kickstart` and `restart` runs `kickstart -k`. `stop` sends SIGTERM as without the agent, and the clean exit keeps the daemon down until the next `start` or login. It then waits until `launchctl print` no longer shows the daemon's PID: the daemon releases its lock before its process exits, and a `kickstart` for a job that still runs does nothing, so a `start` right after would not start a daemon. `pair --reset` stops it the same way. A start that does not answer within 15 s points to `daemon.log`.
- The plist's comment after the DOCTYPE marks it as written by `pimp daemon enable`. `enable` and `disable` refuse a plist without it, and an agent that launchd loaded from another path, as nix-darwin would.
- `enable` warns when the `pimp` it writes lives in `/nix/store`, since a garbage collection removes it, and points to nix-darwin's `launchd.user.agents`.
- `disable` runs `launchctl bootout`, which sends the daemon SIGTERM, waits until `launchctl print` no longer finds the agent and the daemon released its lock, and removes the plist. launchd lists the job for a moment after `bootout` returns, and a `bootstrap` of the label fails meanwhile, so `enable` waits the same way before it loads a changed plist.
- Under `PIMP_TESTING` the label is `com.pimpmyrice.daemon-testing` and the plist stays in the test home. `bootstrap` loads it from there, and its `EnvironmentVariables` and `WorkingDirectory` send its daemon to the same test home. The CI job "Daemon enable (macos-latest)" runs the real agent without `PIMP_TESTING`.

### Pairing

`pimp daemon pair` (`Pair`, `daemon_control.pairing_link`) returns `DaemonPairing`: the daemon's URL as a phone reaches it and `pimpmyrice://pair?url=<url>&token=<token>`. Without `--url`, the daemon must run: `lan_url` takes the host from `server.json`, replaces a wildcard (`0.0.0.0`, `::`) with this machine's address on the default route (a UDP socket connected to a documentation address picks it and sends nothing), and refuses a loopback host with the `daemon.host: 0.0.0.0` hint. In a terminal, `cli/render.py` draws the link as a QR code in half blocks, black on white whatever the terminal's colors, since scanners need dark modules on a light ground; piped, it prints only the link. Without segno it prints the link and says so.

`--reset` (`daemon_control.reset_token`) takes the restart lock, stops a running daemon (through the unit while it runs), deletes the token file and starts the next daemon (through the unit when it is in use), which makes a new token, so every device has to pair again. A daemon that does not stop keeps its token file, and the reset fails. `cli/local.py` reads config.yaml before the token goes, so a broken file fails the reset while the old daemon and token still work. Without a running daemon it prints no link, since no token exists until the next daemon starts.

Without the daemon extra, `pimp daemon start` prints the install hint. The PyApp executables bundle the extra, so with `PYAPP` set the hint says to download the executable again.

## edit

`edit_args.edit(kind, name)` runs in the `pimp` process, daemon or not, without a `ThemeManager`. It migrates the file from JSON if needed and opens it with `open_editor`, without a shell. On Linux and macOS it splits `$EDITOR` with `shlex`; on Windows it passes `$EDITOR` as written, followed by the quoted path. `module edit` opens the module folder, not `module.yaml`. A name must be a single path component (`child_path`). A missing name raises with the closest existing one.

## Completions

`pimp completions print SHELL` prints the cyclopts script for bash, zsh or fish; the fish one gets one extra line that turns off file candidates at the top level. cyclopts names the zsh function `_cyclopts_pimp`, and zsh autoloads it only from a file of that name. `completions install` writes to `~/.local/share/bash-completion/completions/pimp`, `~/.zsh/completions/_cyclopts_pimp` (and prints the `fpath` line for `~/.zshrc`) or `~/.config/fish/completions/pimp.fish`, honouring `XDG_DATA_HOME` and `XDG_CONFIG_HOME` outside the test home. It edits no rc file, and removes `~/.cache/oh-my-zsh/completions/_pimp` when its first line is `#compdef pimp`: versions before 0.5.0 wrote that file, and it shadows the new one. The flake and the AUR template generate the scripts at build time.

# CLI

Code: `doc.py` (docopt usage), `cli.py` (entry point, daemon forwarding), `args.py` (`process_args`), `edit_args.py` (`edit`), `completions.py`, `logger.py`. User docs in the website repository: `content/docs/commands/`.

## Parsing and routing

`doc.py` holds the whole CLI as one docopt usage string. `docopt` turns argv into a flat dict: each command word is a boolean key (`theme`, `gen`, `list`), and each argument or option is a value key (`THEME`, `--mode`).

`process_args(tm, args)` first collects the shared options into an `options` dict, then picks a branch with one `if`/`elif` chain over the command keys. The first branch whose key is true wins, even when none of its inner cases match, and the chain ends in `log.error("not implemented")`. Several usage lines set more than one command key: `pimp theme gen` sets `theme` and `gen`, `pimp theme rewrite` sets `theme` and `rewrite`, `pimp mode list` sets `mode` and `list`. The chain handles these by testing `list`, `random`, `refresh`, `gen`, `regen` and `rewrite` before `theme`, `module` and `mode`. Check a new command against every branch above its own.

To add a command:

1. Add the usage line to `doc.py`. Zsh completions come from the same string.
2. Add its branch to `process_args` and its method to `ThemeManager` or `ModuleManager`.
3. Run it in the test home (`AGENTS.md`).
4. Update the changelog and the website docs, as for any contract.

The daemon's `/v1/cli_command` route calls `process_args`, so a forwarded command needs no daemon change. The daemon picks it up on its next start.

## Local or forwarded

`cli()` runs `edit` itself, whether or not a daemon runs, without building a `ThemeManager`. `process_edit_args` migrates the file from JSON if needed and opens it with `open_editor`, without a shell. On Linux and macOS it splits `$EDITOR` with `shlex`; on Windows it passes `$EDITOR` as written, followed by the quoted path. `pimp module edit` converts a `module.json` to `module.yaml` if needed, then opens the module directory, not `module.yaml`. A name must be a single path component (`child_path`).

For every other command, `cli()` asks `is_locked(server.pid)` whether a process holds the daemon's lock (`config.md`, locks).

- With a daemon, `send_to_server` makes `IMAGE` (except URLs), `OUT_DIR` and `--out` absolute and posts the args dict to `http://127.0.0.1:5000/v1/cli_command`. It decodes the stream of JSON log records incrementally and replays them. If the daemon holds its lock but refuses the connection, `pimp` reports an error and does not run the command locally. The daemon runs the command with the core code it imported at startup, in its own working directory, so any other relative path resolves there.
- Without one, `cli()` builds a `ThemeManager`, which tries to write the schemas and completions on every start (`config.md`), and calls `process_args`.

`pimp` exits with status 1 when any record at ERROR or above was logged, replayed ones included, or the command raised.

## Output

`import pimpmyrice` runs `set_up_logging`, which installs a Rich handler at INFO. Lines logged inside a module run get a `[module name]` prefix from the `current_module` context variable. `-v` lowers the level to DEBUG.

## Completions

`generate_shell_suggestions` writes a zsh completion file to `<home>/.cache/oh-my-zsh/completions/_pimp` on every `ThemeManager` start. A failed write of the file logs at DEBUG only; any other failure, such as creating its directory, reaches the `ThemeManager` constructor, which logs it as an error. It parses `doc.py` with docopt internals and adds the current theme, module and tag names as candidates, escaped so a name cannot run code when completed.

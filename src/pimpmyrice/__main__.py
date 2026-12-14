import os
import sys


def main() -> None:
    """Entrypoint for the `pimp` CLI."""
    # pythonw, which the Run value of `pimp daemon enable` starts on Windows,
    # gives pimp no stdout or stderr. sys.__stderr__ stays None, so
    # `daemon start` still knows to log to daemon.log.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    from pimpmyrice.cli.app import main as run

    try:
        sys.exit(run())
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

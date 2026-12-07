import sys


def main() -> None:
    """Entrypoint for the `pimp` CLI."""
    from pimpmyrice.cli.app import main as run

    try:
        sys.exit(run())
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

from typing import Any


def __getattr__(name: str) -> Any:
    # computed on first use, so that importing pimpmyrice does no work
    if name == "__version__":
        from importlib.metadata import version

        return version("pimpmyrice")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

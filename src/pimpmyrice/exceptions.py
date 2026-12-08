from typing import Any


class IfCheckFailed(Exception):
    """Raised when an IfRunningAction condition is not satisfied."""

    ...


class CommandFailed(Exception):
    """
    A command that failed after producing a result, such as an apply in
    which every module failed. `pimp` still shows the result.
    """

    def __init__(self, message: str, result: Any = None) -> None:
        super().__init__(message)
        # a model from pimpmyrice.results, or None
        self.result = result


class ReferenceNotFound(Exception):
    """Raised when a Jinja2 variable reference cannot be resolved."""

    ...

from __future__ import annotations

from typing import Callable, Literal

from pydantic import BaseModel

ModuleStatus = Literal["started", "finished", "failed", "skipped"]


class ModuleProgress(BaseModel):
    """
    A step of one module during an apply.

    A module reports "started" once, when its first stage begins, then one
    of "finished", "failed" or "skipped" when it will run no more stages.
    """

    module: str
    status: ModuleStatus
    # seconds since the module started
    elapsed: float = 0.0
    error: str | None = None


ProgressSink = Callable[[ModuleProgress], None]


def no_progress(_: ModuleProgress) -> None:
    """A sink that drops every event."""

import asyncio
import contextvars
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

# Keep every pimpmyrice path in tests/files: XDG variables take precedence
# over PIMP_TESTING, and XDG_RUNTIME_DIR would reach a running daemon.
# pimpmyrice reads them once, on import; the XDG config and cache variables
# come back afterwards so git keeps its own config.
_xdg = {
    k: os.environ.pop(k)
    for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME")
    if k in os.environ
}
os.environ["PIMP_TESTING"] = "True"
os.environ["XDG_RUNTIME_DIR"] = str(Path("./tests/files/.run").resolve())
from pimpmyrice.utils import run_in_thread

os.environ.update(_xdg)


def wait_for(event: threading.Event) -> None:
    assert event.wait(5), "the test timed out"


@pytest.mark.asyncio
async def test_returns_the_result_from_another_thread() -> None:
    def fn(a: int, *, b: int) -> tuple[int, int]:
        return a + b, threading.get_ident()

    total, ident = await run_in_thread(fn, 1, b=2)

    assert total == 3
    assert ident != threading.get_ident()


@pytest.mark.asyncio
async def test_cancel_waits_for_the_function() -> None:
    started, release, returned = (threading.Event() for _ in range(3))

    def fn() -> None:
        started.set()
        wait_for(release)
        returned.set()

    task = asyncio.create_task(run_in_thread(fn))
    await asyncio.to_thread(wait_for, started)

    task.cancel()
    await asyncio.sleep(0.1)
    assert not task.done()

    # a second cancel does not end the wait either
    task.cancel()
    await asyncio.sleep(0.1)
    assert not task.done()

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert returned.is_set()


@pytest.mark.asyncio
async def test_exceptions_reach_the_caller() -> None:
    def fails() -> None:
        raise ValueError("boom")

    def stops() -> None:
        raise StopIteration

    with pytest.raises(ValueError, match="boom"):
        await run_in_thread(fails)

    with pytest.raises(RuntimeError, match="StopIteration"):
        await asyncio.wait_for(run_in_thread(stops), 5)


@pytest.mark.asyncio
async def test_context_variables_reach_the_thread() -> None:
    var: contextvars.ContextVar[str] = contextvars.ContextVar("var")
    var.set("module")

    assert await run_in_thread(var.get) == "module"


@pytest.mark.asyncio
async def test_fn_is_a_free_keyword_for_the_function() -> None:
    def fn(**kwargs: Any) -> dict[str, Any]:
        return kwargs

    assert await run_in_thread(fn, fn=1) == {"fn": 1}


LATE_EXCEPTION = """
import asyncio
import threading

from pimpmyrice.utils import run_in_thread


async def main():
    started, release = threading.Event(), threading.Event()

    def fn():
        started.set()
        release.wait(5)
        raise ValueError("late")

    task = asyncio.create_task(run_in_thread(fn))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    release.set()
    try:
        await task
    except asyncio.CancelledError:
        print("cancelled")


asyncio.run(main())
"""


def test_a_late_exception_is_not_reported_as_unretrieved() -> None:
    # a separate process: under pytest the future outlives the test, and
    # asyncio reports an unretrieved exception only when it is collected
    result = subprocess.run(
        [sys.executable, "-c", LATE_EXCEPTION],
        cwd=Path(__file__).parent.parent,
        # without XDG variables, which take precedence over PIMP_TESTING
        env={k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        | {"PIMP_TESTING": "1"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "cancelled\n", result.stderr
    assert "never retrieved" not in result.stderr

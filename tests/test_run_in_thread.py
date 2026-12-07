import asyncio
import contextvars
import os
import threading
from pathlib import Path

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

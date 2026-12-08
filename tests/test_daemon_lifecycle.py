import asyncio
import socket

import pytest

from pimpmyrice import daemon_control
from pimpmyrice.config_paths import SERVER_PID_FILE
from pimpmyrice.daemon import app
from pimpmyrice.daemon.context import DaemonContext
from pimpmyrice.files import create_config_dirs
from pimpmyrice.utils import Lock


def test_a_daemon_without_an_address_is_not_guessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    monkeypatch.setattr(daemon_control, "_ADDRESS_TIMEOUT", 0.2)
    with Lock(SERVER_PID_FILE):
        # a daemon still starting, or the old pimp-daemon
        with pytest.raises(Exception, match="pimp daemon restart"):
            daemon_control.daemon_address()

        daemon_control.write_address("127.0.0.1", 5917, tray=False)
        try:
            assert daemon_control.daemon_address() == ("127.0.0.1", 5917)
        finally:
            daemon_control.remove_address()


@pytest.mark.asyncio
async def test_a_port_in_use_writes_no_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    written: list[int] = []
    monkeypatch.setattr(
        app, "write_address", lambda _host, port, _tray: written.append(port)
    )
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]

        with pytest.raises(SystemExit):
            await app.run_server(host="127.0.0.1", port=port)

    # `pimp daemon start` would have connected to the other program
    assert written == []


@pytest.mark.asyncio
async def test_stopping_cancels_running_commands() -> None:
    create_config_dirs()
    ctx = DaemonContext(tray=None)

    async def apply() -> None:
        await asyncio.sleep(60)

    task = asyncio.create_task(apply())
    ctx.commands.add(task)
    await ctx.stop()
    assert task.cancelled()

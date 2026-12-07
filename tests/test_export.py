from pathlib import Path
from typing import Any

import pytest

from pimpmyrice.theme import ThemeManager
from tests.helpers import EXAMPLE, example_theme


def manager(mode_name: str) -> ThemeManager:
    tm = ThemeManager()
    tm.themes["exported"] = example_theme("exported", mode_name)
    return tm


@pytest.mark.asyncio
@pytest.mark.parametrize("mode_name", ["../escaped", "a/b"])
async def test_export_refuses_a_mode_name_with_path_parts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode_name: str
) -> None:
    tm = manager(mode_name)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    async def no_run(*_: Any, **__: Any) -> dict[str, Any]:
        raise AssertionError("modules ran")

    monkeypatch.setattr(tm.mm, "run_modules", no_run)

    with pytest.raises(Exception, match="invalid name"):
        await tm.export_theme("exported", out_dir, mode_name=mode_name)
    assert list(tmp_path.iterdir()) == [out_dir]
    assert list(out_dir.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["README.md", EXAMPLE.name])
async def test_export_keeps_a_file_action_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    tm = manager("dark")

    async def file_action(*_: Any, out_dir: Path, **__: Any) -> dict[str, Any]:
        out_dir.mkdir(parents=True)
        (out_dir / name).write_text("from a module")
        return {}

    monkeypatch.setattr(tm.mm, "run_modules", file_action)

    with pytest.raises(Exception, match="already exported"):
        await tm.export_theme("exported", tmp_path, mode_name="dark")
    assert (tmp_path / "exported_dark" / name).read_text() == "from a module"

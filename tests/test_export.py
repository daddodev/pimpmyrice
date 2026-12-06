from pathlib import Path
from typing import Any

import pytest

from pimpmyrice import theme_utils
from pimpmyrice.colors import Palette
from pimpmyrice.theme import ThemeManager
from pimpmyrice.theme_utils import Mode, Theme, Wallpaper

EXAMPLE = Path(__file__).parent / "example.jpg"


def palette() -> Palette:
    pair = {"bg": "#000000", "fg": "#ffffff"}
    return Palette.model_validate(
        {
            "term": {f"color{i}": "#808080" for i in range(16)},
            "normal": pair,
            "primary": pair,
            "secondary": pair,
        }
    )


def manager(monkeypatch: pytest.MonkeyPatch, mode_name: str) -> ThemeManager:
    tm = ThemeManager()
    wallpaper = Wallpaper(path=EXAMPLE)
    tm.themes["exported"] = Theme(
        path=Path(),
        name="exported",
        wallpaper=wallpaper,
        modes={mode_name: Mode(name=mode_name, palette=palette(), wallpaper=wallpaper)},
    )
    monkeypatch.setattr(theme_utils, "gen_theme_dict", lambda *_, **__: {})
    return tm


@pytest.mark.asyncio
@pytest.mark.parametrize("mode_name", ["../escaped", "a/b"])
async def test_export_refuses_a_mode_name_with_path_parts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode_name: str
) -> None:
    tm = manager(monkeypatch, mode_name)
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
    tm = manager(monkeypatch, "dark")

    async def file_action(*args: Any, **__: Any) -> dict[str, Any]:
        dump_dir: Path = args[3]
        dump_dir.mkdir(parents=True)
        (dump_dir / name).write_text("from a module")
        return {}

    monkeypatch.setattr(tm.mm, "run_modules", file_action)

    with pytest.raises(Exception, match="already exported"):
        await tm.export_theme("exported", tmp_path, mode_name="dark")
    assert (tmp_path / "exported_dark" / name).read_text() == "from a module"

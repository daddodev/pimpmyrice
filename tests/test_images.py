import hashlib
import json
import os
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
import pimpmyrice.theme as theme_module
from pimpmyrice.theme import ThemeManager
from pimpmyrice.theme_utils import Theme, Wallpaper, dump_theme_for_file, import_image
from pimpmyrice.utils import thumbnail_path

os.environ.update(_xdg)


@pytest.fixture
def theme_dir(tmp_path: Path) -> Path:
    path = tmp_path / "themes" / "foo"
    path.mkdir(parents=True)
    return path


def test_image_in_theme_subfolder_stays(theme_dir: Path) -> None:
    wallpaper = theme_dir / "sub" / "wall.png"
    wallpaper.parent.mkdir()
    wallpaper.write_bytes(b"image")

    assert import_image(wallpaper, theme_dir) == wallpaper
    assert sorted(p.name for p in theme_dir.iterdir()) == ["sub"]


def test_image_reached_through_dotdot_is_copied(theme_dir: Path) -> None:
    shared = theme_dir.parent / "shared"
    shared.mkdir()
    (shared / "wall.png").write_bytes(b"image")

    result = import_image(theme_dir / ".." / "shared" / "wall.png", theme_dir)

    assert result == theme_dir / "wall.png"
    assert result.read_bytes() == b"image"


def test_missing_image_in_theme_raises(theme_dir: Path) -> None:
    with pytest.raises(FileNotFoundError):
        import_image(theme_dir / "missing.png", theme_dir)


def test_rewritten_image_with_same_size_and_mtime_is_not_reused(
    theme_dir: Path, tmp_path: Path
) -> None:
    source = tmp_path / "wall.png"
    source.write_bytes(b"aaaa")
    existing = theme_dir / "wall.png"
    existing.write_bytes(b"aaaa")
    mtime_ns = existing.stat().st_mtime_ns

    assert import_image(source, theme_dir) == existing

    existing.write_bytes(b"bbbb")
    os.utime(existing, ns=(mtime_ns, mtime_ns))

    result = import_image(source, theme_dir)

    assert result == theme_dir / "wall_2.png"
    assert result.read_bytes() == b"aaaa"


def test_external_thumbnail_name_ignores_the_stem(tmp_path: Path) -> None:
    image = tmp_path / ("a" * 220 + ".png")

    thumb = thumbnail_path(image)

    digest = hashlib.sha1(os.fsencode(image.resolve())).hexdigest()
    assert thumb.parent.name == "_external"
    assert thumb.name == f".{digest}_512.png"
    assert len(os.fsencode(thumb.name)) <= 255


def test_external_thumbnail_of_undecodable_name(tmp_path: Path) -> None:
    image = tmp_path / os.fsdecode(b"wall\xff.png")

    assert thumbnail_path(image).suffix == ".png"


def test_dangling_symlink_in_theme_is_not_written_through(
    theme_dir: Path, tmp_path: Path
) -> None:
    source = tmp_path / "wall.png"
    source.write_bytes(b"image")
    target = tmp_path / "elsewhere.png"
    (theme_dir / "wall.png").symlink_to(target)

    result = import_image(source, theme_dir)

    assert result == theme_dir / "wall_2.png"
    assert result.read_bytes() == b"image"
    assert not target.exists()


def test_dump_keeps_the_subfolder_with_a_relative_theme_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    wallpaper = tmp_path / "themes" / "foo" / "sub" / "wall.png"
    theme = Theme(
        path=Path("themes/foo"), name="foo", wallpaper=Wallpaper(path=wallpaper)
    )

    assert dump_theme_for_file(theme)["wallpaper"]["path"] == "sub/wall.png"


@pytest.mark.asyncio
async def test_rename_follows_a_wallpaper_written_with_dotdot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    themes_dir = tmp_path / "themes"
    old_dir = themes_dir / "old"
    old_dir.mkdir(parents=True)
    (old_dir / "wall.png").write_bytes(b"image")
    (old_dir / "theme.json").write_text(json.dumps({"wallpaper": "../old/wall.png"}))

    tm = ThemeManager()
    monkeypatch.setattr(theme_module, "THEMES_DIR", themes_dir)
    tm.themes = {"old": tm.parse_theme(old_dir)}

    await tm.rename_theme("old", "new")

    assert not old_dir.exists()
    assert tm.themes["new"].wallpaper.path == themes_dir / "new" / "wall.png"
    saved = json.loads((themes_dir / "new" / "theme.json").read_text())
    assert saved["wallpaper"] == {"path": "wall.png"}

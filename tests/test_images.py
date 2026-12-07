import hashlib
import os
from pathlib import Path

import pytest

from pimpmyrice.theme_utils import import_image
from pimpmyrice.utils import thumbnail_path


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

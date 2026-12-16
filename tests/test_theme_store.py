from pathlib import Path
from typing import Iterator

import pytest

from pimpmyrice.config_paths import THEMES_DIR, THUMBNAILS_DIR
from pimpmyrice.files import create_config_dirs, load_yaml
from pimpmyrice.theme_store import ThemeStore, dump_theme, read_theme, theme_from_file
from pimpmyrice.theme_utils import Mode, Theme, ThemeFile, Wallpaper
from tests.helpers import EXAMPLE, example_theme, palette


@pytest.fixture
def store() -> Iterator[ThemeStore]:
    create_config_dirs()
    store = ThemeStore()
    store.load_all()
    before = set(store.themes)
    yield store
    for name in set(store.themes) - before:
        store.delete(name)


def full_theme(name: str, light: Path) -> Theme:
    """A theme that sets every field, with a mode that has its own wallpaper."""
    theme = example_theme(
        name,
        style={"from_global": "g", "accent": "#ff0000", "nested": {"x": 1}},
        mode_style={"accent": "#00ff00"},
        tags={"b", "a"},
    )
    theme.wallpaper = Wallpaper.model_validate(
        {"path": EXAMPLE, "mode": "fit", "focus": {"x": "10%", "y": "20%"}}
    )
    theme.modes["dark"].wallpaper = theme.wallpaper
    theme.modes["light"] = Mode(
        name="light",
        palette=palette("#eeeeee"),
        wallpaper=Wallpaper(path=light),
    )
    return theme


def test_a_saved_theme_reads_back_the_same(store: ThemeStore, tmp_path: Path) -> None:
    light = tmp_path / "light.jpg"
    light.write_bytes(EXAMPLE.read_bytes() + b"light")
    name = store.save(full_theme("store_round_trip", light))
    theme_dir = THEMES_DIR / name
    first = load_yaml(theme_dir / "theme.yaml")

    loaded = store.themes[name]
    # a mode without its own wallpaper shares the theme's object
    assert loaded.modes["dark"].wallpaper is loaded.wallpaper
    light_wallpaper = loaded.modes["light"].wallpaper
    assert light_wallpaper is not None and light_wallpaper is not loaded.wallpaper
    assert loaded.wallpaper.path.parent == theme_dir
    assert light_wallpaper.path == theme_dir / "light.jpg"

    # saving what was read writes the same file again
    store.save(loaded.model_copy(deep=True), old_name=name)
    assert load_yaml(theme_dir / "theme.yaml") == first
    exclude = {"last_modified"}
    assert read_theme(theme_dir).model_dump(exclude=exclude) == loaded.model_dump(
        exclude=exclude
    )
    assert first["tags"] == ["a", "b"]
    assert "wallpaper" not in first["modes"]["dark"]
    assert first["wallpaper"] == {
        "path": EXAMPLE.name,
        "mode": "fit",
        "focus": {"x": "10%", "y": "20%"},
    }


def test_rename_moves_the_folder_and_thumbnails(store: ThemeStore) -> None:
    name = store.save(example_theme("store_old"))
    (THUMBNAILS_DIR / name).mkdir(parents=True)
    (THUMBNAILS_DIR / name / "thumb.png").write_bytes(b"x")

    theme = store.themes[name].model_copy(deep=True)
    theme.name = "store_new"
    new_name = store.save(theme, old_name=name)

    assert new_name == "store_new"
    assert set(store.themes) >= {"store_new"} and name not in store.themes
    assert not (THEMES_DIR / name).exists()
    assert (THEMES_DIR / "store_new" / "theme.yaml").is_file()
    assert (THUMBNAILS_DIR / "store_new" / "thumb.png").is_file()
    assert not (THUMBNAILS_DIR / name).exists()


def test_delete_removes_the_folder_and_thumbnails(store: ThemeStore) -> None:
    name = store.save(example_theme("store_deleted"))
    (THUMBNAILS_DIR / name).mkdir(parents=True)

    store.delete(name)

    assert name not in store.themes
    assert not (THEMES_DIR / name).exists()
    assert not (THUMBNAILS_DIR / name).exists()


def test_a_save_with_a_missing_wallpaper_changes_nothing(
    store: ThemeStore, tmp_path: Path
) -> None:
    theme = example_theme("store_missing")
    theme.wallpaper = Wallpaper(path=tmp_path / "gone.jpg")

    with pytest.raises(FileNotFoundError):
        store.save(theme)

    assert not (THEMES_DIR / "store_missing").exists()
    assert theme.name == "store_missing"


def test_theme_file_describes_what_dump_theme_writes() -> None:
    # the JSON Schema of theme.yaml content comes from ThemeFile
    derived = {"name", "path", "last_modified"}
    assert set(ThemeFile.model_fields) == set(Theme.model_fields) - derived


def test_theme_from_file_reads_dump_theme_content(tmp_path: Path) -> None:
    theme = full_theme("store_from_file", tmp_path / "light.png")
    theme.path = EXAMPLE.parent
    file = dump_theme(theme)

    read = theme_from_file(file, EXAMPLE.parent, "store_from_file")
    assert dump_theme(read) == file
    assert read.modes["dark"].wallpaper is read.wallpaper
    # the folder gives these, and the content stays as it was
    named = theme_from_file({**file, "name": "x", "path": "/y"}, EXAMPLE.parent, "z")
    assert (named.name, named.path) == ("z", EXAMPLE.parent)
    assert "name" not in file

    # a mode wallpaper of null shares the theme's
    file["modes"]["light"]["wallpaper"] = None
    read = theme_from_file(file, EXAMPLE.parent, "store_from_file")
    assert read.modes["light"].wallpaper is read.wallpaper

    with pytest.raises(Exception, match="^wallpaper: field required"):
        theme_from_file({"modes": {}}, EXAMPLE.parent, "t")
    with pytest.raises(Exception, match="^wallpaper must be a file name or a dict"):
        theme_from_file({"wallpaper": {"mode": "fit"}}, EXAMPLE.parent, "t")
    with pytest.raises(Exception, match=r"^wallpaper\.focus\.x: "):
        bad_focus = {"path": "example.jpg", "focus": {"x": "101%", "y": "50%"}}
        theme_from_file({**file, "wallpaper": bad_focus}, EXAMPLE.parent, "t")
    with pytest.raises(Exception, match=r"^modes\.light\.wallpaper\.focus\.x: "):
        light = {**file["modes"]["light"], "wallpaper": bad_focus}
        modes = {**file["modes"], "light": light}
        theme_from_file({**file, "modes": modes}, EXAMPLE.parent, "t")
    with pytest.raises(Exception, match=r"^modes\.light\.wallpaper must be a file"):
        modes = {**file["modes"], "light": {**light, "wallpaper": 5}}
        theme_from_file({**file, "modes": modes}, EXAMPLE.parent, "t")
    with pytest.raises(Exception, match=r"^modes\.dark: "):
        theme_from_file({**file, "modes": {"dark": 5}}, EXAMPLE.parent, "t")
    bad_color = dump_theme(theme)
    bad_color["modes"]["dark"]["palette"]["term"]["color3"] = "nope"
    with pytest.raises(Exception, match=r"^modes\.dark\.palette\.term\.color3: "):
        theme_from_file(bad_color, EXAMPLE.parent, "t")


def test_dump_theme_keeps_an_outside_wallpaper_absolute(tmp_path: Path) -> None:
    theme = example_theme("store_outside")
    theme.path = tmp_path
    assert dump_theme(theme)["wallpaper"] == {"path": str(EXAMPLE)}

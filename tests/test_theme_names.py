from pathlib import Path

import pytest

from pimpmyrice.theme_utils import Theme, Wallpaper, valid_theme_name


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("con", "_con"),
        ("NUL", "_nul"),
        ("com1.dark", "_com1.dark"),
        ("lpt9", "_lpt9"),
        ("console", "console"),
        ("com10", "com10"),
        ("a" * 26 + ".aux", "a" * 26 + ".aux"),
        ("aux." + "x" * 30, "_aux." + "x" * 25),
    ],
)
def test_windows_reserved_names_get_a_prefix(name: str, expected: str) -> None:
    assert valid_theme_name(name, {}) == expected


def test_reserved_name_collision_keeps_the_prefix() -> None:
    taken = Theme(path=Path(), name="_con", wallpaper=Wallpaper(path=Path("a.png")))
    assert valid_theme_name("con", {"_con": taken}) == "_con_2"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("forest.", "forest"),
        ("forest..", "forest"),
        ("...", "theme"),
        ("con." + "a" * 24 + ".x", "_con." + "a" * 24),
    ],
)
def test_trailing_dots_are_stripped(name: str, expected: str) -> None:
    assert valid_theme_name(name, {}) == expected


def test_truncated_reserved_name_does_not_alias_an_existing_theme() -> None:
    existing = "_con." + "a" * 24
    taken = Theme(path=Path(), name=existing, wallpaper=Wallpaper(path=Path("a.png")))
    name = valid_theme_name("con." + "a" * 24 + ".x", {existing: taken})
    assert name == "_con." + "a" * 23 + "_2"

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

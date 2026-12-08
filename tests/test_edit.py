from pathlib import Path

import pytest

from pimpmyrice import edit_args
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import THEMES_DIR
from pimpmyrice.files import create_config_dirs
from pimpmyrice.theme_store import ThemeStore
from tests.helpers import example_theme


def test_theme_edit_defaults_to_the_current_theme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_config_dirs()
    store = ThemeStore()
    store.load_all()
    store.save(example_theme("edit_current"))
    config = ConfigFile()
    before = (config.config.theme, config.config.mode)
    opened: list[Path] = []
    monkeypatch.setattr(edit_args, "open_editor", opened.append)
    try:
        config.save_theme_and_mode("edit_current", "dark")
        edit_args.edit("theme", None)
        config.save_theme_and_mode(None, "dark")
        with pytest.raises(Exception, match="no theme set"):
            edit_args.edit("theme", None)
    finally:
        config.save_theme_and_mode(*before)
        store.delete("edit_current")

    assert opened == [THEMES_DIR / "edit_current" / "theme.yaml"]

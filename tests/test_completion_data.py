import shutil
from typing import Iterator

import pytest

from pimpmyrice import completion_data as data
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import MODULES_DIR, PALETTES_DIR, STYLES_DIR
from pimpmyrice.files import create_config_dirs, save_yaml
from pimpmyrice.theme_store import ThemeStore
from tests.helpers import example_theme, palette, write_module


@pytest.fixture
def store() -> Iterator[ThemeStore]:
    create_config_dirs()
    store = ThemeStore()
    store.load_all()
    yield store
    for name in [n for n in store.themes if n.startswith("cd_")]:
        store.delete(name)
    for name in ("cd_on", "cd_off"):
        shutil.rmtree(MODULES_DIR / name, ignore_errors=True)
        ConfigFile().set_disabled(name, False)


def test_themes_modes_and_tags(store: ThemeStore) -> None:
    theme = example_theme("cd_nord", tags={"cold"})
    theme.modes["light"] = theme.modes["dark"].model_copy(update={"name": "light"})
    store.save(theme)
    store.save(example_theme("cd_ember", tags={"warm"}))
    ConfigFile().save_theme_and_mode("cd_nord", "light")

    assert {"cd_nord", "cd_ember"} <= set(data.themes())
    assert data.current_theme() == "cd_nord"
    assert data.modes("cd_nord") == ["dark", "light"]
    # without a theme, the current one
    assert data.modes(None) == ["dark", "light"]
    assert data.modes("cd_missing") == []
    assert data.modes("../cd_nord") == []
    assert {"cold", "warm"} <= set(data.tags())


@pytest.mark.usefixtures("store")
def test_modules_split_by_enabled_and_list_scripts() -> None:
    script = {"action": "python", "py_file_path": "apply.py", "function_name": "ok"}
    write_module("cd_on", scripts={"reload": [script]})
    write_module("cd_off")
    ConfigFile().set_disabled("cd_off", True)

    assert {"cd_on", "cd_off"} <= set(data.modules())
    assert "cd_off" in data.disabled_modules()
    assert "cd_on" not in data.disabled_modules()
    assert data.scripts("cd_on") == ["reload"]
    assert data.scripts("cd_off") == []


@pytest.mark.usefixtures("store")
def test_styles_and_palettes_are_file_names() -> None:
    save_yaml(STYLES_DIR / "cd_rounded.yaml", {"radius": 8})
    pal = palette().model_dump(mode="json")
    save_yaml(PALETTES_DIR / "cd_mono.yaml", pal)
    try:
        assert "cd_rounded" in data.styles()
        assert "cd_mono" in data.palettes()
    finally:
        (STYLES_DIR / "cd_rounded.yaml").unlink()
        (PALETTES_DIR / "cd_mono.yaml").unlink()

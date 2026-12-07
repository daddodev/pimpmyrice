import pytest

from pimpmyrice import config_file
from pimpmyrice.config_file import ConfigFile
from pimpmyrice.config_paths import CONFIG_FILE
from pimpmyrice.files import create_config_dirs, load_yaml


@pytest.fixture
def two_processes() -> tuple[ConfigFile, ConfigFile]:
    create_config_dirs()
    CONFIG_FILE.unlink(missing_ok=True)
    return ConfigFile(), ConfigFile()


def test_a_save_keeps_what_another_process_saved(
    two_processes: tuple[ConfigFile, ConfigFile],
) -> None:
    this, other = two_processes
    seen: list[list[str]] = []
    this.on_disabled_change(seen.append)

    assert other.set_disabled("off", True)
    this.save_theme_and_mode("applied", "light")

    assert load_yaml(CONFIG_FILE) == {
        "theme": "applied",
        "mode": "light",
        "disabled_modules": ["off"],
    }
    assert (this.config.theme, this.config.mode) == ("applied", "light")
    assert this.config.disabled_modules == ["off"]
    assert seen == [["off"]]


def test_set_disabled_edits_only_its_module(
    two_processes: tuple[ConfigFile, ConfigFile],
) -> None:
    this, other = two_processes
    other.set_disabled("a", True)

    assert this.set_disabled("b", True)
    assert not this.set_disabled("b", True)
    assert this.set_disabled("a", False)

    assert load_yaml(CONFIG_FILE)["disabled_modules"] == ["b"]
    assert this.config.disabled_modules == ["b"]


def test_reload_takes_the_disabled_modules_from_the_file(
    two_processes: tuple[ConfigFile, ConfigFile],
) -> None:
    this, other = two_processes
    this.config.theme = "only in memory"
    other.set_disabled("late", True)

    this.reload()

    assert this.config.disabled_modules == ["late"]
    assert this.config.theme == "only in memory"


def test_a_failed_save_leaves_memory_as_it_was(
    two_processes: tuple[ConfigFile, ConfigFile],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    this, _ = two_processes
    seen: list[list[str]] = []
    this.on_disabled_change(seen.append)

    def fail(*_: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(config_file, "save_yaml", fail)
    with pytest.raises(OSError):
        this.set_disabled("x", True)
    with pytest.raises(OSError):
        this.save_theme_and_mode("not saved", "light")

    assert this.config.model_dump() == {
        "theme": None,
        "mode": "dark",
        "disabled_modules": [],
    }
    assert seen == []

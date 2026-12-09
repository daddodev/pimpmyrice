import errno
import json
import logging
import os
import shutil
import stat
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

from pimpmyrice.config_paths import CONFIG_FILE, MODULES_DIR, STYLES_DIR, THEMES_DIR
from pimpmyrice.files import create_config_dirs, load_yaml, same_data, save_yaml
from pimpmyrice.migrations import migrate_json_to_yaml
from pimpmyrice.style_files import read_styles
from pimpmyrice.theme import ThemeManager

TRICKY_STRINGS = [
    "yes",
    "no",
    "on",
    "off",
    "y",
    "n",
    "Yes",
    "OFF",
    "~",
    "null",
    "true",
    "False",
    "1:30",
    "0o10",
    "1e3",
    "08",
    "010",
    "0x1f",
    ".inf",
    "2001-12-14",
    "#fff",
    "*a",
    "&a",
    "!tag",
    "%x",
    "@x",
    "- x",
    ": x",
    "a: b",
    "a #b",
    " leading",
    "trailing ",
    "multi\nline",
    "multi\nline\n",
    "  indented\n    lines",
    "",
    "'single'",
    '"double"',
    "{{primary.bg}}",
    "x" * 300,
]


@pytest.fixture(autouse=True)
def config_dirs() -> None:
    create_config_dirs()


def test_save_yaml_round_trip(tmp_path: Path) -> None:
    file = tmp_path / "data.yaml"
    data: dict[str, Any] = {
        "values": TRICKY_STRINGS,
        "keys": {s: s for s in TRICKY_STRINGS},
        "other": [0, 1, 1.5, 1e20, 1e-7, True, False, None, [], {}],
    }

    save_yaml(file, data)
    assert load_yaml(file) == data

    # update in place: comments of kept keys stay, removed keys go and new
    # keys are appended
    file.write_text(
        "# top comment\n"
        "keep: 1  # kept value\n"
        "drop: 2\n"
        "# about nested\n"
        "nested:\n"
        "    a: yes\n"
        "    b: x  # b comment\n"
    )
    new_data = {"keep": 1, "nested": {"a": "yes", "b": "y"}, "values": TRICKY_STRINGS}
    save_yaml(file, new_data)

    text = file.read_text()
    assert load_yaml(file) == new_data
    assert text.startswith("# top comment\n")
    assert "# kept value" in text
    assert "# about nested" in text
    assert "# b comment" in text
    assert "drop" not in text
    assert list(load_yaml(file)) == ["keep", "nested", "values"]


def test_migrate_json_to_yaml_backup_and_both_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data = {"a": "yes", "b": {"c": [1, "1:30"]}}
    json_file = tmp_path / "x.json"
    json_file.write_text(json.dumps(data))
    (tmp_path / "x.json.bak").write_text("old backup")

    migrate_json_to_yaml(tmp_path / "x.yaml")

    assert load_yaml(tmp_path / "x.yaml") == data
    assert not json_file.exists()
    assert (tmp_path / "x.json.bak").read_text() == "old backup"
    assert json.loads((tmp_path / "x.json.bak.1").read_text()) == data

    # both present for a module: module.yaml wins, module.json stays, one
    # warning
    json_file.write_text(json.dumps({"other": 1}))
    with caplog.at_level(logging.WARNING):
        migrate_json_to_yaml(tmp_path / "x.yaml", json_wins=False)
        migrate_json_to_yaml(tmp_path / "x.yaml", json_wins=False)
    assert json_file.exists()
    assert load_yaml(tmp_path / "x.yaml") == data
    assert sum(str(json_file) in r.message for r in caplog.records) == 1


def test_migrate_invalid_json_left_untouched(tmp_path: Path) -> None:
    json_file = tmp_path / "bad.json"
    json_file.write_text("{not json")

    with pytest.raises(Exception, match="bad.json"):
        migrate_json_to_yaml(tmp_path / "bad.yaml")

    assert json_file.read_text() == "{not json"
    assert not (tmp_path / "bad.yaml").exists()


@pytest.mark.asyncio
async def test_migrate_theme(caplog: pytest.LogCaptureFixture) -> None:
    tm = ThemeManager()
    await tm.generate_theme("./tests/example.jpg", name="json theme")
    theme_dir = THEMES_DIR / "json_theme"
    data = load_yaml(theme_dir / "theme.yaml")

    # a stale theme.yaml, which pimp did not read before 0.5.0, loses to
    # theme.json and moves aside without replacing an existing backup
    stale = "$schema: ../../.json_schemas/theme.json\nwallpaper: stale.jpg\n"
    (theme_dir / "theme.yaml").write_text(stale)
    (theme_dir / "theme.yaml.bak").write_text("older backup")
    old = {"$schema": "../../.json_schemas/theme.json", **data}
    old["style"] = {"bar": {"bg": "$primary.bg"}}
    (theme_dir / "theme.json").write_text(json.dumps(old, indent=4))

    with caplog.at_level(logging.WARNING):
        tm = ThemeManager()

    assert (theme_dir / "theme.yaml.bak").read_text() == "older backup"
    assert (theme_dir / "theme.yaml.bak.1").read_text() == stale
    assert any("theme.yaml.bak.1" in r.message for r in caplog.records)

    text = (theme_dir / "theme.yaml").read_text()
    assert text.startswith(
        "# yaml-language-server: $schema=../../.json_schemas/theme.json\n"
    )
    assert load_yaml(theme_dir / "theme.yaml") == {
        **data,
        "style": {"bar": {"bg": "{{primary.bg}}"}},
    }
    assert not (theme_dir / "theme.json").exists()
    assert (theme_dir / "theme.json.bak").exists()
    assert "json_theme" in tm.themes

    await tm.delete_theme("json_theme")


def test_migrate_style() -> None:
    style = {"bar": {"bg": "$primary.bg", "fg": "#ffffff"}, "gaps": 4}
    json_file = STYLES_DIR / "json_style.json"
    json_file.write_text(json.dumps(style))
    (STYLES_DIR / "broken_style.json").write_text("{")

    try:
        styles = read_styles()

        expected = {"bar": {"bg": "{{primary.bg}}", "fg": "#ffffff"}, "gaps": 4}
        assert load_yaml(STYLES_DIR / "json_style.yaml") == expected
        assert (STYLES_DIR / "json_style.json.bak").exists()
        assert "json_style" in styles
        assert (STYLES_DIR / "broken_style.json").read_text() == "{"
    finally:
        for name in ("json_style.yaml", "json_style.json.bak", "broken_style.json"):
            (STYLES_DIR / name).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_migrate_config_and_module_enabled() -> None:
    ThemeManager()
    CONFIG_FILE.unlink()
    CONFIG_FILE.with_suffix(".json").write_text(
        json.dumps({"theme": None, "mode": "light"})
    )
    module_dir = MODULES_DIR / "json_module"
    module_dir.mkdir()
    module_yaml = module_dir / "module.yaml"
    module_yaml.write_text(
        "# keep this\n"
        "enabled: false  # off for now\n"
        "# about os\n"
        "os:\n"
        "-   linux\n"
        "-   windows\n"
        "-   mac\n"
    )

    try:
        tm = ThemeManager()

        assert load_yaml(CONFIG_FILE) == {
            "theme": None,
            "mode": "light",
            "disabled_modules": ["json_module"],
        }
        assert CONFIG_FILE.with_suffix(".json.bak").exists()
        text = module_yaml.read_text()
        assert "enabled" not in text
        assert "# keep this" in text and "# about os" in text
        assert tm.mm.modules["json_module"].enabled is False
        assert tm.mm.modules["json_module"].model_dump()["enabled"] is False

        await tm.mm.set_enabled("json_module", True)
        assert load_yaml(CONFIG_FILE)["disabled_modules"] == []
        assert module_yaml.read_text() == text
        assert ThemeManager().mm.modules["json_module"].enabled is True

        await tm.mm.set_enabled("json_module", False)
        assert load_yaml(CONFIG_FILE)["disabled_modules"] == ["json_module"]

        await tm.mm.delete_module("json_module")
        assert load_yaml(CONFIG_FILE)["disabled_modules"] == []
    finally:
        CONFIG_FILE.with_suffix(".json.bak").unlink(missing_ok=True)


def test_migrate_null_json(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text("null")

    migrate_json_to_yaml(tmp_path / "config.yaml")

    assert load_yaml(tmp_path / "config.yaml") == {}
    assert (tmp_path / "config.json.bak").read_text() == "null"


@pytest.mark.parametrize("hard_links", [True, False])
def test_backup_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hard_links: bool
) -> None:
    from pimpmyrice.migrations import json_migrations

    if not hard_links:

        def no_link(*_: object, **__: object) -> None:
            raise OSError(errno.EPERM, "hard links not supported")

        monkeypatch.setattr(os, "link", no_link)

    (tmp_path / "x.json").write_text("new")
    (tmp_path / "x.json.bak").write_text("first")

    assert json_migrations._backup(tmp_path / "x.json") == tmp_path / "x.json.bak.1"
    assert (tmp_path / "x.json.bak").read_text() == "first"
    assert (tmp_path / "x.json.bak.1").read_text() == "new"
    assert not (tmp_path / "x.json").exists()

    # a backup created after the free-name check is not replaced either
    (tmp_path / "y.json").write_text("y")
    (tmp_path / "y.json.bak").write_text("raced")
    with pytest.raises(FileExistsError):
        json_migrations._rename_no_replace(tmp_path / "y.json", tmp_path / "y.json.bak")
    assert (tmp_path / "y.json.bak").read_text() == "raced"
    assert (tmp_path / "y.json").read_text() == "y"


def test_save_yaml_falls_back_to_a_fresh_dump(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    file = tmp_path / "data.yaml"

    # ruamel's YAML 1.1 reads a bare y as true, PyYAML as "y"
    file.write_text("# comment\ny: 1\nn: [y]\n")
    data: dict[Any, Any] = {"y": 2, "n": ["y"], 1: "one", "1": "string"}
    with caplog.at_level(logging.WARNING):
        save_yaml(file, data)
    assert same_data(load_yaml(file), data)
    assert "comments" in caplog.text and str(file) in caplog.text

    # updating through an alias changes both places, which no longer reads
    # back as the data
    file.write_text("a: &x [1]\nb: *x\n")
    data = {"a": [1], "b": [1, 2]}
    save_yaml(file, data)
    assert load_yaml(file) == data


def test_same_data_is_strict() -> None:
    assert same_data({1: [1.0]}, {1: [1.0]})
    assert not same_data({1: "x"}, {True: "x"})
    assert not same_data([1], [1.0])
    assert not same_data({"a": 1}, {"a": True})


def test_dropped_key_keeps_following_comments(tmp_path: Path) -> None:
    file = tmp_path / "data.yaml"
    file.write_text(
        "a: 1\n"
        "b:\n"
        "    c: 2\n"
        "drop_middle: 3  # inline, may go\n"
        "# after middle\n"
        "seq:\n"
        "-   x\n"
        "drop_last: 4\n"
        "# after last\n"
    )
    data = {"a": 1, "b": {"c": 2}, "seq": ["x"]}

    save_yaml(file, data)

    text = file.read_text()
    assert load_yaml(file) == data
    assert "# after middle" in text
    assert "# after last" in text
    assert "drop" not in text


def test_failed_migration_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pimpmyrice.migrations import json_migrations

    # NaN does not read back equal, so the YAML fails validation
    (tmp_path / "theme.json").write_text('{"a": NaN}')
    (tmp_path / "theme.yaml").write_text("stale: 1\n")
    with pytest.raises(Exception, match="theme.json"):
        migrate_json_to_yaml(tmp_path / "theme.yaml")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["theme.json", "theme.yaml"]
    assert (tmp_path / "theme.yaml").read_text() == "stale: 1\n"

    # a failure at the final rename puts the stale YAML back
    (tmp_path / "theme.json").write_text('{"a": 1}')
    rename = json_migrations._rename_no_replace

    def fail_tmp(source: Path, target: Path) -> None:
        if source.name.endswith(".tmp"):
            raise OSError("disk full")
        rename(source, target)

    monkeypatch.setattr(json_migrations, "_rename_no_replace", fail_tmp)
    with pytest.raises(Exception, match="disk full"):
        migrate_json_to_yaml(tmp_path / "theme.yaml")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["theme.json", "theme.yaml"]
    assert (tmp_path / "theme.yaml").read_text() == "stale: 1\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
@pytest.mark.parametrize(("json_mode", "yaml_mode"), [(0o600, 0o600), (0o444, 0o644)])
def test_migrated_yaml_keeps_json_permissions(
    tmp_path: Path, json_mode: int, yaml_mode: int
) -> None:
    (tmp_path / "config.json").write_text('{"theme": null}')
    os.chmod(tmp_path / "config.json", json_mode)

    migrate_json_to_yaml(tmp_path / "config.yaml")

    assert stat.S_IMODE((tmp_path / "config.yaml").stat().st_mode) == yaml_mode


def test_reappearing_json_loses_to_migrated_yaml(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    json_file = tmp_path / "base_style.json"
    json_file.write_text('{"a": 1}')
    migrate_json_to_yaml(tmp_path / "base_style.yaml")
    (tmp_path / "base_style.yaml").write_text("# edited\na: 2\n")

    # recreated, as a dotfiles manager or an old daemon would
    json_file.write_text('{"a": 1}')
    with caplog.at_level(logging.WARNING):
        migrate_json_to_yaml(tmp_path / "base_style.yaml")
        migrate_json_to_yaml(tmp_path / "base_style.yaml")

    assert (tmp_path / "base_style.yaml").read_text() == "# edited\na: 2\n"
    assert json_file.read_text() == '{"a": 1}'
    assert sum(str(json_file) in r.message for r in caplog.records) == 1


@pytest.mark.parametrize("name", ["theme", "module"])
def test_interrupted_migration_finishes(tmp_path: Path, name: str) -> None:
    # the YAML was written, but the process stopped before the JSON backup
    (tmp_path / f"{name}.json").write_text('{"$schema": "s.json", "a": [1, "y"]}')
    yaml_text = "# yaml-language-server: $schema=s.json\n\n# kept\na:\n-   1\n-   y\n"
    (tmp_path / f"{name}.yaml").write_text(yaml_text)

    migrate_json_to_yaml(tmp_path / f"{name}.yaml", json_wins=name != "module")

    assert (tmp_path / f"{name}.yaml").read_text() == yaml_text
    assert not (tmp_path / f"{name}.json").exists()
    assert (tmp_path / f"{name}.json.bak").exists()


def test_module_json_loses_to_module_yaml(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "module.json").write_text('{"os": ["linux"]}')
    (tmp_path / "module.yaml").write_text("os: [mac]\n")

    with caplog.at_level(logging.WARNING):
        migrate_json_to_yaml(tmp_path / "module.yaml", json_wins=False)

    assert (tmp_path / "module.yaml").read_text() == "os: [mac]\n"
    assert (tmp_path / "module.json").exists()
    assert "module.json" in caplog.text


MakeModule = Callable[[str, str], Path]


@pytest.fixture
def make_module() -> Iterator[MakeModule]:
    names: list[str] = []

    def make(name: str, text: str) -> Path:
        module_dir = MODULES_DIR / name
        module_dir.mkdir()
        (module_dir / "module.yaml").write_text(text)
        names.append(name)
        return module_dir

    yield make

    for name in names:
        module_dir = MODULES_DIR / name
        if module_dir.exists():
            os.chmod(module_dir, 0o755)
            shutil.rmtree(module_dir)
    if CONFIG_FILE.exists():
        config = load_yaml(CONFIG_FILE)
        config["disabled_modules"] = [
            n for n in config.get("disabled_modules") or [] if n not in names
        ]
        save_yaml(CONFIG_FILE, config)


def test_legacy_enabled_values(
    make_module: MakeModule, caplog: pytest.LogCaptureFixture
) -> None:
    for name, value in [("zero", "0"), ("off", "off"), ("no", "'no'"), ("one", "1")]:
        make_module(f"enabled_{name}", f"enabled: {value}\n")
    bad = make_module("enabled_bad", "enabled: maybe\n")

    with caplog.at_level(logging.ERROR):
        modules = ThemeManager().mm.modules

    assert not modules["enabled_zero"].enabled
    assert not modules["enabled_off"].enabled
    assert not modules["enabled_no"].enabled
    assert modules["enabled_one"].enabled
    assert "enabled_bad" not in modules
    assert str(bad / "module.yaml") in caplog.text
    assert (bad / "module.yaml").read_text() == "enabled: maybe\n"


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root"
)
def test_read_only_module_still_loads(
    make_module: MakeModule, caplog: pytest.LogCaptureFixture
) -> None:
    module_dir = make_module("read_only", "enabled: false\n")
    os.chmod(module_dir / "module.yaml", 0o444)
    os.chmod(module_dir, 0o555)

    with caplog.at_level(logging.WARNING):
        modules = ThemeManager().mm.modules

    assert not modules["read_only"].enabled
    assert "read_only" in load_yaml(CONFIG_FILE)["disabled_modules"]
    assert (module_dir / "module.yaml").read_text() == "enabled: false\n"
    assert str(module_dir / "module.yaml") in caplog.text


@pytest.mark.asyncio
async def test_config_saves_start_from_disk(
    make_module: MakeModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pimpmyrice import config_file

    make_module("rmw_a", "{}\n")
    make_module("rmw_b", "{}\n")
    stale = ThemeManager()
    other = ThemeManager()

    # an apply in a stale manager keeps what another process disabled
    await other.mm.set_enabled("rmw_a", False)
    stale.config_file.save_theme_and_mode(stale.config.theme, "light")
    assert load_yaml(CONFIG_FILE)["disabled_modules"] == ["rmw_a"]
    assert load_yaml(CONFIG_FILE)["mode"] == "light"
    assert not stale.mm.modules["rmw_a"].enabled

    # enabling and disabling from a stale manager edit only that name
    await other.mm.set_enabled("rmw_a", True)
    await stale.mm.set_enabled("rmw_b", False)
    await stale.mm.set_enabled("rmw_b", False)
    assert load_yaml(CONFIG_FILE)["disabled_modules"] == ["rmw_b"]
    assert stale.mm.modules["rmw_a"].enabled

    # a failed save leaves memory as it was
    def fail(*_: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(config_file, "save_yaml", fail)
    with pytest.raises(OSError):
        await stale.mm.set_enabled("rmw_b", True)
    assert not stale.mm.modules["rmw_b"].enabled
    assert stale.config.disabled_modules == ["rmw_b"]

    # create_module saves the disabled entry before the module exists
    with pytest.raises(OSError):
        await stale.mm.create_module("rmw_new")
    assert not (MODULES_DIR / "rmw_new").exists()


def test_load_module_reads_disabled_from_disk(make_module: MakeModule) -> None:
    daemon = ThemeManager()
    # another process disables a module the daemon has not loaded yet
    config = load_yaml(CONFIG_FILE)
    config["disabled_modules"] = [*config["disabled_modules"], "late_module"]
    save_yaml(CONFIG_FILE, config)
    module_dir = make_module("late_module", "{}\n")

    daemon.mm.load_module(module_dir)

    assert not daemon.mm.modules["late_module"].enabled
    assert "late_module" in daemon.config.disabled_modules


@pytest.mark.skipif(os.name == "nt", reason="symlinks")
@pytest.mark.parametrize("manifest", ["module.yaml", "module.json"])
def test_manifest_outside_module_folder(
    make_module: MakeModule,
    tmp_path: Path,
    manifest: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text('{"enabled": false, "run": []}\n')
    module_dir = make_module("linked_manifest", "{}\n")
    (module_dir / "module.yaml").unlink()
    (module_dir / manifest).symlink_to(elsewhere)

    with caplog.at_level(logging.ERROR):
        tm = ThemeManager()

    assert "linked_manifest" not in tm.mm.modules
    assert str(module_dir / manifest) in caplog.text
    assert elsewhere.read_text() == '{"enabled": false, "run": []}\n'
    assert sorted(os.listdir(module_dir)) == [manifest]
    assert "linked_manifest" not in load_yaml(CONFIG_FILE)["disabled_modules"]


@pytest.mark.skipif(os.name == "nt", reason="symlinks")
def test_linked_module_folder_loads(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles" / "linked_folder"
    real.mkdir(parents=True)
    (real / "module.yaml").write_text("{}\n")
    (MODULES_DIR / "linked_folder").symlink_to(real)

    try:
        assert "linked_folder" in ThemeManager().mm.modules
    finally:
        (MODULES_DIR / "linked_folder").unlink()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_migration_temp_file_starts_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[int] = []
    real_open = os.open

    def recording_open(path: Any, flags: int, mode: int = 0o777, **kw: Any) -> int:
        if str(path).endswith(".tmp"):
            created.append(mode)
        return real_open(path, flags, mode, **kw)

    monkeypatch.setattr(os, "open", recording_open)
    (tmp_path / "config.json").write_text('{"theme": null}')
    os.chmod(tmp_path / "config.json", 0o644)

    migrate_json_to_yaml(tmp_path / "config.yaml")

    assert created == [0o600]
    assert stat.S_IMODE((tmp_path / "config.yaml").stat().st_mode) == 0o644


def test_concurrent_migration_keeps_published_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pimpmyrice.files import dump_yaml

    yaml_file = tmp_path / "theme.yaml"
    (tmp_path / "theme.json").write_text('{"a": 1}')

    def other_process_migrates(*args: Any, **kwargs: Any) -> str:
        dump = dump_yaml(*args, **kwargs)
        # meanwhile another pimp migrated the file and the user edited it
        yaml_file.write_text("a: 2  # edited\n")
        (tmp_path / "theme.json").rename(tmp_path / "theme.json.bak")
        return dump

    monkeypatch.setattr(
        "pimpmyrice.migrations.json_migrations.dump_yaml", other_process_migrates
    )

    migrate_json_to_yaml(yaml_file)

    assert yaml_file.read_text() == "a: 2  # edited\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "theme.json.bak",
        "theme.yaml",
    ]


@pytest.mark.skipif(os.name == "nt", reason="hard links")
def test_interrupted_backup_link_finishes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "config.yaml").write_text("# mine\ntheme: x\n")
    (tmp_path / "config.json").write_text('{"theme": "old"}')
    # stopped after linking the backup, before unlinking the JSON
    os.link(tmp_path / "config.json", tmp_path / "config.json.bak")

    with caplog.at_level(logging.WARNING):
        migrate_json_to_yaml(tmp_path / "config.yaml")

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "config.json.bak",
        "config.yaml",
    ]
    assert (tmp_path / "config.yaml").read_text() == "# mine\ntheme: x\n"
    assert not caplog.records


@pytest.mark.parametrize("module_json", ["{broken", "[1, 2]"])
def test_broken_module_json_is_ignored(
    tmp_path: Path, module_json: str, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "module.yaml").write_text("os: [linux]\n")
    (tmp_path / "module.json").write_text(module_json)

    with caplog.at_level(logging.WARNING):
        migrate_json_to_yaml(tmp_path / "module.yaml", json_wins=False)

    assert (tmp_path / "module.yaml").read_text() == "os: [linux]\n"
    assert (tmp_path / "module.json").read_text() == module_json
    assert str(tmp_path / "module.json") in caplog.text


@pytest.mark.parametrize("manifest", ["module.yaml", "module.json"])
def test_invalid_enabled_writes_nothing(
    make_module: MakeModule, manifest: str, caplog: pytest.LogCaptureFixture
) -> None:
    # old module keys would be migrated and saved before `enabled`
    text = '{"enabled": "maybe", "run": []}\n'
    module_dir = make_module("invalid_enabled", text)
    if manifest == "module.json":
        (module_dir / "module.yaml").rename(module_dir / "module.json")

    with caplog.at_level(logging.ERROR):
        modules = ThemeManager().mm.modules

    assert "invalid_enabled" not in modules
    assert str(module_dir / manifest) in caplog.text
    assert os.listdir(module_dir) == [manifest]
    assert (module_dir / manifest).read_text() == text


@pytest.mark.asyncio
async def test_create_module_over_existing_dir(make_module: MakeModule) -> None:
    tm = ThemeManager()
    # a folder without a manifest is no module, but its name is taken
    module_dir = make_module("taken_name", "{}\n")
    (module_dir / "module.yaml").unlink()
    before = load_yaml(CONFIG_FILE)["disabled_modules"]

    with pytest.raises(Exception, match="already exists"):
        await tm.mm.create_module("taken_name")

    assert load_yaml(CONFIG_FILE)["disabled_modules"] == before
    assert os.listdir(module_dir) == []


def test_load_module_with_broken_config_keeps_registry(
    make_module: MakeModule,
) -> None:
    module_dir = make_module("kept_disabled", "{}\n")
    tm = ThemeManager()
    tm.config_file.set_disabled("kept_disabled", True)
    loaded = tm.mm.modules["kept_disabled"]
    config_text = CONFIG_FILE.read_text()
    CONFIG_FILE.write_text("disabled_modules: [unclosed\n")

    try:
        with pytest.raises(Exception):
            tm.mm.load_module(module_dir)
        assert tm.mm.modules["kept_disabled"] is loaded
        assert not loaded.enabled
    finally:
        CONFIG_FILE.write_text(config_text)

    # no config file at all means no disabled modules
    CONFIG_FILE.unlink()
    tm.mm.load_module(module_dir)
    assert tm.mm.modules["kept_disabled"].enabled


@pytest.mark.skipif(os.name == "nt", reason="hard links")
def test_backup_raced_by_another_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pimpmyrice.migrations import json_migrations

    real_link = os.link

    def link_then_other_process_finishes(
        source: Any, target: Any, **kwargs: Any
    ) -> None:
        real_link(source, target, **kwargs)
        # another pimp process backed up the same file and unlinked it
        real_link(source, tmp_path / "config.json.bak.1", **kwargs)
        os.unlink(source)

    monkeypatch.setattr(os, "link", link_then_other_process_finishes)
    (tmp_path / "config.json").write_text("{}")

    backup = json_migrations._backup(tmp_path / "config.json")

    assert backup == tmp_path / "config.json.bak"
    assert backup.read_text() == "{}"
    assert not (tmp_path / "config.json").exists()


def test_invalid_enabled_in_matching_manifests_moves_nothing(
    make_module: MakeModule, caplog: pytest.LogCaptureFixture
) -> None:
    # an interrupted migration: both manifests hold the same data
    module_dir = make_module("matching_invalid", '{"enabled": "maybe"}\n')
    (module_dir / "module.json").write_text('{"enabled": "maybe"}\n')

    with caplog.at_level(logging.ERROR):
        modules = ThemeManager().mm.modules

    assert "matching_invalid" not in modules
    assert str(module_dir / "module.json") in caplog.text
    assert sorted(os.listdir(module_dir)) == ["module.json", "module.yaml"]


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root"
)
@pytest.mark.asyncio
async def test_failed_module_create_rolls_back() -> None:
    tm = ThemeManager()
    before = load_yaml(CONFIG_FILE)["disabled_modules"]
    os.chmod(MODULES_DIR, 0o555)

    try:
        with pytest.raises(PermissionError):
            await tm.mm.create_module("read_only_parent")
    finally:
        os.chmod(MODULES_DIR, 0o755)

    assert load_yaml(CONFIG_FILE)["disabled_modules"] == before
    assert tm.config.disabled_modules == before


@pytest.mark.asyncio
async def test_module_create_failing_after_mkdir_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pimpmyrice import module_manifest

    tm = ThemeManager()
    before = load_yaml(CONFIG_FILE)["disabled_modules"]

    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(module_manifest, "write_atomic", fail)
    with pytest.raises(OSError, match="disk full"):
        await tm.mm.create_module("half_created")

    assert not os.path.lexists(MODULES_DIR / "half_created")
    assert load_yaml(CONFIG_FILE)["disabled_modules"] == before
    assert "half_created" not in tm.mm.modules

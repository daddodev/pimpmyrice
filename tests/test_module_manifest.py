from pathlib import Path
from typing import Any

import pytest

from pimpmyrice.config_paths import Os
from pimpmyrice.files import load_yaml, save_yaml
from pimpmyrice.module_manifest import load_manifest, save_manifest
from pimpmyrice.module_utils import Module

FULL: dict[str, Any] = {
    "os": ["linux", "mac"],
    "after": ["pywal"],
    "python_dependencies": ["httpx>=0.27"],
    "on_events": {
        "module_install": [
            {"action": "link", "origin": "a.conf", "destination": "~/a.conf"},
            {"action": "append", "target": "~/b.conf", "content": "x"},
        ],
        "before_theme_apply": [
            {"action": "python", "py_file_path": "pre.py", "function_name": "main"}
        ],
        "theme_apply": [
            {"action": "if_running", "program_name": "kitty"},
            {"action": "if_running", "program_name": "x", "should_be_running": False},
            {"action": "file", "target": "{{CONFIG_DIR}}/kitty/theme.conf"},
            {"action": "file", "target": "~/c", "template": "c.j2"},
            {"action": "shell", "command": "pkill -USR1 kitty"},
            {"action": "shell", "command": "swww img x", "detached": True},
        ],
        "after_theme_apply": [{"action": "shell", "command": "true"}],
    },
    "scripts": {
        "reload": [],
        "go": [{"action": "python", "py_file_path": "go.py", "function_name": "run"}],
    },
}


def round_trip(tmp_path: Path, module: Module) -> tuple[Module, dict[str, Any]]:
    module_dir = tmp_path / module.name
    module_dir.mkdir(parents=True)
    save_manifest(module, module_dir)
    saved = load_yaml(module_dir / "module.yaml")
    return load_manifest(module_dir, lambda _name: None), saved


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({}, id="defaults"),
        pytest.param(FULL, id="every field"),
        pytest.param({"os": []}, id="no os"),
    ],
)
def test_a_saved_module_loads_back_equal(tmp_path: Path, data: dict[str, Any]) -> None:
    module = Module.model_validate({**data, "name": "m"})

    loaded, _ = round_trip(tmp_path, module)

    assert loaded == module


def test_a_save_leaves_out_defaults(tmp_path: Path) -> None:
    module = Module.model_validate({**FULL, "name": "m"})
    module.enabled = False

    _, saved = round_trip(tmp_path, module)

    assert saved == FULL
    assert "name" not in saved and "enabled" not in saved
    _, saved = round_trip(tmp_path / "x", Module(name="m", os=list(Os)))
    assert saved == {}


def test_load_refuses_a_manifest_linked_outside_its_folder(tmp_path: Path) -> None:
    outside = tmp_path / "outside.yaml"
    save_yaml(outside, {})
    module_dir = tmp_path / "m"
    module_dir.mkdir()
    (module_dir / "module.yaml").symlink_to(outside)

    with pytest.raises(Exception, match="points outside its module folder"):
        load_manifest(module_dir, lambda _name: None)

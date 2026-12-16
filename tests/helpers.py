import sys
from pathlib import Path
from typing import Any

from pimpmyrice.colors import LinkPalette, Palette
from pimpmyrice.config_paths import MODULES_DIR
from pimpmyrice.files import save_yaml
from pimpmyrice.theme_utils import Mode, Theme, Wallpaper

EXAMPLE = Path(__file__).parent / "example.jpg"


class PlatformSys:
    """
    sys with another `platform`, to patch over `daemon_control.sys`. The PID
    lock in `utils` keeps reading the real sys, so it still works on
    Windows.
    """

    def __init__(self, platform: str) -> None:
        self.platform = platform

    def __getattr__(self, name: str) -> Any:
        return getattr(sys, name)


APPLY_PY = """
def ok(theme_dict):
    # module output must not reach pimp's stdout
    print("module output")


def boom(theme_dict):
    raise RuntimeError("boom")
"""


def write_module(
    name: str, function_name: str = "ok", exist_ok: bool = False, **fields: Any
) -> Path:
    """
    A module in the test home whose apply runs one function from APPLY_PY.

    Its actions stay inside the test home.
    """
    module_dir = MODULES_DIR / name
    module_dir.mkdir(parents=True, exist_ok=exist_ok)
    (module_dir / "apply.py").write_text(APPLY_PY)
    action = {
        "action": "python",
        "py_file_path": "apply.py",
        "function_name": function_name,
    }
    save_yaml(
        module_dir / "module.yaml",
        {"on_events": {"theme_apply": [action]}, **fields},
    )
    return module_dir


def palette(bg: str = "#000000") -> Palette:
    """A palette with every color the base style reads."""
    pair = {"bg": bg, "fg": "#ffffff"}
    return Palette.model_validate(
        {
            "term": {f"color{i}": "#808080" for i in range(16)},
            "normal": pair,
            "primary": pair,
            "secondary": pair,
        }
    )


def example_theme(
    name: str,
    mode_name: str = "dark",
    mode_palette: Palette | LinkPalette | None = None,
    **fields: Any,
) -> Theme:
    """A theme with one mode, `example.jpg` as wallpaper and `fields` on top."""
    wallpaper = Wallpaper(path=EXAMPLE)
    mode_style = fields.pop("mode_style", {})
    return Theme(
        path=Path(),
        name=name,
        wallpaper=wallpaper,
        modes={
            mode_name: Mode(
                name=mode_name,
                palette=mode_palette or palette(),
                wallpaper=wallpaper,
                style=mode_style,
            )
        },
        **fields,
    )

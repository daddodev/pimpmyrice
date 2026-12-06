import os
from pathlib import Path

import pytest
from pydantic import ValidationError

# This file sorts before test_theme.py, so it sets the test home first.
os.environ["PIMP_TESTING"] = "True"
os.environ.pop("XDG_CONFIG_HOME", None)
os.environ.pop("XDG_CACHE_HOME", None)
os.environ["XDG_RUNTIME_DIR"] = str(Path("./tests/files/.run").resolve())

import asyncio  # noqa: E402
import logging  # noqa: E402
from typing import Any  # noqa: E402

from pimpmyrice.config_paths import CORE_PID_FILE  # noqa: E402
from pimpmyrice.files import create_config_dirs, load_yaml, save_yaml  # noqa: E402
from pimpmyrice.module import ModuleManager  # noqa: E402
from pimpmyrice.module_utils import (  # noqa: E402
    Module,
    ModuleState,
    OnEvents,
    PythonAction,
    remove_overlay,
)
from pimpmyrice.parsers import clean_module_dump, parse_module  # noqa: E402
from pimpmyrice.utils import AttrDict, is_locked  # noqa: E402

RECORDER = """
import asyncio
import time

from pimpmyrice.logger import current_module


def log(theme_dict, event):
    with open(theme_dict["log"], "a") as f:
        f.write(f"{current_module.get()} {event} {time.monotonic()}\\n")


async def mark(theme_dict):
    log(theme_dict, "start")
    await asyncio.sleep(theme_dict["delays"].get(current_module.get(), 0))
    theme_dict["seen"] = [*theme_dict.get("seen", []), current_module.get()]
    log(theme_dict, "end")
    return theme_dict


async def record(theme_dict):
    log(theme_dict, "start " + ",".join(theme_dict.get("seen", [])))
    await asyncio.sleep(theme_dict["delays"].get(current_module.get(), 0))
    log(theme_dict, "end")


def seen(theme_dict):
    wallpaper = theme_dict.get("wallpaper", {})
    keys = [theme_dict.get("probe"), theme_dict.get("term"), wallpaper.get("path")]
    return ",".join(str(k) for k in keys)


async def restyle(theme_dict):
    log(theme_dict, "start " + seen(theme_dict))
    theme_dict["wallpaper"]["path"] = "upscaled"
    return theme_dict


async def show(theme_dict):
    log(theme_dict, "start " + seen(theme_dict))


async def fail(theme_dict):
    log(theme_dict, "start")
    raise Exception("boom")
"""


Events = list[tuple[str, str, float]]


@pytest.fixture
def recorder(tmp_path: Path) -> Path:
    path = tmp_path / "recorder.py"
    path.write_text(RECORDER)
    return path


@pytest.fixture
def mm() -> ModuleManager:
    create_config_dirs()
    manager = ModuleManager()
    manager.modules = {}
    return manager


def add(
    mm: ModuleManager,
    recorder: Path,
    name: str,
    before: str | None = None,
    apply: str | None = None,
    after_stage: str | None = None,
    after: str | list[str] | None = None,
    enabled: bool = True,
) -> None:
    def actions(fn: str | None) -> list[Any]:
        if fn is None:
            return []
        return [
            PythonAction(module_name=name, py_file_path=str(recorder), function_name=fn)
        ]

    mm.modules[name] = Module.model_validate(
        {
            "name": name,
            "enabled": enabled,
            "after": after or [],
            "on_events": OnEvents(
                before_theme_apply=actions(before),
                theme_apply=actions(apply),
                after_theme_apply=actions(after_stage),
            ),
        }
    )


def theme_dict(tmp_path: Path, **delays: float) -> AttrDict:
    return AttrDict({"log": str(tmp_path / "log"), "delays": delays})


def events(tmp_path: Path) -> Events:
    out = []
    for line in (tmp_path / "log").read_text().splitlines():
        name, *rest, t = line.split(" ")
        out.append((name, " ".join(rest), float(t)))
    return out


def starts(evs: Events) -> list[str]:
    return [name for name, event, _ in evs if event.startswith("start")]


def time_of(evs: Events, name: str, event: str) -> float:
    return next(t for n, e, t in evs if n == name and e.startswith(event))


@pytest.mark.asyncio
async def test_stage_1_and_3_follow_after_then_name(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "c", before="mark", after_stage="record")
    add(mm, recorder, "a", before="mark", after_stage="record", after=["b"])
    add(mm, recorder, "b", before="mark", after_stage="record", after=["c"])
    add(mm, recorder, "d", before="mark", after_stage="record")
    add(mm, recorder, "z", apply="record")

    states = await mm.run_modules(theme_dict(tmp_path))

    assert all(s == ModuleState.COMPLETED for s in states.values())
    evs = events(tmp_path)
    assert starts(evs)[:4] == ["c", "b", "a", "d"]
    # Stage 1 passes its theme_dict on; stages 2 and 3 get the final one.
    assert ("z", "start c,b,a,d") in [(n, e) for n, e, _ in evs]
    stage_3 = [(n, e) for n, e, _ in evs if e.startswith("start ")][1:]
    assert stage_3 == [(n, "start c,b,a,d") for n in ["c", "b", "a", "d"]]


@pytest.mark.asyncio
async def test_each_stage_orders_only_its_own_modules(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "alpha", before="mark", after=["zulu"])
    add(mm, recorder, "beta", before="mark")
    add(mm, recorder, "zulu", apply="record")

    await mm.run_modules(theme_dict(tmp_path))

    assert starts(events(tmp_path)) == ["alpha", "beta", "zulu"]


@pytest.mark.asyncio
async def test_stage_3_orders_only_modules_still_running(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "alpha", after_stage="record", after=["zulu"])
    add(mm, recorder, "beta", after_stage="record")
    add(mm, recorder, "zulu", before="fail", after_stage="record")

    states = await mm.run_modules(theme_dict(tmp_path))

    assert states["zulu"] == ModuleState.FAILED
    assert starts(events(tmp_path)) == ["zulu", "alpha", "beta"]


@pytest.mark.asyncio
async def test_stage_2_waits_for_after_only(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "slow", apply="record")
    add(mm, recorder, "dependent", apply="record", after=["slow"])
    add(mm, recorder, "other", apply="record")

    await mm.run_modules(theme_dict(tmp_path, slow=0.3, other=0.3))

    evs = events(tmp_path)
    assert time_of(evs, "dependent", "start") >= time_of(evs, "slow", "end")
    # "other" runs alongside "slow" instead of after it.
    assert time_of(evs, "other", "start") < time_of(evs, "slow", "end")


@pytest.mark.asyncio
async def test_failed_dependency_lets_dependent_run(
    mm: ModuleManager,
    recorder: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    add(mm, recorder, "broken", apply="fail")
    add(mm, recorder, "dependent", apply="record", after=["broken"])

    with caplog.at_level(logging.WARNING):
        states = await mm.run_modules(theme_dict(tmp_path))

    assert states == {
        "broken": ModuleState.FAILED,
        "dependent": ModuleState.COMPLETED,
    }
    assert 'module "broken" failed, running "dependent" anyway' in caplog.text


@pytest.mark.asyncio
async def test_failed_stage_1_skips_later_stages(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "broken", before="fail", apply="record")
    add(mm, recorder, "dependent", before="mark", after=["broken"])

    states = await mm.run_modules(theme_dict(tmp_path))

    assert states["broken"] == ModuleState.FAILED
    assert starts(events(tmp_path)) == ["broken", "dependent"]


@pytest.mark.asyncio
async def test_missing_disabled_and_idle_dependencies_count_as_done(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "off", apply="record", enabled=False)
    add(mm, recorder, "late", after_stage="record")
    add(mm, recorder, "excluded", apply="record")
    add(
        mm,
        recorder,
        "dependent",
        apply="record",
        after=["missing", "off", "late", "excluded"],
    )

    states = await asyncio.wait_for(
        mm.run_modules(theme_dict(tmp_path), exclude_modules=["excluded"]),
        timeout=5,
    )

    assert states["dependent"] == ModuleState.COMPLETED
    assert starts(events(tmp_path)) == ["dependent", "late"]


@pytest.mark.asyncio
async def test_cycle_fails_before_any_module_runs(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "first", before="mark")
    add(mm, recorder, "a", apply="record", after=["b"])
    add(mm, recorder, "b", apply="record", after=["a"])

    with pytest.raises(Exception, match=r'modules "a, b" form a cycle'):
        await mm.run_modules(theme_dict(tmp_path))

    assert not (tmp_path / "log").exists()
    assert not is_locked(CORE_PID_FILE)[0]


@pytest.mark.asyncio
async def test_cycle_outside_the_run_is_ignored(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "a", apply="record", after=["b"])
    add(mm, recorder, "b", apply="record", after=["a"], enabled=False)

    states = await mm.run_modules(theme_dict(tmp_path))

    assert states["a"] == ModuleState.COMPLETED


@pytest.mark.asyncio
async def test_reload_during_run_uses_modules_from_start(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "first", before="mark")
    add(mm, recorder, "a", apply="record")
    add(mm, recorder, "b", apply="record", after=["a"])

    run = asyncio.create_task(mm.run_modules(theme_dict(tmp_path, first=0.2)))
    await asyncio.sleep(0.05)
    # A reload while stage 1 runs would otherwise form a cycle with "b".
    add(mm, recorder, "a", apply="record", after=["b"])
    states = await asyncio.wait_for(run, timeout=5)

    assert states["b"] == ModuleState.COMPLETED
    assert starts(events(tmp_path)) == ["first", "a", "b"]


@pytest.mark.asyncio
async def test_summary_counts_modules_removed_during_run(
    mm: ModuleManager,
    recorder: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    add(mm, recorder, "first", before="mark")
    add(mm, recorder, "gone", apply="record")
    add(mm, recorder, "idle", enabled=False)

    with caplog.at_level(logging.INFO):
        run = asyncio.create_task(mm.run_modules(theme_dict(tmp_path, first=0.2)))
        await asyncio.sleep(0.05)
        del mm.modules["gone"]
        await asyncio.wait_for(run, timeout=5)

    assert "3 modules finished" in caplog.text
    assert "2 completed, 1 skipped, 0 failed" in caplog.text


@pytest.mark.asyncio
async def test_cancel_stops_waiting_dependents(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "slow", apply="record")
    add(mm, recorder, "dependent", apply="record", after=["slow"])

    run = asyncio.create_task(mm.run_modules(theme_dict(tmp_path, slow=30)))
    for _ in range(100):
        if (tmp_path / "log").exists():
            break
        await asyncio.sleep(0.01)
    run.cancel()

    with pytest.raises(asyncio.CancelledError):
        await run

    assert starts(events(tmp_path)) == ["slow"]
    assert not is_locked(CORE_PID_FILE)[0]
    assert asyncio.all_tasks() == {asyncio.current_task()}


def write_module(tmp_path: Path, name: str, data: dict[str, Any]) -> Path:
    module_dir = tmp_path / name
    module_dir.mkdir()
    save_yaml(module_dir / "module.yaml", data)
    return module_dir


def test_leading_wait_for_migrates_to_after(tmp_path: Path) -> None:
    shell = {"action": "shell", "command": "true"}
    module_dir = write_module(
        tmp_path,
        "pywalfox",
        {
            "after": ["hyprland"],
            "on_events": {
                "theme_apply": [
                    {"action": "wait_for", "module": "pywal", "timeout": 5},
                    {"action": "wait_for", "module": "hyprland"},
                    shell,
                ],
                "after_theme_apply": [{"action": "wait_for", "module": "pywal"}],
                "before_theme_apply": [{"action": "wait_for", "module": "swww"}],
            },
        },
    )

    module = parse_module(module_dir)

    assert module.after == ["hyprland", "pywal", "swww"]
    assert load_yaml(module_dir / "module.yaml") == {
        "after": ["hyprland", "pywal", "swww"],
        "on_events": {"theme_apply": [shell]},
    }


def test_late_wait_for_fails_to_load(tmp_path: Path) -> None:
    module_dir = write_module(
        tmp_path,
        "waybar",
        {
            "on_events": {
                "theme_apply": [
                    {"action": "shell", "command": "true"},
                    {"action": "wait_for", "module": "hyprland"},
                ]
            }
        },
    )

    with pytest.raises(Exception, match=r'"hyprland".*under "after:"'):
        parse_module(module_dir)


def test_wait_for_in_unrun_hooks_is_dropped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    shell = {"action": "shell", "command": "true"}
    module_dir = write_module(
        tmp_path,
        "pywalfox",
        {
            "on_events": {
                "theme_applied": [{"action": "wait_for", "module": "pywal"}, shell],
                "themes_changed": [{"action": "wait_for", "module": "pywal"}],
            }
        },
    )

    with caplog.at_level(logging.INFO):
        module = parse_module(module_dir)

    assert module.after == []
    assert load_yaml(module_dir / "module.yaml") == {
        "on_events": {"theme_applied": [shell]}
    }
    assert 'removing "wait_for" from "themes_changed"' in caplog.text


def test_wait_for_in_unknown_hook_is_not_migrated(tmp_path: Path) -> None:
    data = {"on_events": {"bogus": [{"action": "wait_for", "module": "pywal"}]}}
    module_dir = write_module(tmp_path, "pywalfox", data)

    with pytest.raises(ValidationError, match="bogus"):
        parse_module(module_dir)

    assert load_yaml(module_dir / "module.yaml") == data


@pytest.mark.parametrize(
    "after", [3, {"name": "hyprland"}, ["hyprland", 1], {"hyprland": None}]
)
def test_wait_for_with_invalid_after_is_not_migrated(
    tmp_path: Path, after: Any
) -> None:
    data = {
        "after": after,
        "on_events": {"theme_apply": [{"action": "wait_for", "module": "pywal"}]},
    }
    module_dir = write_module(tmp_path, "pywalfox", data)

    with pytest.raises(ValidationError, match="after"):
        parse_module(module_dir)

    assert load_yaml(module_dir / "module.yaml") == data


def test_single_string_after_is_a_list(tmp_path: Path) -> None:
    module_dir = write_module(
        tmp_path,
        "pywalfox",
        {
            "after": "pywal",
            "on_events": {"theme_apply": [{"action": "shell", "command": "true"}]},
        },
    )

    module = parse_module(module_dir)

    assert module.after == ["pywal"]
    assert clean_module_dump(module.model_dump(mode="json", exclude_defaults=True))[
        "after"
    ] == ["pywal"]


def test_wait_for_migrates_into_single_string_after(tmp_path: Path) -> None:
    shell = {"action": "shell", "command": "true"}
    module_dir = write_module(
        tmp_path,
        "pywalfox",
        {
            "after": "hyprland",
            "on_events": {
                "theme_apply": [
                    {"action": "wait_for", "module": "hyprland"},
                    {"action": "wait_for", "module": "pywal"},
                    shell,
                ]
            },
        },
    )

    module = parse_module(module_dir)

    assert module.after == ["hyprland", "pywal"]
    assert load_yaml(module_dir / "module.yaml") == {
        "after": ["hyprland", "pywal"],
        "on_events": {"theme_apply": [shell]},
    }


@pytest.mark.asyncio
async def test_single_string_after_orders_stage_1(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "alpha", before="mark", after="beta")
    add(mm, recorder, "beta", before="mark")

    await mm.run_modules(theme_dict(tmp_path))

    assert starts(events(tmp_path)) == ["beta", "alpha"]


def styled_theme_dict(tmp_path: Path) -> AttrDict:
    return AttrDict(
        {
            **theme_dict(tmp_path),
            "term": "foot",
            "wallpaper": {"path": "original"},
            "modules_styles": {
                "first": {
                    "probe": "first-only",
                    "term": "kitty",
                    "wallpaper": {"path": "styled"},
                }
            },
        }
    )


@pytest.mark.asyncio
async def test_stage_1_style_entry_does_not_leak(
    mm: ModuleManager, recorder: Path, tmp_path: Path
) -> None:
    add(mm, recorder, "first", before="restyle")
    add(mm, recorder, "second", before="show", after=["first"])
    add(mm, recorder, "third", apply="show")

    states = await mm.run_modules(styled_theme_dict(tmp_path))

    assert all(s == ModuleState.COMPLETED for s in states.values())
    assert [(n, e) for n, e, _ in events(tmp_path)] == [
        ("first", "start first-only,kitty,styled"),
        # The overlay values go, the module's wallpaper change stays.
        ("second", "start None,foot,upscaled"),
        ("third", "start None,foot,upscaled"),
    ]


@pytest.mark.asyncio
async def test_stage_1_export_drops_style_entry(recorder: Path, tmp_path: Path) -> None:
    module = Module.model_validate(
        {
            "name": "first",
            "on_events": OnEvents(
                before_theme_apply=[
                    PythonAction(
                        module_name="first",
                        py_file_path=str(recorder),
                        function_name="restyle",
                    )
                ]
            ),
        }
    )
    td = styled_theme_dict(tmp_path)

    result = await module.execute_before_theme_apply(td, out_dir=tmp_path / "out")

    assert result == td
    assert result is not td


def test_remove_overlay_keeps_only_later_changes() -> None:
    base = AttrDict({"a": 1, "b": {"x": 1, "y": 2}, "c": 3, "keep": 0})
    overlay = {"a": 10, "b": {"x": 10, "z": 10}, "new": {"deep": 1}, "c": {"n": 1}}
    result = base + overlay
    result["a"] = 99

    remove_overlay(result, base, overlay)

    assert result == {"a": 99, "b": {"x": 1, "y": 2}, "c": 3, "keep": 0}

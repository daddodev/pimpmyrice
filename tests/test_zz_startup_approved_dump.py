"""Temporary: print the runner's StartupApproved values into the CI log."""

import subprocess
import sys
import warnings

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_dump_startup_approved() -> None:
    root = r"Software\Microsoft\Windows\CurrentVersion"
    for hive in ("HKCU", "HKLM"):
        for key in (
            rf"{root}\Explorer\StartupApproved\Run",
            rf"{root}\Explorer\StartupApproved\Run32",
            rf"{root}\Explorer\StartupApproved\StartupFolder",
            rf"{root}\Run",
        ):
            shown = subprocess.run(
                ["reg", "query", rf"{hive}\{key}"], capture_output=True, text=True
            )
            warnings.warn(f"STARTUP DUMP {hive}\\{key}: {shown.stdout}{shown.stderr}")

from pathlib import Path

from pimpmyrice.daemon.api_schema import render

SCHEMA_FILE = Path(__file__).parent.parent / "schemas" / "api-v1.json"


def test_the_committed_schema_is_current() -> None:
    assert SCHEMA_FILE.read_text(encoding="utf-8") == render(), (
        "schemas/api-v1.json differs from the models; write it again with "
        "`uv run python -m pimpmyrice.daemon.api_schema > schemas/api-v1.json`"
    )

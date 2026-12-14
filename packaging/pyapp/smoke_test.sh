#!/usr/bin/env bash
# Check a PyApp executable: pimp runs, the daemon starts, takes commands and
# stops, and the daemon installs a module's python_dependencies with the uv the
# executable bundles. toml is not in uv.lock, so the executable lacks it. The
# script also checks that PYAPP holds the executable's path.
# Run it from an empty folder: PIMP_TESTING keeps pimp's files in ./tests/files.
# Usage: smoke_test.sh <pimp> <free port>
set -euxo pipefail

pimp=$1
port=$2
export PIMP_TESTING=1

"$pimp" --help >/dev/null
"$pimp" info

"$pimp" module create smoke
manifest=$(find tests/files -path '*/modules/smoke/module.yaml')
module=$(dirname "$manifest")
cat >"$manifest" <<'EOF'
python_dependencies:
    - toml
scripts:
    check:
        - action: python
          py_file_path: check.py
          function_name: main
EOF
cat >"$module/check.py" <<'EOF'
import os
from pathlib import Path

import toml


def main(tm, script_args):
    pyapp = os.environ.get("PYAPP", "")
    if not os.path.isfile(pyapp) or not os.path.samefile(pyapp, script_args[0]):
        raise Exception(f"PYAPP is {pyapp!r}, expected {script_args[0]!r}")
    Path(__file__).with_name("check.toml").write_text(toml.dumps({"ok": True}))
EOF

# A failed step leaves the test daemon running; stop it and keep the status.
# On success the last line has stopped it already.
teardown() {
    status=$?
    if [ "$status" -ne 0 ]; then
        "$pimp" daemon stop || true
    fi
    exit "$status"
}
trap teardown EXIT

"$pimp" daemon start --detach --port "$port" --no-tray
"$pimp" daemon status
# these run in the daemon
"$pimp" theme list
"$pimp" module script smoke check "$pimp"
grep -qx 'ok = true' "$module/check.toml"
"$pimp" daemon stop

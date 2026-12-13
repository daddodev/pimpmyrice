#!/usr/bin/env bash
# Check an installed .rpm or .deb: the bundled libraries are there, the systemd
# user unit is installed and enabled, pimp runs, and the daemon starts, takes a
# command and stops. Run it in a clean container after installing the package
# with its recommended packages.
set -euxo pipefail

python3 - <<'EOF'
import importlib.util
import sys

vendor = "/usr/share/pimpmyrice/vendor"
sys.path.insert(0, vendor)
for name in ("cyclopts", "rich_rst", "textual_image"):
    spec = importlib.util.find_spec(name)
    assert spec and spec.origin and spec.origin.startswith(vendor), name
EOF

test -f /usr/lib/systemd/user/pimpmyrice.service
# the package enables it for every user
test -L /etc/systemd/user/graphical-session.target.wants/pimpmyrice.service

pimp --help >/dev/null
pimp completions print bash >/dev/null
pimp info

pimp daemon start --detach --no-tray
pimp daemon status
# runs in the daemon
pimp theme list
pimp daemon stop

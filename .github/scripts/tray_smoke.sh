#!/usr/bin/env bash
# Start a test daemon with the tray on, check that the tray started, and stop
# the daemon cleanly.
#
# On Linux, run it inside `dbus-run-session`. That session has no
# StatusNotifierWatcher, so the tray waits for a host, and the script clicks
# "Stop server" over D-Bus as a host would. On macOS and Windows the runner's
# desktop shows the tray, as in traykit's own CI, and `pimp daemon stop` stops
# the daemon.
#
# Run it from an empty folder: PIMP_TESTING keeps pimp's files in ./tests/files.
# Usage: tray_smoke.sh <pimp> <free port>
set -euxo pipefail

pimp=$1
port=$2
export PIMP_TESTING=1

running() { "$pimp" --json daemon status | tee status.json | grep -q '"running": true'; }

teardown() {
    status=$?
    if [ "$status" -ne 0 ]; then
        "$pimp" daemon stop || true
    fi
    find tests/files -name daemon.log -exec cat {} + || true
    exit "$status"
}
trap teardown EXIT

# -v logs the debug lines that this script looks for
"$pimp" -v daemon start --detach --port "$port"
log=$(find tests/files -name daemon.log)
running
grep -F "the tray icon started" "$log"

# what traykit logs once it removed the icon, after the server finished
case "$RUNNER_OS" in
Linux) tray_stopped="stopped org.kde.StatusNotifierItem-" ;;
macOS) tray_stopped="the tray helper exited" ;;
Windows) tray_stopped="removed the tray icon" ;;
esac

case "$RUNNER_OS" in
Linux)
    # the daemon's own pid names its StatusNotifierItem
    pid=$(sed -n 's/.*"pid": \([0-9]*\).*/\1/p' status.json)
    item=org.kde.StatusNotifierItem-$pid-1
    # `--` before the call, so that -1 is not an option
    menu() {
        busctl --address="$DBUS_SESSION_BUS_ADDRESS" --json=short \
            -- call "$item" /MenuBar com.canonical.dbusmenu "$@"
    }
    menu GetLayout iias 0 -1 0 | tee layout.json
    labels=$(jq -c '[.data[1][2][].data[1] | {(.label.data): .enabled.data}] | add' layout.json)
    # the runner has no app, so "Open GUI" is greyed out
    test "$labels" = '{"Open GUI":false,"Stop server":true}'
    id=$(jq '.data[1][2][].data | select(.[1].label.data == "Stop server") | .[0]' layout.json)
    menu Event isvu "$id" clicked s "" 0
    ;;
macOS)
    pgrep -fl traykit._macos_helper
    "$pimp" daemon stop
    ;;
Windows)
    grep -F "added the tray icon" "$log"
    # through POST /v1/shutdown; TerminateProcess would log neither line below
    "$pimp" daemon stop
    ;;
esac

# a clean stop: uvicorn finished, then the tray went
for _ in $(seq 100); do
    if grep -qF "$tray_stopped" "$log"; then break; fi
    sleep 0.1
done
grep -F "Finished server process" "$log"
grep -F "$tray_stopped" "$log"
if running; then exit 1; fi
if grep -n -e Traceback -e ERROR "$log"; then exit 1; fi
if [ "$RUNNER_OS" = macOS ] && pgrep -fl traykit._macos_helper; then exit 1; fi

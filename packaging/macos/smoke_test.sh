#!/usr/bin/env bash
# Check the macOS installer on a throwaway machine. It installs once with
# "Start the daemon at login" deselected: pimp lands in /usr/local/bin as
# root, a new login shell finds it, and no LaunchAgent appears. Then again
# with the default choices, which load the agent for the runner's own user,
# outside PIMP_TESTING, as on a user's Mac. Last, the removal steps in
# agents_docs/release.md leave nothing behind. Needs passwordless sudo and a
# user logged in at the console.
# Usage: smoke_test.sh <.pkg>
set -euxo pipefail

pkg=$1
id=com.pimpmyrice.pimp
login_id=com.pimpmyrice.pimp.login
bin=/usr/local/bin/pimp
label=com.pimpmyrice.daemon
target="gui/$(id -u)/$label"
plist=~/Library/LaunchAgents/$label.plist
work=$(mktemp -d)

# Undo the install whatever failed, best effort, and keep the status. On
# success the removal steps below have done it already.
cleanup() {
    status=$?
    set +e
    if [ -x "$bin" ]; then
        "$bin" daemon disable
    fi
    if launchctl print "$target" >/dev/null 2>&1; then
        launchctl bootout "$target"
    fi
    rm -f "$plist"
    sudo rm -f "$bin"
    for receipt in "$id" "$login_id"; do
        if pkgutil --pkgs | grep -qx "$receipt"; then
            sudo pkgutil --forget "$receipt"
        fi
    done
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

# The distribution has the arm64 check, the login choice and the conclusion.
pkgutil --expand "$pkg" "$work/pkg"
dist=$work/pkg/Distribution
grep -q 'hostArchitectures="arm64"' "$dist"
grep -q "choice id=\"$login_id\" start_selected=\"true\"" "$dist"
grep -q 'conclusion file="conclusion.html"' "$dist"
grep -q 'pimp daemon enable' "$work/pkg/Resources/conclusion.html"
test -x "$work/pkg/login.pkg/Scripts/postinstall"

# A browser marks downloads with com.apple.quarantine. Installer must not
# carry it to pimp, or Gatekeeper would block the unsigned executable.
xattr -w com.apple.quarantine "0081;$(printf %x "$(date +%s)");Safari;" "$pkg"

before=""
if [ -d /usr/local/bin ]; then before=$(stat -f '%Su:%Sg %Lp' /usr/local/bin); fi
# the postinstall enables the daemon for this user
test "$(stat -f%Su /dev/console)" = "$(id -un)"

# 1. Without login start.
cat >"$work/no-login.xml" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<array>
    <dict>
        <key>attributeSetting</key>
        <integer>0</integer>
        <key>choiceAttribute</key>
        <string>selected</string>
        <key>choiceIdentifier</key>
        <string>$login_id</string>
    </dict>
</array>
</plist>
XML
installer -pkg "$pkg" -target / -showChoicesAfterApplyingChangesXML "$work/no-login.xml"
sudo installer -pkg "$pkg" -target / -applyChoiceChangesXML "$work/no-login.xml"

pkgutil --pkgs | grep -qx "$id"
# a package without files leaves no receipt
if pkgutil --pkgs | grep -qx "$login_id"; then
    echo "the login package left a receipt"; exit 1
fi
test "$(pkgutil --files "$id")" = pimp
test -x "$bin"
test "$(stat -f '%Su:%Sg %Lp' "$bin")" = "root:wheel 755"
if xattr "$bin" | grep -q com.apple.quarantine; then
    echo "pimp is quarantined"; exit 1
fi
# Installing must leave an existing /usr/local/bin as it was.
if [ -n "$before" ]; then
    test "$(stat -f '%Su:%Sg %Lp' /usr/local/bin)" = "$before"
fi
if launchctl print "$target" || [ -e "$plist" ]; then
    echo "the deselected choice loaded the agent"; exit 1
fi

# A new login shell builds PATH from /etc/paths, as Terminal does.
mkdir "$work/home"
found=$(cd "$work/home" && env -i HOME="$HOME" PIMP_TESTING=1 /bin/zsh -l -c 'command -v pimp')
test "$found" = "$bin"
(cd "$work/home" && env -i HOME="$HOME" PIMP_TESTING=1 /bin/zsh -l -c 'pimp info')
# PyApp unpacked Python for the user who ran pimp, not root.
find "$HOME/Library/Application Support/pyapp" -maxdepth 3

# AirPlay Receiver can hold port 5000, and the runner has no use for a tray.
python=$(echo "$HOME/Library/Application Support/pyapp/pimpmyrice"/*/*/python/bin/python3)
config=$(env -u PIMP_TESTING "$python" -c 'from pimpmyrice.config_paths import CONFIG_FILE; print(CONFIG_FILE)')
mkdir -p "$(dirname "$config")"
printf 'daemon:\n  port: 5123\n  tray: false\n' >"$config"

# 2. With the default choices, over the first install.
sudo installer -pkg "$pkg" -target /
grep 'pimpmyrice: ' /var/log/install.log
grep -q "pimpmyrice: the daemon starts at login for $(id -un)" /var/log/install.log
launchctl print "$target"
test "$(plutil -extract ProgramArguments.3 raw "$plist")" = "$bin"
# the daemon's PATH lacks the Python PyApp unpacked for the postinstall's pimp
agent_path=$(plutil -extract EnvironmentVariables.PATH raw "$plist")
case "$agent_path" in
*pyapp/pimpmyrice/*) echo "the agent's PATH holds PyApp's Python"; exit 1 ;;
esac
"$bin" --json daemon status | tee "$work/status.json"
jq -e '.running and .login and .port == 5123' "$work/status.json"
"$bin" theme list

# 3. The removal steps from agents_docs/release.md.
"$bin" daemon disable
sudo rm "$bin"
sudo pkgutil --forget "$id"
if pkgutil --pkgs | grep -q com.pimpmyrice; then
    echo "a receipt is still there"; exit 1
fi
if launchctl print "$target" || [ -e "$plist" ]; then
    echo "the agent is still there"; exit 1
fi
test ! -e "$bin"

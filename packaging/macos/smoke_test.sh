#!/usr/bin/env bash
# Check the macOS installer on a throwaway machine: it installs pimp in
# /usr/local/bin as root, a new login shell finds it, and the removal steps in
# agents_docs/release.md leave nothing behind. Needs passwordless sudo.
# Usage: smoke_test.sh <.pkg>
set -euxo pipefail

pkg=$1
id=com.pimpmyrice.pimp
bin=/usr/local/bin/pimp

# The conclusion page carries the daemon hint.
expanded=$(mktemp -d)/pkg
pkgutil --expand "$pkg" "$expanded"
grep -q 'conclusion file="conclusion.html"' "$expanded/Distribution"
grep -q 'hostArchitectures="arm64"' "$expanded/Distribution"
grep -q 'pimp daemon enable' "$expanded/Resources/conclusion.html"

# A browser marks downloads with com.apple.quarantine. Installer must not
# carry it to pimp, or Gatekeeper would block the unsigned executable.
xattr -w com.apple.quarantine "0081;$(printf %x "$(date +%s)");Safari;" "$pkg"

before=""
if [ -d /usr/local/bin ]; then before=$(stat -f '%Su:%Sg %Lp' /usr/local/bin); fi

sudo installer -pkg "$pkg" -target /

pkgutil --pkgs | grep -qx "$id"
pkgutil --files "$id"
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

# A new login shell builds PATH from /etc/paths, as Terminal does.
home=$(mktemp -d)
found=$(cd "$home" && env -i HOME="$HOME" PIMP_TESTING=1 /bin/zsh -l -c 'command -v pimp')
test "$found" = "$bin"
(cd "$home" && env -i HOME="$HOME" PIMP_TESTING=1 /bin/zsh -l -c 'pimp info')
# PyApp unpacked Python for the user who ran pimp, not root.
find "$HOME/Library/Application Support/pyapp" -maxdepth 3

# The removal steps from agents_docs/release.md.
sudo rm "$bin"
sudo pkgutil --forget "$id"
if pkgutil --pkgs | grep -qx "$id"; then
    echo "the receipt is still there"; exit 1
fi
test ! -e "$bin"

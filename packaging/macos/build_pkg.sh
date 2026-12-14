#!/usr/bin/env bash
# Build the unsigned macOS installer: pkgbuild packs pimp for /usr/local/bin,
# and login/postinstall in a package without files, for the "Start the daemon
# at login" choice. productbuild wraps both with distribution.xml, which adds
# the arm64-only check, that choice and the conclusion page.
# Usage: build_pkg.sh <pimp executable> <version> <output .pkg>
set -euo pipefail

pimp=$1
version=$2
out=$3
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir "$work/root" "$work/packages"
cp "$pimp" "$work/root/pimp"
chmod 755 "$work/root" "$work/root/pimp"

pkgbuild \
    --root "$work/root" \
    --install-location /usr/local/bin \
    --identifier com.pimpmyrice.pimp \
    --version "$version" \
    --ownership recommended \
    "$work/packages/pimp.pkg"

pkgbuild \
    --nopayload \
    --scripts "$here/login" \
    --identifier com.pimpmyrice.pimp.login \
    --version "$version" \
    "$work/packages/login.pkg"

sed "s/@VERSION@/$version/g" "$here/distribution.xml" >"$work/distribution.xml"

productbuild \
    --distribution "$work/distribution.xml" \
    --package-path "$work/packages" \
    --resources "$here/resources" \
    "$out"

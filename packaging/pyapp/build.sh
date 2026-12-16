#!/usr/bin/env bash
# Build the PyApp executable for one target: python-build-standalone with the
# wheel and uv.lock's daemon extra inside, embedded in PyApp. pyapp.yaml runs
# it, and so does the app's bundle workflow, so both ship the same pimp.
# Needs uv, curl and cargo on PATH; on Windows, Git Bash.
# Usage: build.sh <target triple> <wheel> <output executable>
set -euo pipefail

PYAPP_VERSION=0.31.0

target=$1
wheel=$(realpath "$2")
out=$3
here=$(cd "$(dirname "$0")" && pwd)
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT

(cd "$here/../.." && uv export --frozen --no-dev --extra daemon \
    --no-emit-project --no-header -o "$build/requirements.txt")
uv run --no-project --python 3.14 python "$here/build_distribution.py" \
    "$target" "$build/requirements.txt" "$wheel" "$build/python.tar.zst"

archive=$build/python.tar.zst
if [[ $target == *windows* ]]; then
    archive=$(cygpath -m "$archive")
    python='python\python.exe'
    site_packages='python\Lib\site-packages'
    exe=pyapp.exe
else
    python=python/bin/python3
    site_packages=python/lib/python3.12/site-packages
    exe=pyapp
fi

# PYAPP_SKIP_INSTALL: nothing installs or downloads at runtime, the archive
# holds it all. PYAPP_FULL_ISOLATION: each version unpacks its own copy, so
# clearing PyApp's cache breaks nothing. PYAPP_PASS_LOCATION: PYAPP holds the
# executable's path instead of 1, so pimp can name the executable, not this
# version's unpacked Python.
PYAPP_PROJECT_NAME=pimpmyrice \
    PYAPP_PROJECT_VERSION=$(basename "$wheel" | cut -d- -f2) \
    PYAPP_EXEC_SPEC=pimpmyrice.__main__:main \
    PYAPP_PYTHON_VERSION=3.12 \
    PYAPP_DISTRIBUTION_PATH=$archive \
    PYAPP_DISTRIBUTION_PYTHON_PATH=$python \
    PYAPP_DISTRIBUTION_SITE_PACKAGES_PATH=$site_packages \
    PYAPP_SKIP_INSTALL=1 \
    PYAPP_FULL_ISOLATION=1 \
    PYAPP_PASS_LOCATION=1 \
    cargo install pyapp --version "$PYAPP_VERSION" --locked --root "$build/pyapp"

mkdir -p "$(dirname "$out")"
cp "$build/pyapp/bin/$exe" "$out"

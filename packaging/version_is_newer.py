"""
Exit 0 when NEW is newer than every PUBLISHED version, 1 otherwise.

Usage: python3 packaging/version_is_newer.py NEW [PUBLISHED...]

Versions follow the release tags: X.Y.Z, optionally with aN, bN or rcN.
A distro release suffix such as "-1" (AUR) or "-1.fc41" (COPR) is ignored.
`sort -V` cannot be used because it ranks 0.5.0rc1 above 0.5.0.
"""

import re
import sys

VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$")
PHASES = {"a": 0, "b": 1, "rc": 2}
FINAL = 3


def version_key(version: str) -> tuple[int, int, int, int, int]:
    match = VERSION_RE.match(version.split("-", 1)[0])
    if not match:
        sys.exit(f'unsupported version "{version}"')
    major, minor, patch, phase, number = match.groups()
    return (
        int(major),
        int(minor),
        int(patch),
        PHASES[phase] if phase else FINAL,
        int(number) if number else 0,
    )


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("usage: version_is_newer.py NEW [PUBLISHED...]")

    new, published = sys.argv[1], [v for v in sys.argv[2:] if v]
    new_key = version_key(new)
    latest = max(published, key=version_key, default=None)

    if latest is not None and version_key(latest) >= new_key:
        print(f"{new} is not newer than the published {latest}")
        sys.exit(1)

    print(f"{new} is newer than {latest or 'nothing published'}")


if __name__ == "__main__":
    main()

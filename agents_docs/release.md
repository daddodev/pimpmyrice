# Releasing

Tag only when the user asks. A tag publishes to PyPI, the AUR, a Launchpad PPA and Fedora COPR, and PyPI never accepts the same version twice.

## Steps

1. Set `version` in `pyproject.toml` and run `uv lock`, so `uv.lock` matches.
2. In `CHANGELOG.md`, replace `Unreleased` in the top heading with the date: `## [X.Y.Z] - YYYY-MM-DD`. The workflow copies the section under the heading that starts with `## [X.Y.Z]` into the GitHub release notes, and generates notes when it finds none.
3. Commit, tag `X.Y.Z` without a `v` (`X.Y.ZaN`, `bN` and `rcN` also match) and push the tag. A `workflow_dispatch` run with a `version` input does the same from the Actions tab.

## What `.github/workflows/release.yaml` does

- Builds the sdist and wheel with `uv build` and publishes them to PyPI through trusted publishing, in the `release` environment.
- Generates a PKGBUILD from `packaging/aur/PKGBUILD.template`, which downloads the PyPI sdist, and pushes it to the `pimpmyrice` AUR package.
- Uploads a source package to the PPA (`packaging/ppa/`) and an SRPM to COPR (`packaging/copr/`).
- Builds a `.deb`, an `.rpm`, PyInstaller executables for Linux, Windows and macOS (`packaging/pyinstaller.spec`), an Inno Setup installer and a `.dmg`, and attaches them all to a GitHub release.

The PyPI, AUR and COPR jobs each fail when the version is not newer than what they read from the target. The PyPI job reads every published release. The AUR job reads the one package version. The COPR job reads only `.builds.latest.source_package.version`, so it can miss a newer version elsewhere in the build history. `packaging/version_is_newer.py` compares them, ranking `aN` < `bN` < `rcN` < the final release and ignoring distro suffixes such as `-1`. A PyPI or AUR lookup that errors or returns malformed data fails the job too; a PyPI 404 or an empty AUR result counts as a first release. After a partial failure, a rerun fails those jobs again for every target that already took the version.

`github_release` waits for the `.rpm` build, and the RPM and SRPM uploads fail when no package was built.

## Workspace

- `../aur/manual_pimpmyrice` clones the AUR repository the workflow pushes to, so a manual commit there races the workflow. `../aur/pimpmyrice-git` is maintained by hand.
- `../pimp_daemon/uv.lock` pins `pimpmyrice` from PyPI. After a release it can move to the new version.

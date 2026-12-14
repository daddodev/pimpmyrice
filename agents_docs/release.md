# Releasing

Tag only when the user asks. A tag publishes to PyPI, the AUR, a Launchpad PPA and Fedora COPR, and PyPI never accepts the same version twice.

## Steps

1. Set `version` in `pyproject.toml` and run `uv lock`, so `uv.lock` matches.
2. In `CHANGELOG.md`, replace `Unreleased` in the top heading with the date: `## [X.Y.Z] - YYYY-MM-DD`. The workflow copies the section under the heading that starts with `## [X.Y.Z]` into the GitHub release notes, and generates notes when it finds none.
3. Commit, tag `X.Y.Z` without a `v` (`X.Y.ZaN`, `bN` and `rcN` also match) and push the tag. A `workflow_dispatch` run with a `version` input does the same from the Actions tab.

## What `.github/workflows/release.yaml` does

- Builds the sdist and wheel with `uv build` and publishes them to PyPI through trusted publishing, in the `release` environment.
- Generates a PKGBUILD from `packaging/aur/PKGBUILD.template`, which downloads the PyPI sdist, and pushes it to the `pimpmyrice` AUR package.
- Uploads a source package to the PPA (`packaging/ppa/`) and an SRPM to COPR (`packaging/copr/`), once the smoke tests below pass.
- Builds a `.deb`, an `.rpm`, PyInstaller executables for Linux, Windows and macOS (`packaging/pyinstaller.spec`), an Inno Setup installer and a `.dmg`, and attaches them all to a GitHub release.

`packaging/aur/PKGBUILD-git` is the `pimpmyrice-git` AUR package, which builds the latest commit on `main`. No workflow publishes it. A change to the dependencies or the installed files goes into both PKGBUILDs. To publish the `-git` one, copy it into that AUR repository as `PKGBUILD`, with `pimpmyrice.install` next to it, write `.SRCINFO` with `makepkg --printsrcinfo`, commit and push. Bump `pkgrel` when only the PKGBUILD changes.

The `pimpmyrice` AUR, COPR and PPA packages build from the sdist and install the daemon's systemd user unit, `packaging/systemd/pimpmyrice.service`, in `/usr/lib/systemd/user`, as `pimpmyrice-git` does from its git checkout. Each enables it for every user on the first install and on the upgrade from a version without it: `packaging/aur/pimpmyrice.install`, which the AUR job publishes through the action's `assets`, the spec's `%pre`, `%post` and `%preun` scriptlets, and `dh_installsystemduser`'s postinst in the `.deb`. `packaging/smoke_test.sh` checks the link in `/etc/systemd/user/graphical-session.target.wants`. `[tool.hatch.build.targets.sdist]` in `pyproject.toml` lists what the sdist holds, so a new file these packages install from the source tree goes there too.

## Fedora and Ubuntu packages

COPR builds for `fedora-43-x86_64` and `fedora-44-x86_64`, which the COPR project must have enabled. The PPA builds for the release of the `ubuntu-26.04` runner that `deb_build` and `ppa_publish` use. When you change a target, change `publish_copr.sh`, the runner and the smoke-test containers together.

Neither distribution packages cyclopts 5, rich-rst 2 or textual-image, so the packages bundle them:

- `packaging/vendor.py` downloads the wheels `uv.lock` pins for them, checks the lock's hashes and writes them unpacked into one tarball, with `vendor/` as its only top-level directory. Its `BUNDLED` tuple lists them.
- COPR and Launchpad build without network, so the tarball travels in the source package. `build_rpm.sh` adds it to the SRPM as `Source1`. `build_deb.sh` and `publish_ppa.sh` add it as the `orig-vendor` component tarball, which dpkg-source unpacks into `vendor/`.
- Both packages install it as `/usr/share/pimpmyrice/vendor` and replace the `pimp` entry point with a launcher, in `spec.template` and `debian/pimp`, that puts that directory first on `sys.path`. The daemon gets the same path from `daemon_argv`.
- The bundle follows `uv.lock`, so a version bump needs no change here. A new dependency of a bundled library goes into the spec's `Requires` and the control file's `Depends`, or into `BUNDLED`.
- The daemon's packages are `Recommends`, which dnf and apt install by default.

`rpm_smoke_test` rebuilds the SRPM in `fedora:43` and `fedora:44`, as COPR does. `deb_smoke_test` installs the `.deb` in `ubuntu:26.04`. Both install the recommended packages and run `packaging/smoke_test.sh`, which checks that the unit is installed and starts `pimp` and the daemon. COPR, the PPA and the GitHub release each wait for both, so neither upload starts unless both packages passed. One upload can still fail after the other succeeds. PyPI and the AUR do not wait: the smoke tests check the distro packages, and `push.yaml` already tests the wheel's code.

The PyPI, AUR and COPR jobs each fail when the version is not newer than what they read from the target. The PyPI job reads every published release. The AUR job reads the one package version. The COPR job reads only `.builds.latest.source_package.version`, so it can miss a newer version elsewhere in the build history. `packaging/version_is_newer.py` compares them, ranking `aN` < `bN` < `rcN` < the final release and ignoring distro suffixes such as `-1`. A PyPI or AUR lookup that errors or returns malformed data fails the job too; a PyPI 404 or an empty AUR result counts as a first release. After a partial failure, a rerun fails those jobs again for every target that already took the version.

`github_release` waits for the `.rpm` build and both smoke tests, and the RPM and SRPM uploads fail when no package was built.

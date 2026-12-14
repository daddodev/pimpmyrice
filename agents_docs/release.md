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
- Builds a `.deb`, an `.rpm`, the PyApp executables and the Windows installer below, and attaches them all to a GitHub release.

`packaging/aur/PKGBUILD-git` is the `pimpmyrice-git` AUR package, which builds the latest commit on `main`. No workflow publishes it. A change to the dependencies or the installed files goes into both PKGBUILDs. To publish the `-git` one, copy it into that AUR repository as `PKGBUILD`, with `pimpmyrice.install` next to it, write `.SRCINFO` with `makepkg --printsrcinfo`, commit and push. Bump `pkgrel` when only the PKGBUILD changes.

The `pimpmyrice` AUR, COPR and PPA packages build from the sdist and install the daemon's systemd user unit, `packaging/systemd/pimpmyrice.service`, in `/usr/lib/systemd/user`, as `pimpmyrice-git` does from its git checkout. Each enables it for every user on the first install and on the upgrade from a version without it: `packaging/aur/pimpmyrice.install`, which the AUR job publishes through the action's `assets`, the spec's `%pre`, `%post` and `%preun` scriptlets, and `dh_installsystemduser`'s postinst in the `.deb`. `packaging/smoke_test.sh` checks the link in `/etc/systemd/user/graphical-session.target.wants`. `[tool.hatch.build.targets.sdist]` in `pyproject.toml` lists what the sdist holds, so a new file these packages install from the source tree goes there too.

## PyApp executables

`.github/workflows/pyapp.yaml` builds one [PyApp](https://ofek.dev/pyapp/) executable per target: Linux x86_64 and aarch64, Windows x86_64 and macOS arm64, each on its own runner. `release.yaml` calls it with the release's wheel. Pull requests that change the build, `pyproject.toml`, `uv.lock` or the core files the executable depends on run it with a wheel built from the checkout.

- `packaging/pyapp/build_distribution.py` downloads python-build-standalone's stripped install-only archive (the baseline build on x86_64, which needs no AVX2), checks its SHA-256, installs `uv export --frozen --extra daemon` with hashes and the wheel into it, and packs it as a zstd tarball. `RELEASE`, `PYTHON` and `SHA256` pin the archives; change them together.
- `cargo install pyapp` at `PYAPP_VERSION` embeds that archive with `PYAPP_DISTRIBUTION_PATH`, `PYAPP_SKIP_INSTALL=1`, `PYAPP_FULL_ISOLATION=1` and `PYAPP_PASS_LOCATION=1`. The last puts the executable's path in `PYAPP` instead of `1`, so pimp can name the executable rather than the unpacked Python of one version. The first run unpacks Python into PyApp's data folder, one copy per version, and installs nothing. There is no `self update`: users get the next release's executable.
- Linux and macOS get `pimpmyrice-<version>-<os>-<arch>.tar.gz` holding `pimp`, so the executable bit survives the download. Windows gets `pimpmyrice-<version>-windows-x86_64.exe`. Each is also the `pyapp-<os>-<arch>` workflow artifact, which installer jobs can download.
- Each job runs the executable for the first time without network (a network namespace on Linux, `sandbox-exec` on macOS, firewall rules on Windows), then `packaging/pyapp/smoke_test.sh`: a test daemon starts, runs commands and stops, and installs a module's `python_dependencies`. The job summary lists the sizes.

## Windows installer

The `windows_installer` job in `pyapp.yaml` puts the `pyapp-windows-x86_64` executable into `pimpmyrice-<version>-windows-x86_64-setup.exe` with the Inno Setup 6 that the `windows-latest` image carries, and uploads it, unsigned, as the `setup-windows-x86_64` artifact. `packaging/windows/inno_setup.iss` takes the version and the executable as `/DAppVersion` and `/DExeSource`.

- It installs for the current user without admin (`PrivilegesRequired=lowest`), as `%LOCALAPPDATA%\Programs\pimpmyrice\pimp.exe`. `AppId` finds a previous install for an upgrade; never change it.
- It appends that folder to the `Path` value in `HKCU\Environment` from its `[Code]` section, never with `setx`. It reads the raw value, skips the step when the folder is already there, and writes it back with its type kept, `REG_EXPAND_SZ` by default. Uninstall removes the entries that name the folder and leaves the rest as they were. `ChangesEnvironment=yes` tells running programs, so new terminals see the change.
- On a fresh install, the task "Start the pimp daemon at login" runs `pimp daemon enable`, which writes the `PimpMyRice` Run value. An upgrade doesn't show the task, so it keeps whether the daemon starts at login, which the user may have changed since with `pimp daemon enable` or `disable`, or in Task Manager.
- PyApp unpacks Python on the first run into `%LOCALAPPDATA%\pyapp\data\pimpmyrice\<distribution id>\<version>` and copies the embedded archive to `%LOCALAPPDATA%\pyapp\cache\distributions\<distribution id>`. Only the executable knows its distribution id, so the installer asks it with `self python-path` and `self cache dist --remove`. PyApp's `self remove` would delete files until it reached one in use, leaving a broken runtime that PyApp still takes as unpacked. So the installer first opens each `.exe` and `.dll` in the runtime's `python` folder for exclusive write. Windows refuses that for a file a process has loaded, and every Python process loads `python.exe` or `pythonw.exe` and `python3XX.dll`. Windows does let a running program's folder be renamed, so a rename alone can't tell. When nothing runs, the installer moves the folder aside and deletes it, so a delete that stops halfway leaves no runtime that PyApp would run. Then the installer deletes the folders left empty and the `installation-pimpmyrice-*` lock files.
- An upgrade runs the previous `pimp.exe` with `daemon stop` and removes its runtime before it copies the new one. When a `pimp` command still runs from that runtime, the upgrade logs it and keeps the old runtime, which only costs disk. The Run value names that version's `pythonw.exe`, so when it existed, the upgrade runs `pimp daemon enable` again, which unpacks the new version and starts the daemon. `enable` would also turn on an entry the user turned off in Task Manager (`StartupApproved\Run`), so for such an entry the upgrade runs the previous `pimp daemon disable` instead, and the daemon stays off at login.
- Uninstall runs `pimp daemon disable`, which removes the Run value and its `StartupApproved` value and stops the daemon, then removes the runtime and the `Path` entry. When a `pimp` command still runs from the runtime, the uninstall stops before it removes anything, since nothing would remove the runtime once `pimp.exe` is gone. It tells the user to close the command and try again, and the uninstaller exits non-zero. The config in `%USERPROFILE%\pimpmyrice` and the cache and logs stay.
- `packaging/windows/smoke_test.ps1` installs silently without the task, runs `pimp info` under `PIMP_TESTING` from a new shell that builds `PATH` from the registry, upgrades and uninstalls. Then it installs with the task, upgrades, turns the entry off as Task Manager does, upgrades again, enables the daemon with `pimp` and turns it off again. Then it starts a test daemon in the foreground from the executable, checks that the uninstall fails and leaves `pimp.exe`, the `Path` entry and a working runtime, stops the test daemon and uninstalls. It checks that the `Path` value keeps its type and an unexpanded `%USERPROFILE%` entry, holds the folder once and returns to its old text, that the Run value names an existing `pythonw.exe` and the daemon runs, that an upgrade keeps the login state, and that no Run value, `StartupApproved` value or PyApp folder stays. The installer's task enables a real daemon, so run the script only on a CI runner.

To install without prompts: `pimpmyrice-<version>-windows-x86_64-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /TASKS=daemon`, or `/MERGETASKS=!daemon` to leave the daemon off. SmartScreen warns about the unsigned file until the user clicks "More info" and "Run anyway".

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

`github_release` waits for the `.rpm` build, both smoke tests and the jobs in `pyapp.yaml`, the four executables and the Windows installer, and the RPM and SRPM uploads fail when no package was built.

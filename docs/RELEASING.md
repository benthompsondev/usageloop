# Building a release

## Keep the reason to install clear

Before changing either README, the site, GitHub About or the social preview,
read the first screen as a new visitor. Can you tell when the first five-hour
Codex window starts, what happens after a reset while you’re away, and why
that matters? Show both steps with a real routine. Keep the headline flexible.

- Weekly routine sets first starts by day, rolls after eligible resets and
  pauses overnight. Continuous skips that pause. Once each day has no rollovers.
- A daily or weekly schedule makes its first start by itself. Continuous needs a
  window to follow. A start spends allowance.
  Check the current buffer, eligibility and awake-PC requirements before
  changing examples. Treat first-request timing as observed behavior.
  Never promise extra quota or a change to an active reset.
- Keep banked reset reminders, the dashboard, forecasts, alerts and local
  operation easy to find. Gemini has its own Windows schedule, and a window
  Google opens by itself goes away if nobody uses it. Claude is tracking only. Check provider scope against the public tag.
- Try the timeline by keyboard and on a phone. Check the idle gap, return
  before and after a rollover, both languages, screenshots and downloads.
  Keep release-specific additions in the release notes when they crowd out
  the reason to install.

## Windows

Keep the README and website download links on published files until the new
release is live. After publishing, update the Linux archive name and checksum
links together, and update the website's version metadata. Keep screenshot
captions tied to the version shown.

Build with the Python version in `.python-version`. The packages come from
`packaging/requirements.txt`. The files CI builds for the release commit are the ones
to publish. A local build is for trying things out.

From a clean `main` checkout:

```powershell
pwsh -NoProfile -File .\scripts\setup.ps1
pwsh -NoProfile -File .\scripts\verify.ps1
pwsh -NoProfile -File .\scripts\build-windows.ps1
```

The build must produce:

```text
dist\UsageLoop\UsageLoop.exe
dist\UsageLoop-Setup.exe
dist\UsageLoop-Setup.exe.sha256
```

Install for the current user, verify the dashboard and tray, then uninstall from
Windows Installed apps. The installer also removes the obsolete
`UsageLoopStatus.exe` helper if an earlier local alpha left it in the app folder,
and consolidates the retired `Window Sentinel` install directory into the
current `%LOCALAPPDATA%\Programs\UsageLoop` location. Codex and other provider
configuration is never changed.

## Linux

CI builds on Ubuntu 24.04 so the bundled system libraries keep working there.
Build releases on that same baseline rather than using a newer host.

Version **1.3.4** is the first shared Windows and Linux x86_64 release. The
natural Linux rollover was confirmed on September 5, 2026; see
[the acceptance record](1.3.4-validation.md).

From a clean `main` checkout on an x86_64 Linux desktop:

```bash
python -m venv .venv
.venv/bin/python -m pip install --require-hashes -r packaging/requirements.txt
.venv/bin/python -m pip install --editable . --no-deps --no-build-isolation
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -q
PYTHON=.venv/bin/python ./scripts/build-linux.sh
```

The build must produce:

```text
dist/linux/UsageLoop-<version>-linux-x86_64/
dist/UsageLoop-<version>-linux-x86_64.tar.gz
dist/UsageLoop-<version>-linux-x86_64.tar.gz.sha256
```

The same commit gives the same archive, byte for byte, when Python, PySide6,
PyInstaller and the Ubuntu libraries are also the same versions. `SOURCE_DATE_EPOCH`
defaults to the author date of HEAD and pins the timestamps PyInstaller and tar
would otherwise vary.

CI checks this in two ways on every pull request and every push to `main`. One job
builds the archive twice, and `repeat-linux-package` builds it again on a separate
machine and compares the files. Before publishing, confirm both jobs passed for the
release commit and that the file you upload has the checksum they printed.

Since 1.8.0, Python and the packages are pinned. The Ubuntu libraries aren't, so a
rebuild months later can still give a different hash. The job log names the Ubuntu
image.

The 1.7.2 archive was published before the second machine was part of this. A rebuild
the same day matched 360 of its 361 files. The exception was the icon. It was drawn
during the build, and 10 of its pixels came out one shade apart, because Qt's rounding
there depends on the processor. The build now ships the finished icon from
`packaging/linux`. If the mark changes, run `scripts/render_linux_icon.py` and commit
the result.

To compare two builds by hand:

```bash
PYTHON=.venv/bin/python ./scripts/build-linux.sh
sha256sum dist/UsageLoop-*-linux-x86_64.tar.gz
rm -rf dist build
PYTHON=.venv/bin/python ./scripts/build-linux.sh
sha256sum dist/UsageLoop-*-linux-x86_64.tar.gz
```

Both runs must print the same hash. A different commit gives a different hash,
which is expected.

### What the Linux build checks

`build-linux.sh` runs `scripts/check_linux_bundle.py` on the bundle and stops if
any library carries a search path outside the bundle, or if a library the host has to
provide got bundled: fontconfig, FreeType, and the Expat, zlib and libpng those two load.
With `--host` it also loads the build machine's fontconfig and FreeType the way the app
would. If either picks up a bundled library that isn't on the script's reviewed list, the
build stops.

That last check is there because of 1.8.2 and 1.8.3. They used the host's fontconfig but
still shipped Ubuntu's Expat, which worked until Arch's fontconfig 2.19 needed a newer one.
Then neither version opened on Arch. If a library comes up as not reviewed, work out
whether the host always has it before you choose between leaving it out and listing it.

CI then opens the package on current Arch, Fedora and openSUSE Tumbleweed with
`scripts/check-linux-host.sh`. The same script runs on any PC with Docker:

```bash
docker run --rm -v "$PWD:/repo:ro" -v "$PWD/dist:/package:ro" archlinux:latest \
  bash /repo/scripts/check-linux-host.sh /package
```

`check_linux_bundle.py` also prints facts it doesn't judge:

- **glibc floor.** 2.38, set by the Ubuntu 24.04 libraries PyInstaller copies in
  (GTK, GLib, libstdc++, OpenSSL and others) and by the build's Python. Building
  on an older Ubuntu would lower it, at the cost of older libraries in the bundle.
- **PIE and RELRO.** The `UsageLoop` launcher is PyInstaller's prebuilt
  bootloader: not position independent, partial RELRO. The Python interpreter,
  Qt and every other library are shared objects and load at random addresses as
  usual. In 1.8.1, 106 of 214 files didn't have full RELRO: the launcher, all 50
  from the build's Python, 44 Ubuntu libraries and 11 from the PySide6 wheel.
  These are build flags of upstream binaries, not bugs found in them. Changing
  them means building the bootloader, Python and Qt from source, which this
  project doesn't do.

The same script reads a published archive:

```bash
python scripts/check_linux_bundle.py UsageLoop-<version>-linux-x86_64.tar.gz
```

Then, on a machine with Codex installed and signed in:

1. Extract the archive and run `./UsageLoop/UsageLoop` directly.
2. Confirm the Dashboard detects Codex and shows a real reset clock after
   pressing **Refresh usage**. Refresh is read-only and spends no quota.
3. Run `./install.sh`, launch from the application menu, then
   `./install.sh --uninstall` and confirm the launcher is gone and the state
   directory is untouched.
4. Check the tray on at least one desktop that has one and one that does not.
   Without a tray the window must stay the visible surface and closing it must
   exit rather than hide.
5. Turn the startup toggle on and off and confirm
   `${XDG_CONFIG_HOME:-~/.config}/autostart/usageloop.desktop` appears and
   disappears.

Refresh the Linux screenshots when the Settings or About pages change:

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/capture-ui-screenshots.py \
  --platform Linux docs/screenshots
```

They use the same synthetic fixture as the Windows set and contact nothing.

Both platform assets belong in the same release, named exactly:

```text
UsageLoop-Setup.exe                        UsageLoop-Setup.exe.sha256
UsageLoop-<version>-linux-x86_64.tar.gz    UsageLoop-<version>-linux-x86_64.tar.gz.sha256
```

The in-app updater matches those names exactly. A release missing one platform's
pair is reported to that platform as "no download yet", which is correct while a
platform has not shipped, and wrong once it has.

ARM64 is not built. Do not advertise a Linux ARM64 download until one exists.

For a release:

1. Match the version in `src/sentinel/product.py`, `pyproject.toml` and
   `packaging/UsageLoop.iss`, and add the last release to the upgrade list in `verify.yml` and `verify-clean-install.ps1`.
2. Never publish different bits under a version that has already been installed.
   Give local updater-test candidates a distinct prerelease or development version,
   or advance to the next patch version before publishing the final build.
3. Tag the verified commit as `vX.Y.Z`.
4. Attach each platform's artifact and its checksum without renaming either.
5. Install the uploaded artifacts on a clean machine of each platform shipped.
6. Confirm `/releases/latest` returns the tag and every exact asset.
7. Update versioned Linux download links in both READMEs, `docs/guide.md` and `docs/index.html`, and
   the structured-data version on the site. Check the live README and website download, checksum, and release-note links.
   Stable links should use `/releases/latest`; keep prereleases pinned
   separately. Refresh the screenshots used by those pages when the visible
   workflow changes, and check the installed Windows app's manual updater.

After publishing, check **Check published installers** in Actions. It downloads
the tag’s files, verifies checksums and runs clean installation checks on
Windows and Linux. To repeat it, dispatch the workflow against the release tag.

Begin the release body with `## Update summary`. Keep each bullet complete on
one source line. Updaters older than v1.5.2 show the first four non-heading
lines in the body. For those versions, put four summary bullets before any
extra prose. If the release has fewer than four, use just the summary and keep
install guidance in the guide.

Write release notes for the person using the app. Lead with what changed for
them, then add the technical detail that makes the claim trustworthy.

Prefer:

> UsageLoop now keeps working safely if its local state files become unreadable.

Over:

> Treats unreadable trigger history as an integrity failure.

Keep the notes short, concrete, and honest. Mention safety behavior when it
matters, but do not make users translate internal state-machine language.

The Windows updater reads the latest GitHub Release for
`benthompsondev/usageloop`. It rejects missing assets, untrusted
download hosts, older versions, and checksum mismatches. Repository and asset
names are therefore compatibility contracts for already-installed copies. The
Linux updater also matches its versioned archive and checksum names. Keep the
Windows installer filenames stable so existing installations can upgrade.

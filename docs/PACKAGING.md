# Packaging UsageLoop

Notes for anyone packaging UsageLoop for a package manager (AUR, Scoop, a distro).
The short version: tell the app a package owns it, and it stops offering to install
updates itself.

## Why this matters

UsageLoop can update itself. On Windows it runs Setup from the release after
checking its SHA-256, and on Linux it hands the verified archive to `install.sh`. Both install
to their own fixed place: `%LOCALAPPDATA%\Programs\UsageLoop` on Windows and
`${XDG_DATA_HOME:-~/.local/share}/usageloop` on Linux.

A copy that a package manager put somewhere else isn't the copy those installers
replace. Before 1.8.2, updating from inside such a copy installed a second,
separate copy beside it. Users ended up with two apps, two launchers and,
sometimes, a sign-in entry pointing at the old one.

## The marker file

Put a file named `usageloop-package.json` in the same folder as the UsageLoop
executable:

```json
{"manager": "aur", "launch": "/usr/bin/usageloop"}
```

- `manager` is one of `aur`, `scoop` or `distro`. Anything else, or a file the app
  can't read, counts as `distro`.
- `launch` is optional. It's a stable absolute path to this same program that
  survives package updates. UsageLoop uses it for launch at sign-in, and only if
  it exists and points at a file with the same name as the running executable.

When the marker is there, the About page still checks GitHub for a newer version
when the user asks. It then tells them how to update with their package manager.
It never downloads an installer, runs one or calls the package manager. The app
never shows text from the marker; each `manager` value picks fixed, translated
wording.

The marker belongs to the package. Install it with the package and remove it
with the package. Don't put it in user folders.

## AUR (`usageloop-bin`)

In `package()`, after copying the bundle to `/usr/lib/usageloop`:

```bash
printf '{"manager": "aur", "launch": "/usr/bin/usageloop"}\n' \
  > "$pkgdir/usr/lib/usageloop/usageloop-package.json"
```

## Scoop

Scoop keeps each version in its own folder and points `current` at the newest
one. Write the marker in `post_install`. It goes through that link into the version
folder:

```json
"post_install": [
    "$launch = Join-Path (Split-Path $dir) 'current\\UsageLoop.exe'",
    "$marker = @{ manager = 'scoop'; launch = $launch } | ConvertTo-Json -Compress",
    "Set-Content -LiteralPath (Join-Path $dir 'usageloop-package.json') -Value $marker -Encoding UTF8"
]
```

`$dir` is `current` by then, so its parent is the folder that holds every version. A byte-order mark
from Windows PowerShell is fine.

With `launch` pointing at `current\UsageLoop.exe`, a user who turns on launch at
sign-in gets a startup entry that keeps working after `scoop update`. Copies that
already have an entry naming a version folder get it rewritten the next time
UsageLoop starts from `current`.

Scoop's extraction of Setup doesn't create `unins000.dat`, so even without the
marker 1.8.2 treats that copy as one Setup didn't install and never runs Setup
from it. The marker gives Scoop users the right command.

## How UsageLoop decides who owns a copy

1. A marker next to the executable (or next to the file a link resolves to):
   a package owns it.
2. Not a packaged build: a source checkout, updated with Git.
3. Windows: `unins000.dat` (or another `unins###.dat`) next to the executable
   means Setup installed it. Setup writes that file and extraction tools don't.
4. Linux: running from the `install.sh` folder means `install.sh` owns it.
5. Anything else is a copy nothing owns. On Windows the app links the release page,
   on Linux it shows the `install.sh` command. Both say plainly that this installs
   a separate copy and that the old one should be deleted.

## Moving from a manual install to a package

Nothing moves on its own: UsageLoop never removes another installation.

- Settings, schedule and history live in the user's config and state folders, not
  beside the app. The packaged copy picks them up as they are.
- Linux: run `./install.sh --uninstall` from the old archive, or delete
  `~/.local/share/usageloop` and `~/.local/share/applications/usageloop.desktop`.
  Don't skip the second one: it has the same name as the package's menu entry and
  hides it, so the menu keeps opening the old copy.
- Windows: uninstall the Setup copy from Settings > Apps.
- Then open the packaged copy once. If launch at sign-in was on, it points the
  startup entry at itself.

## Things to keep stable

Downstream recipes depend on these. Changing any of them needs a note in the
release and a heads-up to packagers.

- Release tag URLs: `https://github.com/benthompsondev/usageloop/releases/download/v<version>/`.
- File names: `UsageLoop-Setup.exe`, `UsageLoop-<version>-linux-x86_64.tar.gz`,
  each with a `.sha256` file beside it.
- The Windows AppId `{907EA79E-18FD-4A38-BBD0-35FF22D0BD82}`.
- The archive layout: `UsageLoop-<version>-linux-x86_64/UsageLoop/UsageLoop`.

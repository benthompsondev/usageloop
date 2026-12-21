"""Who installed this copy of UsageLoop, and so who may update it.

The in-app updater can only replace a copy its own installer owns. Running it
against a copy that a package manager installed, or one unpacked by hand,
quietly adds a second copy elsewhere. Ownership is decided from evidence the
installers themselves leave next to the executable, never from folder names:

- a package marker that a package recipe writes (AUR, Scoop, other packages);
- Inno Setup's own uninstaller data, which only a real setup run creates;
- on Linux, the per-user prefix that install.sh manages.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys

from .linux_update import is_managed_install

#: Packagers write this file next to the UsageLoop executable, for example
#: ``{"manager": "aur", "launch": "/usr/bin/usageloop"}``. Its text is never
#: shown: only a known manager name picks the instructions, so a marker cannot
#: put words in the app's mouth. ``launch`` is an optional stable path to this
#: same program that survives package updates, used for launch at sign-in.
PACKAGE_MARKER = "usageloop-package.json"
PACKAGE_MANAGERS = frozenset({"aur", "scoop", "distro"})
_MARKER_LIMIT = 4096


@dataclass(frozen=True)
class Installation:
    #: "installer": UsageLoop's own setup or install.sh owns this copy.
    #: "package": a package manager owns it.
    #: "portable": an unpacked or hand-placed copy that nothing owns.
    #: "development": running from a source checkout.
    kind: str
    manager: str | None = None
    launch: str | None = None

    @property
    def self_updates(self) -> bool:
        """Whether the in-app updater may replace this copy."""
        return self.kind == "installer"


def read_marker(folder: Path) -> tuple[str, str | None] | None:
    """The manager and launch path a package marker in ``folder`` names.

    A marker that exists but can't be read still means a package owns the
    copy, so it falls back to the general package instructions.
    """
    marker = folder / PACKAGE_MARKER
    try:
        if not marker.is_file():
            return None
        if marker.stat().st_size > _MARKER_LIMIT:
            return "distro", None
        # utf-8-sig: Windows PowerShell writes a byte-order mark.
        data = json.loads(marker.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError):
        return ("distro", None) if marker.exists() else None
    if not isinstance(data, dict):
        return "distro", None
    manager = data.get("manager")
    launch = data.get("launch")
    known = isinstance(manager, str) and manager in PACKAGE_MANAGERS
    return (manager if known else "distro",
            launch if isinstance(launch, str) and launch else None)


def has_setup_uninstaller(folder: Path) -> bool:
    """Inno Setup writes unins###.dat at install time. Unpacking setup doesn't."""
    try:
        return any(path.is_file() for path in folder.glob("unins[0-9][0-9][0-9].dat"))
    except OSError:
        return False


def detect_installation(
    executable: str | None = None,
    *,
    frozen: bool | None = None,
    windows: bool | None = None,
) -> Installation:
    path = Path(executable or sys.executable)
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    windows = sys.platform == "win32" if windows is None else windows
    # Look beside the path as launched first: Scoop runs the app through its
    # `current` link, and a package marker sits in the real folder either way.
    folders = [path.parent]
    try:
        resolved = path.resolve().parent
    except OSError:
        resolved = path.parent
    if resolved != path.parent:
        folders.append(resolved)
    for folder in folders:
        marker = read_marker(folder)
        if marker is not None:
            return Installation("package", *marker)
    if not frozen:
        return Installation("development")
    if windows:
        owned = any(has_setup_uninstaller(folder) for folder in folders)
    else:
        owned = is_managed_install(executable=str(path))
    return Installation("installer" if owned else "portable")


def startup_executable(installation: Installation, executable: str | None = None) -> str:
    """The path sign-in should launch.

    A package can name a stable launcher that survives its updates. Scoop's
    `current` link is one: a startup entry naming a versioned folder keeps
    launching the old version after `scoop update`. The launcher must be the
    same program, so only an existing file with the same name is accepted.
    """
    path = Path(executable or sys.executable)
    running = path.resolve()
    launch = Path(installation.launch) if installation.launch else None
    if launch is not None and launch.is_absolute():
        try:
            if launch.is_file() and launch.resolve().name == running.name:
                return str(launch)
        except OSError:
            pass
    return str(running)

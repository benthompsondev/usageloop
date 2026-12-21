"""Collect the license files that go into `_internal/licenses`.

Both PyInstaller specs call `license_files`. The texts in packaging/licenses
are the upstream files. The Ubuntu ones are read from the packages that own the
libraries PyInstaller picked up, so the list always matches the bundle.
"""

from __future__ import annotations

from importlib.metadata import distribution
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig

TEXTS = Path(__file__).resolve().parent / "licenses"
COMMON = Path("/usr/share/common-licenses")
SYSTEM = ("/lib/", "/lib64/", "/usr/lib/", "/usr/lib64/")


def _python_license() -> Path:
    for folder in (sys.base_prefix, sysconfig.get_path("stdlib")):
        path = Path(folder) / "LICENSE.txt"
        if path.is_file():
            return path
    raise SystemExit("The build's Python has no LICENSE.txt to include.")


def _ubuntu_package(library: str) -> str:
    """The package owning a library, however the merged /usr spells its path."""
    for path in dict.fromkeys((library, str(Path(library).resolve()))):
        bare = path.removeprefix("/usr")
        for spelling in (bare, "/usr" + bare):
            found = subprocess.run(["dpkg-query", "-S", spelling], capture_output=True, text=True)
            if found.returncode == 0:
                return found.stdout.split(":", 1)[0]
    raise SystemExit(f"No package owns {library}, so its license can't be included.")


def _ubuntu_files(libraries) -> list[tuple[str, str, str]]:
    if shutil.which("dpkg-query") is None:
        print("Not a Debian or Ubuntu system: leaving out system library licenses.")
        return []
    files, common = [], set()
    for package in sorted({_ubuntu_package(library) for library in libraries}):
        source = Path("/usr/share/doc") / package / "copyright"
        text = source.read_text(encoding="utf-8", errors="replace")
        common.update(name.rstrip(".") for name in
                      re.findall(r"/usr/share/common-licenses/([\w.+-]+)", text))
        files.append((f"licenses/ubuntu/{package}.txt", str(source.resolve()), "DATA"))
    files += [(f"licenses/ubuntu/common-licenses/{name}", str((COMMON / name).resolve()), "DATA")
              for name in sorted(common) if (COMMON / name).is_file()]
    return files


def license_files(binaries) -> list[tuple[str, str, str]]:
    """PyInstaller data entries for every license the bundle needs."""
    files = [(f"licenses/{path.name}", str(path), "DATA") for path in sorted(TEXTS.glob("*.txt"))]
    files.append(("licenses/Python.txt", str(_python_license()), "DATA"))
    launcher = distribution("pyinstaller")
    copying = next(entry for entry in launcher.files or () if entry.name == "COPYING.txt")
    files.append(("licenses/PyInstaller.txt", str(launcher.locate_file(copying)), "DATA"))
    if sys.platform.startswith("linux"):
        files += _ubuntu_files(entry[1] for entry in binaries if str(entry[1]).startswith(SYSTEM))
    return files

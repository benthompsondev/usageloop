# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import sys

root = Path(SPEC).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from sentinel.product import PRODUCT
sys.path.insert(0, str(root / "packaging"))
from bundle_licenses import license_files
sys.path.insert(0, str(root / "scripts"))
from check_linux_bundle import HOST_ONLY

name = Path(PRODUCT.executable_name).stem

a = Analysis(
    [str(root / "packaging" / "entrypoint.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=[(str(root / "packaging" / "linux" / "usageloop.png"), ".")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=1,
)
# fontconfig reads the host's /etc/fonts, so it has to be the host's own build:
# with Ubuntu's copy, 1.8.0 logged 90 configuration warnings on Arch. FreeType
# goes with it so the host's matching pair is used, and so do the libraries those
# two load. scripts/check_linux_bundle.py has the list and the reasons.
a.binaries = [entry for entry in a.binaries
              if not Path(entry[0]).name.startswith(HOST_ONLY)]
a.datas += license_files(a.binaries)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX corrupts some Qt shared objects on Linux and buys little on a
    # already-large Qt bundle. The Windows spec keeps it; this one does not.
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=name,
)

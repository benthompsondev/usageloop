# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import sys

root = Path(SPEC).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from sentinel.product import PRODUCT
sys.path.insert(0, str(root / "packaging"))
from bundle_licenses import license_files

# scripts/build-preview.ps1 passes --preview. Release builds pass nothing.
preview = "--preview" in sys.argv
app_name = Path(PRODUCT.executable_name).stem + (" Preview" if preview else "")

a = Analysis(
    [str(root / "packaging" / ("preview.py" if preview else "entrypoint.py"))],
    pathex=[str(root / "src")],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=1,
)

# Qt's official Windows wheel links Qt6Core to the Windows system ICU DLL. A
# different generic icuuc.dll on PATH (for example, Poppler's) can be discovered
# by PyInstaller and copied beside the app, where it shadows System32 and fails
# at load time with WinError 127. Never redistribute that unrelated runtime.
_system_icu_names = {"icudt.dll", "icudt78.dll", "icuuc.dll"}

# UsageLoop uses QtNetwork only to find its own running copy, never for HTTPS.
# Qt's OpenSSL plugin would pull in whichever OpenSSL the build machine has on
# PATH. Updates go through Python, which brings its own.
_unused_tls_names = {"qopensslbackend.dll", "libcrypto-3-x64.dll", "libssl-3-x64.dll"}
a.binaries = [
    entry for entry in a.binaries
    if Path(entry[0]).name.lower() not in _system_icu_names | _unused_tls_names
]
a.datas += license_files(a.binaries)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(root / "packaging" / PRODUCT.icon_filename)],
    version=str(root / "packaging" / PRODUCT.version_resource_filename),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=app_name,
)

"""Audit the ELF files in a Linux bundle, from a folder or a release archive.

    python scripts/check_linux_bundle.py dist/linux/UsageLoop-1.8.2-linux-x86_64
    python scripts/check_linux_bundle.py UsageLoop-1.8.2-linux-x86_64.tar.gz --json report.json
    python scripts/check_linux_bundle.py dist/UsageLoop --host

It fails on two things the build controls: a library search path that points
outside the bundle (the build machine's Python lives at such a path), and a
bundled copy of a library the host has to provide (HOST_ONLY).

--host also loads this machine's fontconfig and FreeType the way the app does,
with the bundle's folder searched first. It fails if one of them would pick up a
bundled library nobody has reviewed for that (REVIEWED), or is missing a symbol.
Everything else it reports without judging: PIE, RELRO, BIND_NOW and the
newest glibc symbol version each file needs. A missing hardening flag is not a
vulnerability on its own, and most of these files come from upstream wheels.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import sys
import tarfile

PT_LOAD, PT_DYNAMIC, PT_INTERP, PT_GNU_RELRO = 1, 2, 3, 0x6474E552
DT_NEEDED, DT_STRTAB, DT_STRSZ, DT_RPATH, DT_FLAGS, DT_RUNPATH = 1, 5, 10, 15, 30, 29
DT_FLAGS_1, DT_VERNEED, DT_VERNEEDNUM = 0x6FFFFFFB, 0x6FFFFFFE, 0x6FFFFFFF
DF_BIND_NOW, DF_1_NOW, DF_1_PIE = 0x8, 0x1, 0x08000000
ET_EXEC, ET_DYN = 2, 3
#: The host provides these. fontconfig has to match the host's configuration
#: files, and FreeType goes with it. The rest are what those two load. The app
#: searches its own folder first, so a bundled copy would be handed to the host's
#: fontconfig, which can need a newer one: 1.8.2 and 1.8.3 shipped Expat 2.6 and
#: couldn't open once Arch's fontconfig needed Expat 2.9. A host with fontconfig
#: and FreeType has them, and the app's own launcher already needs the host's zlib.
HOST_ONLY = ("libfontconfig.so", "libfreetype.so", "libexpat.so", "libz.so", "libpng16.so")
#: The host's FreeType can also load these from the bundle. They stay, because
#: part of the app needs them and a host may not have them: bzip2 has another
#: file name on Fedora and openSUSE, Brotli is optional in FreeType and Qt's
#: network library needs it, and HarfBuzz, GLib and what they load have to match
#: the bundled GTK. Add a library here only after checking both of those.
REVIEWED = ("libbz2.so", "libbrotlidec.so", "libbrotlicommon.so", "libharfbuzz.so",
            "libgraphite2.so", "libglib-2.0.so", "libpcre2-8.so")


def _version_key(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.split("_", 1)[1].split(".") if part.isdigit())


def inspect(data: bytes) -> dict | None:
    """Facts about one ELF64 little-endian file, or None for anything else."""
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return None
    e_type, = struct.unpack_from("<H", data, 16)
    e_phoff, = struct.unpack_from("<Q", data, 32)
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    loads, dynamic, relro, interp = [], None, False, False
    for index in range(e_phnum):
        p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz = struct.unpack_from(
            "<IIQQQQ", data, e_phoff + index * e_phentsize)
        if p_type == PT_LOAD:
            loads.append((p_vaddr, p_offset, p_filesz))
        elif p_type == PT_DYNAMIC:
            dynamic = (p_offset, p_filesz)
        elif p_type == PT_GNU_RELRO:
            relro = True
        elif p_type == PT_INTERP:
            interp = True

    def offset(address: int) -> int | None:
        for vaddr, file_offset, size in loads:
            if vaddr <= address < vaddr + size:
                return file_offset + address - vaddr
        return None

    entries: list[tuple[int, int]] = []
    if dynamic is not None:
        for at in range(dynamic[0], dynamic[0] + dynamic[1], 16):
            tag, value = struct.unpack_from("<qQ", data, at)
            if tag == 0:
                break
            entries.append((tag, value))
    table = dict(entries)
    strtab = offset(table[DT_STRTAB]) if DT_STRTAB in table else None

    def string(position: int) -> str:
        if strtab is None:
            return ""
        start = strtab + position
        return data[start:data.index(b"\0", start)].decode("utf-8", "replace")

    paths = [part for tag, value in entries if tag in (DT_RPATH, DT_RUNPATH)
             for part in string(value).split(":") if part]
    glibc = []
    if DT_VERNEED in table and strtab is not None:
        at = offset(table[DT_VERNEED])
        for _ in range(table.get(DT_VERNEEDNUM, 0) if at is not None else 0):
            assert at is not None
            _version, count, _file, aux, following = struct.unpack_from("<HHIII", data, at)
            item = at + aux
            for _ in range(count):
                _hash, _flags, _other, name, next_aux = struct.unpack_from("<IHHII", data, item)
                version = string(name)
                if version.startswith("GLIBC_"):
                    glibc.append(version)
                item += next_aux
            at += following
    flags, flags_1 = table.get(DT_FLAGS, 0), table.get(DT_FLAGS_1, 0)
    return {
        "type": {ET_EXEC: "executable", ET_DYN: "shared"}.get(e_type, str(e_type)),
        # A position-independent executable is ET_DYN with a program interpreter.
        "pie": e_type == ET_DYN and (interp or bool(flags_1 & DF_1_PIE)),
        "relro": "full" if relro and (flags & DF_BIND_NOW or flags_1 & DF_1_NOW) else ("partial" if relro else "none"),
        "search_paths": paths,
        "needed": [string(value) for tag, value in entries if tag == DT_NEEDED],
        "glibc": max(glibc, key=_version_key) if glibc else None,
    }


def members(source: Path):
    if source.is_dir():
        for path in sorted(source.rglob("*")):
            if path.is_file() and not path.is_symlink():
                yield path.relative_to(source).as_posix(), path.read_bytes()
        return
    with tarfile.open(source, "r:*") as archive:
        for member in archive:
            stream = archive.extractfile(member) if member.isfile() else None
            if stream is not None:
                yield member.name, stream.read()


def audit(source: Path) -> dict:
    files = {}
    for name, data in members(source):
        facts = inspect(data)
        if facts is not None:
            files[name] = facts
    outside = {name: [path for path in facts["search_paths"] if not path.startswith("$ORIGIN")]
               for name, facts in files.items()}
    outside = {name: paths for name, paths in outside.items() if paths}
    bundled = sorted(name for name in files if PurePosixPath(name).name.startswith(HOST_ONLY))
    glibc = [facts["glibc"] for facts in files.values() if facts["glibc"]]
    floor = max(glibc, key=_version_key) if glibc else None
    main = [name for name in files if PurePosixPath(name).name == "UsageLoop"]
    return {
        "elf_files": len(files),
        "outside_search_paths": outside,
        "bundled_host_libraries": bundled,
        "glibc_floor": floor,
        "files_at_glibc_floor": sum(1 for value in glibc if value == floor),
        "main_executable": {name: {key: files[name][key] for key in ("type", "pie", "relro")} for name in main},
        "without_full_relro": sum(1 for facts in files.values() if facts["relro"] != "full"),
        "failures": (["library search path outside the bundle: " + name for name in sorted(outside)]
                     + ["bundled host-only library: " + name for name in bundled]),
    }


def judge_host_library(library: str, ldd: str, internal: str) -> list[str]:
    """Problems in `ldd -r` output for a host library, with the bundle searched first."""
    problems = []
    for name, path in re.findall(r"^\s*(\S+) => (\S+) \(", ldd, re.MULTILINE):
        if path.startswith(internal.rstrip("/") + "/") and not name.startswith(REVIEWED):
            problems.append(f"the host's {library} would use the bundled {name}")
    problems += [f"the host's {library}: {line.strip()}" for line in ldd.splitlines()
                 if re.search(r"undefined symbol|not found", line)]
    return problems


def host_failures(internal: Path) -> list[str]:
    """Load this machine's font libraries with the bundle's folder first."""
    cache = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True, check=True,
                           env={**os.environ, "PATH": os.environ.get("PATH", "") + ":/sbin:/usr/sbin"}).stdout
    problems = []
    for library in ("libfontconfig.so.1", "libfreetype.so.6"):
        found = re.search(rf"^\s*{re.escape(library)} \(.*x86-64.*\) => (\S+)$", cache, re.MULTILINE)
        if found is None:
            problems.append(f"this machine has no {library}")
            continue
        ldd = subprocess.run(["ldd", "-r", found[1]], capture_output=True, text=True,
                             env={**os.environ, "LC_ALL": "C", "LD_LIBRARY_PATH": str(internal)})
        problems += judge_host_library(library, ldd.stdout + ldd.stderr, str(internal))
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit the ELF files in a Linux bundle.")
    parser.add_argument("source", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--host", action="store_true",
                        help="also check this machine's font libraries against the bundle folder")
    args = parser.parse_args()
    report = audit(args.source)
    if args.host:
        internal = next(args.source.resolve().rglob("_internal"), None)
        report["failures"] += host_failures(internal) if internal else ["no _internal folder to check"]
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    summary = {key: value for key, value in report.items() if key != "outside_search_paths"}
    summary["files_with_outside_search_paths"] = len(report["outside_search_paths"])
    summary["outside_paths"] = sorted({path for paths in report["outside_search_paths"].values() for path in paths})
    print(json.dumps(summary, indent=2))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())

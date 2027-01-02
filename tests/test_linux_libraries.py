"""Which libraries the Linux bundle, the host and other programs get from each other."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest import mock

from sentinel.host import restore_library_path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_linux_bundle import HOST_ONLY, REVIEWED, judge_host_library  # noqa: E402

BUNDLE = "/opt/UsageLoop/_internal"
# What `ldd -r` printed for Arch's fontconfig 2.19.0 beside the 1.8.3 bundle.
ARCH_183 = f"""\tlinux-vdso.so.1 (0x000078e5c653a000)
\tlibexpat.so.1 => {BUNDLE}/libexpat.so.1 (0x000078e5c6479000)
\tlibfreetype.so.6 => /usr/lib/libfreetype.so.6 (0x000078e5c6394000)
\tlibc.so.6 => /usr/lib/libc.so.6 (0x000078e5c6171000)
\tlibbz2.so.1.0 => {BUNDLE}/libbz2.so.1.0 (0x000078e5c6143000)
\t/usr/lib64/ld-linux-x86-64.so.2 (0x000078e5c653c000)
undefined symbol: XML_GetCurrentLineNumber64\t(/usr/lib/libfontconfig.so.1)
"""


class HostFontLibraryTests(unittest.TestCase):
    def test_the_183_bundle_on_arch_is_refused(self) -> None:
        problems = judge_host_library("libfontconfig.so.1", ARCH_183, BUNDLE)
        self.assertEqual(2, len(problems), problems)
        self.assertIn("would use the bundled libexpat.so.1", problems[0])
        self.assertIn("XML_GetCurrentLineNumber64", problems[1])

    def test_an_unreviewed_library_is_refused_before_any_symbol_goes_missing(self) -> None:
        # Ubuntu 24.04 opened 1.8.3 without trouble. The build there still has to
        # notice that the host's fontconfig was given the bundle's Expat.
        listing = ARCH_183.split("undefined symbol")[0]
        self.assertEqual(1, len(judge_host_library("libfontconfig.so.1", listing, BUNDLE)))

    def test_the_hosts_own_chain_and_reviewed_libraries_pass(self) -> None:
        listing = ARCH_183.split("undefined symbol")[0].replace(
            f"{BUNDLE}/libexpat.so.1", "/usr/lib/libexpat.so.1")
        self.assertEqual([], judge_host_library("libfontconfig.so.1", listing, BUNDLE))

    def test_a_missing_library_or_version_is_refused(self) -> None:
        for line in ("\tlibexpat.so.1 => not found",
                     f"{BUNDLE}/libbz2.so.1.0: version `BZ_9' not found (required by /usr/lib/libfreetype.so.6)"):
            self.assertEqual(1, len(judge_host_library("libfreetype.so.6", line, BUNDLE)), line)

    def test_no_library_is_both_left_out_and_reviewed_as_bundled(self) -> None:
        self.assertFalse(set(HOST_ONLY) & set(REVIEWED))


class LaunchedProgramTests(unittest.TestCase):
    def restored(self, frozen: bool = True, linux: bool = True, **variables: str) -> dict[str, str]:
        with mock.patch.dict(os.environ, variables, clear=True), \
                mock.patch("sentinel.host.is_linux", return_value=linux), \
                mock.patch.object(sys, "frozen", frozen, create=True):
            restore_library_path()
            return dict(os.environ)

    def test_other_programs_do_not_get_the_bundle_folder(self) -> None:
        self.assertEqual({}, self.restored(LD_LIBRARY_PATH=BUNDLE))

    def test_a_path_the_user_set_comes_back(self) -> None:
        self.assertEqual({"LD_LIBRARY_PATH": "/home/me/lib"}, self.restored(
            LD_LIBRARY_PATH=f"{BUNDLE}:/home/me/lib", LD_LIBRARY_PATH_ORIG="/home/me/lib"))

    def test_source_checkouts_and_windows_are_left_alone(self) -> None:
        same = {"LD_LIBRARY_PATH": "/home/me/lib"}
        self.assertEqual(same, self.restored(frozen=False, **same))
        self.assertEqual(same, self.restored(linux=False, **same))


if __name__ == "__main__":
    unittest.main()

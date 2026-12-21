import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

import sentinel.install_ownership as ownership
from sentinel.install_ownership import (
    PACKAGE_MARKER, Installation, detect_installation, startup_executable,
)
from sentinel.linux_update import default_install_prefix
from sentinel.product import PRODUCT
from sentinel.update_ui import UpdatePanel
from sentinel.updates import ReleaseAsset, ReleaseInfo, UpdateCheckResult


def release(version="9.9.9"):
    return ReleaseInfo(
        version, (), f"https://github.com/benthompsondev/usageloop/releases/tag/v{version}",
        ReleaseAsset(PRODUCT.installer_filename, "https://github.com/example"),
        ReleaseAsset(PRODUCT.checksum_filename, "https://github.com/example"))


class Updater:
    def __init__(self):
        self.downloads = 0
        self.launches = 0

    def check(self):
        return UpdateCheckResult("update_available", release())

    def download(self, _release):
        self.downloads += 1
        raise AssertionError("A copy UsageLoop doesn't own must not download an installer.")

    def launch_installer(self, _installer):
        self.launches += 1
        raise AssertionError("A copy UsageLoop doesn't own must not launch an installer.")


class InstallationDetectionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def app(self, folder: str, name="UsageLoop") -> Path:
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return path

    def test_windows_setup_owns_a_copy_with_its_uninstaller(self):
        exe = self.app("Programs/UsageLoop", "UsageLoop.exe")
        (exe.parent / "unins000.dat").write_bytes(b"inno")
        found = detect_installation(str(exe), frozen=True, windows=True)
        self.assertEqual(Installation("installer"), found)
        self.assertTrue(found.self_updates)

    def test_windows_unpacked_copy_is_portable_whatever_its_folder_is_called(self):
        # The folder name matches setup's default. Without setup's own record it
        # is still not setup's copy.
        exe = self.app("Programs/UsageLoop", "UsageLoop.exe")
        (exe.parent / "unins000.exe").write_bytes(b"not the data file")
        found = detect_installation(str(exe), frozen=True, windows=True)
        self.assertEqual("portable", found.kind)
        self.assertFalse(found.self_updates)

    def test_package_markers_name_their_manager(self):
        cases = {
            '{"manager": "aur", "launch": "/usr/bin/usageloop"}': ("aur", "/usr/bin/usageloop"),
            '{"manager": "scoop"}': ("scoop", None),
            '{"manager": "flatpak"}': ("distro", None),
            '{"manager": ["aur"]}': ("distro", None),
            '["aur"]': ("distro", None),
            "not json": ("distro", None),
            "": ("distro", None),
        }
        for text, (manager, launch) in cases.items():
            with self.subTest(text=text):
                exe = self.app(f"pkg{len(text)}{abs(hash(text)) % 997}")
                (exe.parent / PACKAGE_MARKER).write_text(text, encoding="utf-8")
                for windows in (True, False):
                    found = detect_installation(str(exe), frozen=True, windows=windows)
                    self.assertEqual(Installation("package", manager, launch), found)
                    self.assertFalse(found.self_updates)

    def test_marker_written_by_windows_powershell_is_read(self):
        exe = self.app("scoop/apps/usageloop/1.8.2", "UsageLoop.exe")
        launch = "C:\\scoop\\apps\\usageloop\\current\\UsageLoop.exe"
        (exe.parent / PACKAGE_MARKER).write_bytes(
            b"\xef\xbb\xbf" + json.dumps({"manager": "scoop", "launch": launch}).encode() + b"\r\n")
        self.assertEqual(Installation("package", "scoop", launch),
                         detect_installation(str(exe), frozen=True, windows=True))

    def test_a_package_marker_wins_over_setup_and_prefix_evidence(self):
        exe = self.app("lib/usageloop")
        (exe.parent / "unins000.dat").write_bytes(b"")
        (exe.parent / PACKAGE_MARKER).write_text('{"manager": "aur"}', encoding="utf-8")
        with patch.object(ownership, "is_managed_install", return_value=True):
            self.assertEqual("package", detect_installation(str(exe), frozen=True, windows=False).kind)

    def test_oversized_marker_is_not_read_but_still_means_a_package(self):
        exe = self.app("big")
        (exe.parent / PACKAGE_MARKER).write_text(json.dumps({"manager": "aur", "x": "y" * 9000}))
        self.assertEqual(Installation("package", "distro"),
                         detect_installation(str(exe), frozen=True, windows=False))

    def test_linux_ownership_follows_the_install_sh_prefix(self):
        exe = self.app("anywhere")
        with patch.object(ownership, "is_managed_install", return_value=True):
            self.assertEqual("installer", detect_installation(str(exe), frozen=True, windows=False).kind)
        with patch.object(ownership, "is_managed_install", return_value=False):
            self.assertEqual("portable", detect_installation(str(exe), frozen=True, windows=False).kind)

    def test_source_checkout_is_development(self):
        exe = self.app("venv/bin", "python")
        self.assertEqual("development", detect_installation(str(exe), frozen=False, windows=False).kind)

    def test_startup_uses_a_package_launcher_only_when_it_is_the_same_program(self):
        exe = self.app("apps/usageloop/1.8.2", "UsageLoop.exe")
        current = self.root / "apps/usageloop/current"
        try:
            if os.name == "nt":
                import _winapi  # A junction, like Scoop's `current`, needs no privilege.
                _winapi.CreateJunction(str(exe.parent), str(current))
            else:
                current.symlink_to(exe.parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Directory links are unavailable here.")
        launcher = current / "UsageLoop.exe"
        scoop = Installation("package", "scoop", str(launcher))
        self.assertEqual(str(launcher), startup_executable(scoop, str(exe)))
        # A missing, relative or different program falls back to this exact copy.
        for launch in (str(self.root / "missing" / "UsageLoop.exe"), "UsageLoop.exe",
                       str(self.app("other", "Other.exe"))):
            with self.subTest(launch=launch):
                found = startup_executable(Installation("package", "scoop", launch), str(exe))
                self.assertEqual(str(exe.resolve()), found)
        self.assertEqual(str(exe.resolve()), startup_executable(Installation("installer"), str(exe)))


class OwnershipUpdatePanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def panel(self, installation, platform="Linux", managed=False):
        updater = Updater()
        panel = UpdatePanel(updater, confirm_install=lambda _version: True, platform_name=platform,
                            managed_install=managed, installation=installation)
        self.addCleanup(panel.close)
        panel._operation_completed("check", updater.check())
        return panel, updater

    def test_package_copies_get_instructions_and_never_an_installer(self):
        expected = {"aur": "usageloop-bin", "scoop": "scoop update usageloop",
                    "distro": "same way you installed it"}
        for platform in ("Linux", "Windows"):
            for manager, words in expected.items():
                with self.subTest(platform=platform, manager=manager):
                    panel, updater = self.panel(Installation("package", manager), platform)
                    self.assertEqual("package", panel.state)
                    self.assertIn("Version 9.9.9 is available.", panel.state_label.text())
                    self.assertIn(words, panel.state_label.text())
                    self.assertIn("second copy", panel.state_label.text())
                    panel.thread_pool = Mock()
                    panel.action_button.click()  # Checks again, nothing else.
                    self.assertEqual("checking", panel.state)
                    self.assertEqual("check", panel.thread_pool.start.call_args.args[0].action)
                    self.assertEqual(0, updater.downloads)
                    self.assertEqual(0, updater.launches)

    def test_windows_copy_setup_did_not_install_opens_the_release_page(self):
        panel, updater = self.panel(Installation("portable"), "Windows")
        self.assertEqual("portable", panel.state)
        # The release page only has Setup, so it must not promise a replacement.
        self.assertIn("adds a separate copy", panel.state_label.text())
        with patch("sentinel.update_ui.QDesktopServices.openUrl") as opened:
            panel.action_button.click()
        self.assertEqual("https://github.com/benthompsondev/usageloop/releases/tag/v9.9.9",
                         opened.call_args.args[0].toString())
        self.assertEqual(0, updater.downloads)
        self.assertEqual(0, updater.launches)

    def test_setup_and_install_sh_copies_keep_the_normal_updater(self):
        for platform in ("Windows", "Linux"):
            with self.subTest(platform=platform):
                panel, _ = self.panel(Installation("installer"), platform, managed=True)
                self.assertEqual("available", panel.state)
                self.assertIn("Download", panel.action_button.text())

    def test_unmanaged_linux_copy_is_told_the_command_adds_a_separate_copy(self):
        # Before 1.8.2 a copy outside the install.sh prefix got this command with
        # no warning, and running it left two installations.
        from sentinel.linux_update import StagedUpdate
        panel, _ = self.panel(Installation("portable"), "Linux")
        self.assertEqual("available", panel.state)
        staged = StagedUpdate(Path("/tmp/u"), Path("/tmp/u/UsageLoop"), Path("/tmp/u/UsageLoop/install.sh"),
                              Path("/tmp/u/UsageLoop/UsageLoop"))
        panel._operation_completed("download", staged)
        text = panel.state_label.text()
        self.assertEqual("manual", panel.state)
        self.assertIn("separate copy in " + str(default_install_prefix()), text)
        self.assertIn("--prefix", text)
        self.assertIn("remove this copy", text)


if __name__ == "__main__":
    unittest.main()

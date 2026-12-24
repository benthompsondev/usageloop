from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from sentinel.product import PRODUCT
from sentinel.app_state import AppSettings
from sentinel import startup
from sentinel.startup import StartupManager, StartupState, XdgStartupManager, reconcile_startup_preference


class FakeRegistry:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_BINARY = 3

    def __init__(self):
        self.values = {}
        #: What Windows keeps about startup entries: (value, type), None or an error.
        self.approval = None

    def CreateKeyEx(self, root, path, reserved, access):
        if path == startup._APPROVED_KEY:
            raise AssertionError("Windows' own startup choice was opened for writing")
        return path

    def OpenKey(self, root, path, reserved, access):
        if access != self.KEY_READ:
            raise AssertionError("Opened for more than reading")
        return path

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = value

    def QueryValueEx(self, key, name):
        if key == startup._APPROVED_KEY:
            if isinstance(self.approval, Exception):
                raise self.approval
            if self.approval is None:
                raise FileNotFoundError
            return self.approval
        if name not in self.values:
            raise FileNotFoundError
        return self.values[name], self.REG_SZ

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError
        del self.values[name]

    def CloseKey(self, key):
        pass


class StartupManagerTests(unittest.TestCase):
    def test_startup_registration_is_per_user_and_reversible(self):
        registry = FakeRegistry()
        manager = StartupManager("C:/Apps/UsageLoop.exe", registry=registry)
        manager.set_enabled(True)
        self.assertTrue(manager.is_enabled())
        self.assertEqual('"C:/Apps/UsageLoop.exe" --background', registry.values[PRODUCT.display_name])
        manager.set_enabled(False)
        self.assertFalse(manager.is_enabled())

    def test_upgrade_rewrites_enabled_startup_to_the_current_executable(self):
        registry = FakeRegistry()
        manager = StartupManager(r"C:\\Program Files\\UsageLoop\\UsageLoop.exe", registry=registry)
        registry.values["UsageLoop"] = r'"C:\\Old UsageLoop\\UsageLoop.exe" --background'

        normalized = reconcile_startup_preference(
            AppSettings(start_with_windows=True).start_with_windows, manager
        )

        self.assertTrue(normalized)
        self.assertEqual(manager.command, registry.values["UsageLoop"])

    def test_upgrade_removes_stale_startup_when_saved_preference_is_off(self):
        registry = FakeRegistry()
        manager = StartupManager(r"C:\\Program Files\\UsageLoop\\UsageLoop.exe", registry=registry)
        registry.values["UsageLoop"] = r'"C:\\Old UsageLoop\\UsageLoop.exe" --background'

        normalized = reconcile_startup_preference(False, manager)

        self.assertFalse(normalized)
        self.assertNotIn("UsageLoop", registry.values)

    def test_upgrade_adopts_an_exact_current_registration_when_saved_off(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "UsageLoop.exe"
            executable.touch()
            registry = FakeRegistry()
            manager = StartupManager(str(executable), registry=registry)
            registry.values["UsageLoop"] = manager.command

            normalized = reconcile_startup_preference(False, manager)

            self.assertTrue(normalized)
            self.assertEqual(manager.command, registry.values["UsageLoop"])

    def test_saved_off_without_a_registration_remains_off(self):
        registry = FakeRegistry()
        manager = StartupManager(r"C:\Apps\UsageLoop.exe", registry=registry)

        normalized = reconcile_startup_preference(False, manager)

        self.assertFalse(normalized)
        self.assertNotIn("UsageLoop", registry.values)

    def test_saved_off_does_not_adopt_a_missing_current_target(self):
        registry = FakeRegistry()
        manager = StartupManager(r"C:\Missing\UsageLoop.exe", registry=registry)
        registry.values["UsageLoop"] = manager.command

        normalized = reconcile_startup_preference(False, manager)

        self.assertFalse(normalized)
        self.assertNotIn("UsageLoop", registry.values)

    def test_saved_on_with_valid_registration_remains_on(self):
        registry = FakeRegistry()
        manager = StartupManager(r"C:\Apps\UsageLoop.exe", registry=registry)
        registry.values["UsageLoop"] = manager.command

        normalized = reconcile_startup_preference(True, manager)

        self.assertTrue(normalized)
        self.assertEqual(manager.command, registry.values["UsageLoop"])

    def test_saved_on_repairs_a_missing_registration(self):
        registry = FakeRegistry()
        manager = StartupManager(r"C:\Apps\UsageLoop.exe", registry=registry)

        normalized = reconcile_startup_preference(True, manager)

        self.assertTrue(normalized)
        self.assertEqual(manager.command, registry.values["UsageLoop"])


def flag(first: int) -> bytes:
    return bytes([first]) + bytes(11)


class WindowsApprovalTests(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry()
        self.manager = StartupManager(r"C:\Apps\UsageLoop.exe", registry=self.registry)
        self.manager.set_enabled(True)

    def test_windows_own_choice_decides_whether_it_opens(self):
        binary = FakeRegistry.REG_BINARY
        off_with_a_time = bytes.fromhex("030000008010d8060193dd01")
        for approval, expected in (
                (None, StartupState.ON),
                ((flag(0), binary), StartupState.ON), ((flag(2), binary), StartupState.ON),
                ((flag(6), binary), StartupState.ON),
                ((flag(1), binary), StartupState.BLOCKED), ((flag(3), binary), StartupState.BLOCKED),
                ((flag(7), binary), StartupState.BLOCKED), ((off_with_a_time, binary), StartupState.BLOCKED),
                # Forms Windows isn't known to write get no claim either way.
                ((flag(0x12), binary), StartupState.UNKNOWN), ((flag(0xFF), binary), StartupState.UNKNOWN),
                *(((cut, binary), StartupState.UNKNOWN) for cut in (
                    flag(2)[:1], flag(3)[:1], flag(2)[:4], flag(3)[:11], flag(2) + b"\0")),
                ((b"\x02\x01" + bytes(10), binary), StartupState.UNKNOWN),
                ((b"\x03\0\0\x80" + bytes(8), binary), StartupState.UNKNOWN),
                ((b"", binary), StartupState.UNKNOWN), ((None, binary), StartupState.UNKNOWN),
                ((3, 4), StartupState.UNKNOWN), (("off", FakeRegistry.REG_SZ), StartupState.UNKNOWN),
                (PermissionError("denied"), StartupState.UNKNOWN)):
            with self.subTest(approval=approval):
                self.registry.approval = approval
                self.assertIs(expected, self.manager.state())
                self.assertTrue(self.manager.is_enabled())  # Registered all the same.

    def test_without_our_own_registration_it_is_off_whatever_windows_says(self):
        self.registry.approval = flag(2), FakeRegistry.REG_BINARY
        self.registry.values["UsageLoop"] = r'"C:\Old\UsageLoop.exe" --background'
        self.assertIs(StartupState.OFF, self.manager.state())
        self.manager.set_enabled(False)
        self.assertIs(StartupState.OFF, self.manager.state())

    def test_a_registration_that_cannot_be_read_is_not_called_off(self):
        with patch.object(self.registry, "OpenKey", side_effect=PermissionError("denied")):
            self.assertIs(StartupState.UNKNOWN, self.manager.state())

    def test_nothing_we_do_turns_it_back_on_in_windows(self):
        self.registry.approval = off = flag(3), FakeRegistry.REG_BINARY
        for step in (
                lambda: reconcile_startup_preference(True, self.manager),  # A normal launch.
                lambda: self.registry.values.update(UsageLoop="moved") or reconcile_startup_preference(True, self.manager),
                lambda: self.registry.values.clear() or reconcile_startup_preference(True, self.manager),
                lambda: self.manager.set_enabled(False) or self.manager.set_enabled(True)):
            step()
            self.assertEqual(off, self.registry.approval)
            self.assertIs(StartupState.BLOCKED, self.manager.state())

    def test_the_installer_leaves_windows_own_choice_alone(self):
        script = Path(__file__).parents[1] / "packaging" / "UsageLoop.iss"
        self.assertNotIn("startupapproved", script.read_text(encoding="utf-8-sig").lower())

    def test_linux_is_simply_on_or_off(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = XdgStartupManager("/opt/usageloop/usageloop", config_home=Path(directory))
            self.assertIs(StartupState.OFF, manager.state())
            manager.set_enabled(True)
            self.assertIs(StartupState.ON, manager.state())

    @unittest.skipUnless(sys.platform == "win32", "Windows registry")
    def test_the_same_answers_from_a_real_registry(self):
        import winreg

        base = rf"Software\UsageLoopTests-{uuid.uuid4().hex}"
        run, approved = rf"{base}\Run", rf"{base}\Approved"
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, base)
        for path in (approved, run):
            winreg.CreateKey(winreg.HKEY_CURRENT_USER, path).Close()
            self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, path)
        manager = StartupManager(r"C:\Apps\UsageLoop.exe")
        with patch.object(startup, "_RUN_KEY", run), patch.object(startup, "_APPROVED_KEY", approved):
            self.assertIs(StartupState.OFF, manager.state())
            manager.set_enabled(True)
            self.assertIs(StartupState.ON, manager.state())
            for value, kind, expected in (
                    (flag(1), winreg.REG_BINARY, StartupState.BLOCKED), (flag(3), winreg.REG_BINARY, StartupState.BLOCKED),
                    (flag(0), winreg.REG_BINARY, StartupState.ON), (flag(2), winreg.REG_BINARY, StartupState.ON),
                    (flag(2)[:1], winreg.REG_BINARY, StartupState.UNKNOWN),
                    (flag(3)[:4], winreg.REG_BINARY, StartupState.UNKNOWN),
                    (b"", winreg.REG_BINARY, StartupState.UNKNOWN), (3, winreg.REG_DWORD, StartupState.UNKNOWN),
                    ("x", winreg.REG_SZ, StartupState.UNKNOWN)):
                with self.subTest(value=value):
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, approved, 0, winreg.KEY_SET_VALUE) as key:
                        winreg.SetValueEx(key, "UsageLoop", 0, kind, value)
                    self.assertIs(expected, manager.state())
            manager.set_enabled(False)


if __name__ == "__main__":
    unittest.main()

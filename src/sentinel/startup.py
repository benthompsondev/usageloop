"""Per-user startup registration for the current desktop session."""

from __future__ import annotations

from enum import Enum
import os
from pathlib import Path
from typing import Protocol

from .host import is_linux, xdg_config_home
from .product import PRODUCT


if os.name == "nt":
    import winreg as _winreg
else:  # The registry module does not exist off Windows.
    _winreg = None


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
#: Where Windows Settings and Task Manager keep their own on or off for each Run entry.
_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
_VALUE_NAME = PRODUCT.display_name
_AUTOSTART_FILENAME = "usageloop.desktop"


class StartupState(Enum):
    """Whether signing in will really open UsageLoop."""

    ON = "on"
    OFF = "off"
    #: Registered here, and turned off in Windows Settings or Task Manager.
    BLOCKED = "blocked"
    #: Registered, but what Windows will do with it can't be read or isn't a form we know.
    UNKNOWN = "unknown"


class StartupRegistration(Protocol):
    """The narrow contract the Settings toggle and reconciler depend on."""

    def is_enabled(self) -> bool: ...
    def has_registration(self) -> bool: ...
    def has_valid_current_registration(self) -> bool: ...
    def state(self) -> StartupState: ...
    def set_enabled(self, enabled: bool) -> None: ...


class WindowsStartupManager:
    def __init__(self, executable: str, *, registry=None):
        self.executable = executable
        self.registry = _winreg if registry is None else registry
        if self.registry is None:
            raise OSError("Windows startup registration is unavailable here.")

    @property
    def command(self) -> str:
        return f'"{self.executable}" --background'

    def is_enabled(self) -> bool:
        value = self._registered_command()
        return value == self.command

    def has_registration(self) -> bool:
        return self._registered_command() is not None

    def has_valid_current_registration(self) -> bool:
        return self.is_enabled() and Path(self.executable).is_file()

    def state(self) -> StartupState:
        try:
            registered = self._read(_RUN_KEY)
            if registered is None or registered[0] != self.command:
                return StartupState.OFF
            approval = self._read(_APPROVED_KEY)
        except OSError:
            return StartupState.UNKNOWN
        return StartupState.ON if approval is None else self._approval_state(*approval)

    def _approval_state(self, value: object, kind: int) -> StartupState:
        """What Windows will do with our entry, going by its own flag.

        Microsoft doesn't document this value, and has no supported way to ask
        for an app that isn't packaged. At real sign-ins on Windows Server 2022
        and 2025, an odd first byte kept the entry closed and an even one let it
        open, and Windows Settings showed the same. Settings writes 0 and 1, Task
        Manager 2 and 3, each as 12 bytes: the flag, three zeros and a time.
        Anything else, cut short or damaged included, gets no claim. It's the
        user's answer, so we only ever read it.
        """
        if (kind != self.registry.REG_BINARY or not value or len(value) != 12
                or value[0] > 9 or any(value[1:4])):
            return StartupState.UNKNOWN
        return StartupState.BLOCKED if value[0] % 2 else StartupState.ON

    def _registered_command(self) -> str | None:
        try:
            found = self._read(_RUN_KEY)
        except OSError:
            return None
        return found[0] if found is not None and isinstance(found[0], str) else None

    def _read(self, path: str) -> tuple[object, int] | None:
        """Our value under this key with its type, or None if there isn't one."""
        try:
            key = self.registry.OpenKey(self.registry.HKEY_CURRENT_USER, path, 0, self.registry.KEY_READ)
            try:
                return self.registry.QueryValueEx(key, _VALUE_NAME)
            finally:
                self.registry.CloseKey(key)
        except FileNotFoundError:
            return None

    def set_enabled(self, enabled: bool) -> None:
        key = self.registry.CreateKeyEx(
            self.registry.HKEY_CURRENT_USER,
            _RUN_KEY,
            0,
            self.registry.KEY_SET_VALUE,
        )
        try:
            if enabled:
                self.registry.SetValueEx(
                    key,
                    _VALUE_NAME,
                    0,
                    self.registry.REG_SZ,
                    self.command,
                )
            else:
                try:
                    self.registry.DeleteValue(key, _VALUE_NAME)
                except FileNotFoundError:
                    pass
        finally:
            self.registry.CloseKey(key)


class XdgStartupManager:
    """One freedesktop autostart entry owned by the current Linux user.

    The entry is compared by exact content, so an upgrade that moves the
    executable is detected as "not the current registration" and repaired by
    the same reconciler Windows uses.
    """

    def __init__(self, executable: str, *, config_home: Path | None = None):
        self.executable = str(Path(executable).resolve())
        self.config_home = config_home or xdg_config_home()
        self.path = self.config_home / "autostart" / _AUTOSTART_FILENAME

    @property
    def command(self) -> str:
        # Desktop-entry Exec quoting: a quoted argument escapes backslash and
        # the quote character itself. A path with spaces stays one argument.
        escaped = self.executable.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}" --background'

    @property
    def content(self) -> str:
        return (
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={PRODUCT.display_name}\n"
            f"Comment={PRODUCT.tagline}\n"
            f"Exec={self.command}\n"
            "Icon=usageloop\n"
            "Terminal=false\n"
            "Hidden=false\n"
            "X-GNOME-Autostart-enabled=true\n"
        )

    def is_enabled(self) -> bool:
        try:
            return self.path.read_text(encoding="utf-8") == self.content
        except (OSError, UnicodeDecodeError):
            return False

    def state(self) -> StartupState:
        return StartupState.ON if self.is_enabled() else StartupState.OFF

    def has_registration(self) -> bool:
        return self.path.is_file()

    def has_valid_current_registration(self) -> bool:
        return self.is_enabled() and Path(self.executable).is_file()

    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Replace atomically so a crash cannot leave a half-written entry
            # that the session would try to launch.
            temporary = self.path.with_name(f"{_AUTOSTART_FILENAME}.tmp")
            temporary.write_text(self.content, encoding="utf-8")
            os.replace(temporary, self.path)
            return
        self.path.unlink(missing_ok=True)


def create_startup_manager(executable: str) -> StartupRegistration:
    if is_linux():
        return XdgStartupManager(executable)
    return WindowsStartupManager(executable)


#: Existing Windows call sites and tests keep this public name.
StartupManager = WindowsStartupManager


def reconcile_startup_preference(
    enabled: bool, manager: StartupRegistration
) -> bool:
    """Return the durable preference after safely normalizing per-user startup."""
    if enabled:
        if not manager.is_enabled():
            manager.set_enabled(True)
        return True
    if manager.has_valid_current_registration():
        return True
    if manager.has_registration():
        manager.set_enabled(False)
    return False

"""One answer to "will my next start happen?" for every schedule at once.

Everything here only reads. The Dashboard shows the headline, and the dialog
shows what happens next, what could stop it and how to fix that.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass, replace
import os
import time

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .app_state import AppSettings, ProviderViewState, next_start
from .i18n import tr
from .presentation import OperationalPresentation
from .schedule import FIVE_HOUR_WINDOW_SECONDS
from .startup import StartupState
from .ui_components import CHECK_ICONS, HeaderTile, StatusPill, _schedule_time, icon_label, set_icon_label
from .ui_theme import TOKENS
from .usage_snapshot import _scroll_page, _wrap

PILLS = {"success": "Ready", "warning": "Needs attention", "info": "Waiting"}
#: How long one look at the PC's own settings is good for.
PC_SECONDS = 30
#: UsageLoop is set to open at sign-in, but that's up to Windows, or can't be read.
STARTUP_NOTES = {
    StartupState.BLOCKED: (
        "warning", "UsageLoop is turned off in Windows’ startup settings. Turn it on there so it opens when you sign in."),
    StartupState.UNKNOWN: (
        "info", "UsageLoop can’t tell whether Windows will open it when you sign in. Check that it’s turned on in "
                "Windows’ startup settings."),
}


@dataclass(frozen=True)
class Item:
    """One schedule, or one thing about this PC, with the fix when there is one."""

    tone: str
    title: str
    detail: str = ""
    name: str = ""
    icon: str = ""
    steps: tuple[tuple[str, str], ...] = ()
    last: str = ""
    fix: str = ""
    fix_text: str = ""
    starts_at: float | None = None


def _steps(target: float, now: float, follow) -> tuple[tuple[str, str], ...]:
    """The next start, when its window should end and what comes after it."""
    reset = int(target + FIVE_HOUR_WINDOW_SECONDS)
    after = follow(reset)
    found = [(tr("Next start"), _schedule_time(target, now=now)), (tr("Should reset"), _schedule_time(reset, now=now))]
    if after:
        found.append((tr("Then starts again"), _schedule_time(after, now=now)))
    return tuple(found)


def codex_item(settings: AppSettings, state: ProviderViewState, shown: OperationalPresentation,
               *, now: float, last: str, can_start: bool, fix: tuple[str, str]) -> Item | None:
    if not settings.automation_enabled:
        return None
    entry = dict(name=tr("ChatGPT & Codex"), icon="codex", last=last)
    if shown.tone == "warning":
        return Item("warning", shown.banner_title, shown.banner_detail, fix=fix[0], fix_text=fix[1], **entry)
    try:
        coming = next_start(settings, state, now=now)
        target = settings.automation_paused_until if settings.pause_active(now) else (
            coming.next_action_at if coming is not None else None)
        if target is None:
            return Item("info", tr("Waiting for your first window"),
                        tr("This schedule follows a window you open. Use Codex, or start one now."),
                        fix="start" if can_start else "", fix_text=tr("Start my first window now") if can_start else "",
                        **entry)
        if target <= now:
            return Item("info", tr("Safety checks are due"), shown.banner_detail, **entry)

        def follow(reset):
            ended = replace(state, reset_at=reset, last_verified_at=reset, quota_state="ANCHORED")
            return next_start(settings, ended, now=reset).next_action_at

        return Item("success", tr("Ready for the next start"), steps=_steps(target, now, follow), starts_at=target, **entry)
    except (OSError, OverflowError, ValueError):
        return Item("warning", tr("Schedule needs attention"), tr("The saved schedule cannot be read safely."), **entry)


def provider_item(controls, now: float) -> Item | None:
    """A Gemini or Claude schedule, in the words its own row uses."""
    plan = controls.plan()
    if not controls.supported or not controls.tracking() or not plan.enabled:
        return None
    view = controls.view(now)
    entry = dict(name=controls.name, icon=controls.icon, last=view.last)
    if view.state == "attention":
        signing_in = controls.status in controls.sign_in_problems
        return Item("warning", tr("{0} schedule needs attention").format(controls.name),
                    "\n".join(filter(None, (view.text, view.detail))), fix=controls.provider if signing_in else "",
                    fix_text=view.action_label if signing_in else "", **entry)
    if view.state == "busy":
        return Item("info", view.text, **entry)
    target = plan.opportunity(now, controls.reset).target
    if target is None or target <= now:
        return Item("info", view.detail or view.text, **entry)
    going = replace(plan, paused_until=None)
    return Item("success", tr("Ready for the next start"), starts_at=target, steps=_steps(
        target, now, lambda reset: going.opportunity(reset, reset).target), **entry)


def startup_item(startup: StartupState, platform: str) -> Item:
    if startup is StartupState.ON:
        return Item("success", tr("UsageLoop opens when you sign in to {0}").format(platform))
    if startup is StartupState.OFF:
        return Item("warning", tr("UsageLoop won’t open after a restart"),
                    tr("Updates can restart this PC. Nothing starts until UsageLoop is open again."),
                    fix="startup", fix_text=tr("Turn on"))
    tone, note = STARTUP_NOTES[startup]
    title = "UsageLoop won’t open after a restart" if tone == "warning" else "UsageLoop may not open after a restart"
    return Item(tone, tr(title), tr(note), fix="startup_settings", fix_text=tr("Startup settings"))


def pc_items(startup: StartupState, sleep_minutes: int | None, platform: str) -> tuple[Item, ...]:
    items = [startup_item(startup, platform)]
    if sleep_minutes:
        items.append(Item(
            "info", tr("This PC sleeps after {0} minutes without use").format(sleep_minutes),
            tr("Nothing starts while it sleeps. When it wakes, UsageLoop checks whether a start is still due."),
            fix="power", fix_text=tr("Power settings")))
    elif sleep_minutes == 0:
        items.append(Item("success", tr("This PC isn’t set to sleep by itself")))
    return tuple(items)


def headline(schedules: tuple[Item, ...], pc: tuple[Item, ...], sleep_minutes: int | None, now: float) -> tuple[str, str]:
    """The tone and one short line for the Dashboard, worst news first."""
    blocked = next((item for item in schedules if item.tone == "warning"), None)
    if blocked is not None:
        return "warning", blocked.title
    broken = next((item for item in pc if item.tone == "warning"), None)
    if broken is not None:
        return "warning", broken.title
    waiting = next((item for item in schedules if item.tone == "info"), None)
    if waiting is not None:
        return "info", waiting.title
    unsure = next((item for item in pc if item.fix == "startup_settings"), None)
    if unsure is not None:
        return unsure.tone, unsure.title
    if sleep_minutes and any(item.starts_at and item.starts_at - now > sleep_minutes * 60 for item in schedules):
        return "info", tr("This PC may be asleep then")
    return "success", tr("Ready for the next start")


def sleep_minutes() -> int | None:
    """Minutes without use before Windows sleeps, on the power it has now. 0 is never, None is unknown."""
    if os.name != "nt":
        return None

    class Guid(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    class Power(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ubyte) for name in ("ac", "flag", "percent", "saver")] + [
            ("life", ctypes.c_uint32), ("full", ctypes.c_uint32)]

    # Documented as GUID_SLEEP_SUBGROUP and GUID_STANDBY_TIMEOUT.
    sleep = Guid(0x238C9FA8, 0x0AAD, 0x41ED, (ctypes.c_ubyte * 8)(0x83, 0xF4, 0x97, 0xBE, 0x24, 0x2C, 0x8F, 0x20))
    idle = Guid(0x29F6C1DB, 0x86DA, 0x48C5, (ctypes.c_ubyte * 8)(0x9F, 0xDB, 0xF2, 0xB6, 0x7B, 0x1F, 0x44, 0xDA))
    try:
        power, kernel = ctypes.WinDLL("powrprof"), ctypes.WinDLL("kernel32")
        status, scheme, seconds = Power(), ctypes.c_void_p(), ctypes.c_uint32()
        plugged_in = not kernel.GetSystemPowerStatus(ctypes.byref(status)) or status.ac != 0
        if power.PowerGetActiveScheme(None, ctypes.byref(scheme)):
            return None
        try:
            read = power.PowerReadACValueIndex if plugged_in else power.PowerReadDCValueIndex
            failed = read(None, scheme, ctypes.byref(sleep), ctypes.byref(idle), ctypes.byref(seconds))
        finally:
            kernel.LocalFree(scheme)
        return None if failed else -(-seconds.value // 60)
    except (AttributeError, OSError):
        return None


class PcSettings:
    """What this PC is set to do, read at most twice a minute."""

    def __init__(self, startup):
        self.startup = startup
        self.read_at = None

    def forget(self) -> None:
        self.read_at = None

    def read(self) -> tuple[StartupState, int | None]:
        if self.read_at is None or time.monotonic() - self.read_at > PC_SECONDS:
            self.read_at = time.monotonic()
            self.found = self.startup.state(), sleep_minutes()
        return self.found


class ScheduleCheckDialog(QDialog):
    fix_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("appRoot")
        self.setWindowTitle(tr("Schedule status"))
        self.resize(620, 560)
        self.setMinimumSize(440, 360)
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 20)
        root.setSpacing(16)
        header = QHBoxLayout()
        header.setSpacing(16)
        header.addWidget(HeaderTile("calendar"), 0, Qt.AlignmentFlag.AlignVCenter)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        title = QLabel(tr("Schedule status"))
        title.setObjectName("dialogTitle")
        heading.addWidget(title)
        heading.addWidget(_wrap(tr("See what happens next and what could stop it."), muted=True))
        header.addLayout(heading, 1)
        root.addLayout(header)
        self.page, self.body = _scroll_page()
        root.addWidget(self.page, 1)
        close = QPushButton(tr("Close"))
        close.setObjectName("secondaryButton")
        close.clicked.connect(self.close)
        root.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.shown = None

    def present(self, schedules: tuple[Item, ...], pc: tuple[Item, ...]) -> None:
        if (schedules, pc) == self.shown:
            return  # Keeps the keyboard focus and the scroll position between ticks.
        self.shown = schedules, pc
        while self.body.count():
            widget = self.body.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        for item in schedules:
            self.body.addWidget(self._schedule(item))
        if schedules:
            card, layout = self._card()
            heading = QLabel(tr("This PC"))
            heading.setObjectName("cardTitle")
            layout.addWidget(heading)
            for item in pc:
                layout.addLayout(self._line(item))
            self.body.addWidget(card)
        self.body.addStretch(1)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not event.spontaneous():
            # Show everything without scrolling where the screen has room.
            around = self.height() - self.page.height()
            content = self.body.heightForWidth(self.page.viewport().width())
            self.resize(self.width(), min(content + around, self.screen().availableGeometry().height() - 60))

    @staticmethod
    def _card() -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("allowanceCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        return card, layout

    def _schedule(self, item: Item) -> QFrame:
        card, layout = self._card()
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(icon_label(item.icon, TOKENS.accent, 20), 0, Qt.AlignmentFlag.AlignVCenter)
        name = QLabel(item.name)
        name.setObjectName("cardTitle")
        row.addWidget(name, 1)
        pill = StatusPill()
        pill.set_status(PILLS[item.tone], item.tone)
        row.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(row)
        if item.steps:
            grid = QGridLayout()
            grid.setHorizontalSpacing(18)
            grid.setVerticalSpacing(5)
            grid.setColumnStretch(1, 1)
            for index, (label, value) in enumerate(item.steps):
                caption = QLabel(label)
                caption.setProperty("muted", True)
                amount = _wrap(value)
                amount.setObjectName("scheduleNext" if index == 0 else "checkValue")
                grid.addWidget(caption, index, 0, Qt.AlignmentFlag.AlignVCenter)
                grid.addWidget(amount, index, 1, Qt.AlignmentFlag.AlignVCenter)
            layout.addLayout(grid)
        else:
            layout.addLayout(self._line(item))
        if item.last:
            last = _wrap(item.last)
            last.setObjectName("lastAction")
            layout.addWidget(last)
        return card

    def _line(self, item: Item) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(icon_label(*CHECK_ICONS[item.tone], 18), 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addWidget(_wrap(item.title))
        if item.detail:
            words.addWidget(_wrap(item.detail, muted=True))
        row.addLayout(words, 1)
        if item.fix:
            button = QPushButton(item.fix_text)
            button.setObjectName("secondaryButton")
            button.setAccessibleName(item.fix_text + " · " + item.title)
            button.clicked.connect(lambda _checked=False, fix=item.fix: self.fix_requested.emit(fix))
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        return row


class StartupNote(QFrame):
    """Under the startup switch when Windows has the last word on it."""

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.icon = icon_label("info", TOKENS.warning, 18)
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.words = _wrap("")
        row.addWidget(self.words, 1)
        self.button = QPushButton(tr("Startup settings"))
        self.button.setObjectName("secondaryButton")
        self.button.clicked.connect(lambda: open_startup_settings())
        row.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    def present(self, startup: StartupState) -> None:
        if startup in STARTUP_NOTES:
            tone, note = STARTUP_NOTES[startup]
            set_icon_label(self.icon, *CHECK_ICONS[tone])
            self.words.setText(tr(note))
        self.setVisible(startup in STARTUP_NOTES)


def open_startup_settings() -> None:
    QDesktopServices.openUrl(QUrl("ms-settings:startupapps"))


def open_power_settings() -> None:
    QDesktopServices.openUrl(QUrl("ms-settings:powersleep"))

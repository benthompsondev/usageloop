"""First-run setup for people who may never have used Codex."""

from __future__ import annotations

import os

from PySide6.QtCore import QSignalBlocker, Qt, QTime, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .diagnostics import ConnectionStatus
from .host import platform_label
from .i18n import tr
from .monitoring import MonitoringSettings
from .product import PRODUCT
from .schedule_check import StartupNote
from .startup import StartupState
from .ui_components import HeaderTile, StatusPill, TimeEntry, ToggleSwitch, set_button_icon
from .usage_snapshot import HISTORY_PRIVACY, REFRESH_MINUTES, _scroll_page, _wrap
from .windows_codex import chatgpt_app_target


CHATGPT_DOWNLOAD = "https://chatgpt.com/download/"
LOW_PERCENT = 20


class _Step(QFrame):
    def __init__(self, number: int, title: str, detail: str):
        super().__init__()
        self.setObjectName("allowanceCard")
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 18, 20, 18)
        row.setSpacing(16)
        self.badge = QLabel(str(number))
        self.badge.setObjectName("stepBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setFixedSize(30, 30)
        row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        heading = QHBoxLayout()
        heading.setSpacing(10)
        label = _wrap(tr(title))
        label.setObjectName("cardTitle")
        heading.addWidget(label, 1)
        self.status = StatusPill()
        self.status.hide()
        heading.addWidget(self.status, 0, Qt.AlignmentFlag.AlignTop)
        self.body.addLayout(heading)
        self.detail = _wrap(tr(detail), muted=True)
        self.body.addWidget(self.detail)
        row.addLayout(self.body, 1)

    def add_buttons(self, *buttons: QPushButton) -> None:
        row = QHBoxLayout()
        row.setSpacing(10)
        for button in buttons:
            row.addWidget(button)
        row.addStretch()
        self.body.addSpacing(2)
        self.body.addLayout(row)

    def set_status(self, text: str, tone: str) -> None:
        self.status.set_status(text, tone)
        self.status.show()


def _button(text: str, icon: str) -> QPushButton:
    button = QPushButton(tr(text))
    button.setObjectName("secondaryButton")
    set_button_icon(button, icon, size=16)
    return button


class WelcomeDialog(QDialog):
    """Each choice is separate and starts off. Scheduling still asks before it turns on."""

    look_again = Signal()
    check_requested = Signal()
    usage_requested = Signal()
    preferences_changed = Signal(object)
    schedule_changed = Signal(bool, QTime)

    def __init__(self, settings: MonitoringSettings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle(tr("Welcome to UsageLoop"))
        self.setObjectName("appRoot")
        screen = self.screen().availableGeometry()
        self.resize(660, min(830, screen.height() - 80))
        self.setMinimumSize(480, 440)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(0)
        header = QHBoxLayout()
        header.setSpacing(16)
        header.addWidget(HeaderTile("bar_chart"), 0, Qt.AlignmentFlag.AlignVCenter)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        title = QLabel(tr("Welcome to UsageLoop"))
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        heading.addWidget(title)
        heading.addWidget(_wrap(tr("See how much ChatGPT and Codex you have left, and when it resets."), muted=True))
        header.addLayout(heading, 1)
        root.addLayout(header)
        root.addSpacing(18)

        self.page, layout = _scroll_page()
        self.app_step = _Step(1, "Get the ChatGPT desktop app",
                              "UsageLoop asks the app on this PC how much you have left. The ChatGPT website, phone "
                              "app and older ChatGPT Classic app can’t share that. If you already use Codex, you’re set.")
        self.get_app = _button("Get ChatGPT", "external")
        self.get_app.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(CHATGPT_DOWNLOAD)))
        self.look = _button("Look again", "refresh")
        self.look.clicked.connect(self.look_again)
        self.app_step.add_buttons(self.get_app, self.look)
        layout.addWidget(self.app_step)

        self.sign_in_step = _Step(2, "Sign in to ChatGPT",
                                  "Sign in there with the account you want to follow. UsageLoop never asks for "
                                  "your password.")
        self.open_app = _button("Open ChatGPT", "external")
        self.open_app.clicked.connect(self._open_chatgpt)
        self.open_app.setVisible(chatgpt_app_target() is not None)
        self.check = _button("Check connection", "plug")
        self.check.clicked.connect(self.check_requested)
        self.sign_in_step.add_buttons(self.open_app, self.check)
        layout.addWidget(self.sign_in_step)

        self.schedule_step = _Step(3, "Start your five hours on time",
                                   "Optional. At this time each day, UsageLoop sends one small Codex request so your "
                                   "five-hour window is already counting down when you sit down to work. It starts the "
                                   "next one after each reset and rests overnight.")
        self.schedule = ToggleSwitch(tr("Start my first window each day at"))
        self.start_time = TimeEntry()
        self.start_time.setAccessibleName(tr("First start"))
        row = QHBoxLayout()
        row.setContentsMargins(56, 0, 0, 0)  # Under the words, not the switch.
        row.addWidget(self.start_time)
        row.addStretch()
        self.schedule_step.body.addWidget(self.schedule)
        self.schedule_step.body.addLayout(row)
        self.startup = ToggleSwitch(tr("Start {0} with {1}").format(PRODUCT.display_name, platform_label()))
        self.schedule_step.body.addWidget(self.startup)
        self.startup_note = StartupNote()
        self.schedule_step.body.addWidget(self.startup_note)
        self.schedule.toggled.connect(lambda on: self.schedule_changed.emit(on, self.start_time.time()))
        self.start_time.timeChanged.connect(
            lambda chosen: self.schedule_changed.emit(True, chosen) if self.schedule.isChecked() else None)
        layout.addWidget(self.schedule_step)

        self.extras_step = _Step(4, "Choose any extras",
                                 "All of these are optional and only read your usage. You can change them in Settings.")
        self.background = ToggleSwitch(tr("Check every {0} minutes while UsageLoop is open").format(REFRESH_MINUTES))
        self.low = ToggleSwitch(tr("Tell me when {0}% is left").format(LOW_PERCENT))
        self.keep = ToggleSwitch(tr("Keep usage history on this PC"))
        self.keep.setToolTip(tr(HISTORY_PRIVACY))
        for toggle in (self.background, self.low, self.keep):
            toggle.toggled.connect(self._emit_preferences)
            self.extras_step.body.addWidget(toggle)
        layout.addWidget(self.extras_step)
        layout.addStretch()
        root.addWidget(self.page, 1)
        root.addSpacing(14)
        rule = QFrame()
        rule.setObjectName("footerRule")
        rule.setFixedHeight(1)
        root.addWidget(rule)
        root.addSpacing(14)
        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.finish = QPushButton(tr("See my usage"))
        self.finish.setObjectName("primaryButton")
        self.finish.clicked.connect(self._finish)
        later = QPushButton(tr("Do this later"))
        later.setObjectName("secondaryButton")
        later.clicked.connect(self.close)
        footer.addStretch()
        footer.addWidget(later)
        footer.addWidget(self.finish)
        root.addLayout(footer)
        self.set_preferences(settings)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not event.spontaneous():
            # Switch labels don't wrap, and some languages need more room for them.
            around = self.width() - self.page.viewport().width()
            needed = self.page.widget().minimumSizeHint().width() + around
            self.setMinimumWidth(min(max(480, needed), self.screen().availableGeometry().width()))

    def set_preferences(self, settings: MonitoringSettings) -> None:
        self.settings = settings
        with QSignalBlocker(self.background), QSignalBlocker(self.low), QSignalBlocker(self.keep):
            self.background.setChecked(settings.interval_minutes > 0)
            self.low.setChecked(settings.low_allowance > 0)
            self.keep.setChecked(settings.keep_history)

    def offer_schedule(self, offered: bool) -> None:
        self.schedule_step.setVisible(offered)
        self.extras_step.badge.setText("4" if offered else "3")

    def set_schedule(self, enabled: bool, start: QTime) -> None:
        with QSignalBlocker(self.schedule), QSignalBlocker(self.start_time):
            self.schedule.setChecked(enabled)
            self.start_time.setTime(start)

    def set_startup(self, with_pc: bool, startup: StartupState) -> None:
        with QSignalBlocker(self.startup):
            self.startup.setChecked(with_pc)
        self.startup_note.present(startup)

    def _emit_preferences(self) -> None:
        current = self.settings
        self.preferences_changed.emit(MonitoringSettings(
            (current.interval_minutes or REFRESH_MINUTES) if self.background.isChecked() else 0,
            current.remind_week, current.remind_day,
            (current.low_allowance or LOW_PERCENT) if self.low.isChecked() else 0,
            self.keep.isChecked()))

    def present(self, *, installed: bool, looking: bool, checking: bool, busy: bool,
                connection: ConnectionStatus | None) -> None:
        if looking:
            self.app_step.set_status("Looking…", "info")
        else:
            self.app_step.set_status("Found" if installed else "Not found", "success" if installed else "warning")
        self.get_app.setVisible(not installed and not looking)
        self.look.setVisible(not installed)
        self.look.setEnabled(not busy and not looking)
        connected = connection == ConnectionStatus.CONNECTED
        if not installed:
            self.sign_in_step.status.hide()
        elif checking:
            self.sign_in_step.set_status("Checking…", "info")
        elif connected:
            self.sign_in_step.set_status("Connected", "success")
        elif connection is None:
            self.sign_in_step.set_status("Not checked", "neutral")
        else:
            self.sign_in_step.set_status(
                "Sign-in needed" if connection == ConnectionStatus.SIGN_IN_REQUIRED else "Not connected", "warning")
        self.check.setEnabled(installed and not busy)
        self.open_app.setEnabled(installed)
        self.finish.setEnabled(connected and not busy)

    def _open_chatgpt(self) -> None:
        target = chatgpt_app_target()
        if target is not None:
            try:
                os.startfile(target)  # type: ignore[attr-defined]
            except OSError:
                self.open_app.setEnabled(False)

    def _finish(self) -> None:
        self.close()
        self.usage_requested.emit()

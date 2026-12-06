"""A short read-only view of Codex allowance and banked resets."""

import time

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .activity import activity_time
from .i18n import tr
from .quota import QuotaSnapshot, QuotaWindow, select_five_hour, select_weekly


REFRESH_INTERVAL_MS = 5 * 60 * 1000


class UsageSnapshotDialog(QDialog):
    read_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.snapshot: QuotaSnapshot | None = None
        self.runtime_identity: str | None = None
        self.setWindowTitle(tr("Usage snapshot"))
        self.setObjectName("appRoot")
        self.resize(540, 350)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        title = QLabel(tr("Usage snapshot"))
        title.setObjectName("pageTitle")
        root.addWidget(title)
        intro = QLabel(tr("One read from Codex. No model request is sent."))
        intro.setWordWrap(True)
        intro.setProperty("muted", True)
        root.addWidget(intro)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(10)
        grid.setColumnMinimumWidth(0, 144)
        grid.setColumnStretch(1, 1)
        self.five_hour = self._add_row(grid, 0, tr("Current 5-hour window"))
        self.weekly = self._add_row(grid, 1, tr("Weekly allowance"))
        self.reset_credits = self._add_row(grid, 2, tr("Banked resets"))
        root.addLayout(grid)
        self.last_checked = QLabel()
        self.last_checked.setWordWrap(True)
        self.last_checked.setProperty("muted", True)
        root.addWidget(self.last_checked)
        note = QLabel(tr("Reported reset times can change. A snapshot does not confirm a window start."))
        note.setWordWrap(True)
        note.setProperty("muted", True)
        root.addWidget(note)
        self.read_status = QLabel()
        self.read_status.setWordWrap(True)
        self.read_status.hide()
        root.addWidget(self.read_status)

        self.auto_refresh = QCheckBox(tr("Refresh every 5 minutes while open"))
        self.auto_refresh.toggled.connect(self._update_timer)
        root.addWidget(self.auto_refresh)
        controls = QHBoxLayout()
        self.refresh_button = QPushButton(tr("Refresh usage"))
        self.refresh_button.setObjectName("secondaryButton")
        self.refresh_button.clicked.connect(self.read_requested)
        controls.addWidget(self.refresh_button)
        controls.addStretch()
        close = QPushButton(tr("Close"))
        close.setObjectName("secondaryButton")
        close.clicked.connect(self.close)
        controls.addWidget(close)
        root.addLayout(controls)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(REFRESH_INTERVAL_MS)
        self.refresh_timer.timeout.connect(self.read_requested)
        self.present(now=time.time())

    @staticmethod
    def _add_row(grid: QGridLayout, row: int, title: str) -> QLabel:
        name = QLabel(title)
        name.setObjectName("secondaryMetric")
        name.setWordWrap(True)
        value = QLabel()
        value.setWordWrap(True)
        grid.addWidget(name, row, 0)
        grid.addWidget(value, row, 1)
        return value

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_timer()

    def hideEvent(self, event) -> None:
        self.refresh_timer.stop()
        super().hideEvent(event)

    def _update_timer(self) -> None:
        if self.isVisible() and self.auto_refresh.isChecked():
            self.refresh_timer.start()
        else:
            self.refresh_timer.stop()

    def set_reading(self, reading: bool) -> None:
        self.refresh_button.setEnabled(not reading)
        self.read_status.setText(tr("Reading Codex usage…") if reading else "")
        self.read_status.setVisible(reading)

    def set_status(self, message: str) -> None:
        self.set_reading(False)
        self.read_status.setText(message)
        self.read_status.show()

    def set_snapshot(self, snapshot: QuotaSnapshot | None, runtime_identity: str | None) -> None:
        self.snapshot = snapshot
        self.runtime_identity = runtime_identity
        self.set_reading(False)
        self.present(now=time.time())

    def present(self, *, now: float) -> None:
        snapshot = self.snapshot
        selected = select_five_hour(snapshot).window if snapshot is not None else None
        five_hour = selected if selected is not None and selected.limit_id == "codex" else None
        weekly = select_weekly(snapshot) if snapshot is not None else None
        self.five_hour.setText(_window_text(five_hour, now=now))
        self.weekly.setText(_window_text(weekly, now=now))
        count = snapshot.reset_credit_count if snapshot is not None else None
        self.reset_credits.setText(str(count) if count is not None else tr("Not reported"))
        self.last_checked.setText(
            tr("Last checked: {0}").format(activity_time(snapshot.observed_at))
            if snapshot is not None else tr("Not checked")
        )


def _window_text(window: QuotaWindow | None, *, now: float) -> str:
    if window is None:
        return tr("Not reported")
    remaining = tr("{0:g}% remaining").format(100 - window.used_percent)
    if window.resets_at is None:
        return remaining + "\n" + tr("reset time unavailable")
    if window.resets_at <= now:
        return remaining + "\n" + tr("Reset time passed. Refresh for current usage.")
    return remaining + "\n" + tr("Reset: {0}").format(activity_time(window.resets_at))

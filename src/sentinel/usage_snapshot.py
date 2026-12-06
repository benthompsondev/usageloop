"""Usage monitor surfaces. These display server readings, not scheduler evidence."""

from math import ceil
import time

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QProgressBar, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from .activity import activity_time
from .i18n import tr, ui_locale
from .monitoring import (
    BACKGROUND_INTERVALS, DAY, LOW_ALLOWANCE_THRESHOLDS, BankedReset, MonitoringSettings,
    MonitoringSnapshot, TokenActivity, reset_advice,
)
from .quota import QuotaWindow


def window_label(name: str) -> str:
    return tr({"five_hour": "Current 5-hour window", "weekly": "Weekly allowance",
               "monthly": "Monthly allowance"}[name])


def advice_text(snapshot: MonitoringSnapshot, reset: BankedReset, *, now: float, interval: int) -> str:
    advice, name = reset_advice(snapshot, reset, now=now, interval_minutes=interval)
    if advice == "consider":
        return tr("{0} is low and refreshes after this expires. If you need more, check whether you can use this reset in Codex.").format(window_label(name))
    if advice == "wait":
        return tr("{0} is due to refresh before this expires. If your remaining allowance will last, you can wait.").format(window_label(name))
    return tr("Check eligibility and coverage in Codex.")


def _wrap(text: str = "", *, muted: bool = False) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    if muted:
        label.setProperty("muted", True)
    return label


def _scroll_page() -> tuple[QScrollArea, QVBoxLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    surface = QWidget()
    layout = QVBoxLayout(surface)
    layout.setContentsMargins(0, 10, 8, 0)
    layout.setSpacing(10)
    scroll.setWidget(surface)
    return scroll, layout


class MonitoringOptions(QWidget):
    changed = Signal(object)

    def __init__(self, settings: MonitoringSettings):
        super().__init__()
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.interval = QComboBox()
        for minutes in BACKGROUND_INTERVALS:
            text = tr("Off") if minutes == 0 else tr("Every {0} min").format(minutes)
            self.interval.addItem(text, minutes)
        form.addRow(tr("Background refresh"), self.interval)
        self.low = QComboBox()
        for value in LOW_ALLOWANCE_THRESHOLDS:
            text = tr("Off") if value == 0 else tr("{0:g}% remaining").format(value)
            self.low.addItem(text, value)
        form.addRow(tr("Low-allowance alert"), self.low)
        self.week = QCheckBox(tr("Remind me within 7 days"))
        self.day = QCheckBox(tr("Remind me within 1 day"))
        reminders = QWidget()
        controls = QVBoxLayout(reminders)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(self.week)
        controls.addWidget(self.day)
        form.addRow(tr("Banked reset reminders"), reminders)
        self.set_preferences(settings)
        self.interval.currentIndexChanged.connect(self._emit_preferences)
        self.low.currentIndexChanged.connect(self._emit_preferences)
        self.week.toggled.connect(self._emit_preferences)
        self.day.toggled.connect(self._emit_preferences)

    def set_preferences(self, settings: MonitoringSettings) -> None:
        with QSignalBlocker(self.interval), QSignalBlocker(self.low), QSignalBlocker(self.week), QSignalBlocker(self.day):
            self.interval.setCurrentIndex(self.interval.findData(settings.interval_minutes))
            self.low.setCurrentIndex(self.low.findData(settings.low_allowance))
            self.week.setChecked(settings.remind_week)
            self.day.setChecked(settings.remind_day)

    def _emit_preferences(self) -> None:
        self.changed.emit(MonitoringSettings(self.interval.currentData(), self.week.isChecked(),
                                            self.day.isChecked(), self.low.currentData()))


class UsageSnapshotDialog(QDialog):
    read_requested = Signal()
    activity_requested = Signal()
    connection_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.snapshot: MonitoringSnapshot | None = None
        self.interval_minutes = 0
        self.setWindowTitle(tr("Usage snapshot"))
        self.setObjectName("appRoot")
        self.resize(650, 630)
        self.setMinimumSize(460, 380)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        title = QLabel(tr("Usage snapshot"))
        title.setObjectName("pageTitle")
        root.addWidget(title)
        root.addWidget(_wrap(tr("One read from Codex. No model request is sent."), muted=True))

        self.tabs = QTabWidget()
        overview, overview_layout = _scroll_page()
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(10)
        grid.setColumnMinimumWidth(0, 160)
        grid.setColumnStretch(1, 1)
        self.five_hour = self._add_row(grid, 0, window_label("five_hour"))
        self.weekly = self._add_row(grid, 1, window_label("weekly"))
        self.monthly = self._add_row(grid, 2, window_label("monthly"))
        self.monthly_title = grid.itemAtPosition(2, 0).widget()
        overview_layout.addLayout(grid)

        self.last_checked = _wrap(muted=True)
        overview_layout.addWidget(self.last_checked)
        overview_layout.addWidget(_wrap(tr("Reported reset times can change. A snapshot does not confirm a window start."), muted=True))
        credit_title = QLabel(tr("Banked resets"))
        credit_title.setObjectName("sectionTitle")
        overview_layout.addWidget(credit_title)
        self.reset_credits = _wrap()
        self.reset_details = _wrap(muted=True)
        overview_layout.addWidget(self.reset_credits)
        overview_layout.addWidget(self.reset_details)
        overview_layout.addWidget(_wrap(tr("To use a reset, open Codex Settings → Usage & billing → Usage limit resets."), muted=True))
        overview_layout.addStretch()
        self.tabs.addTab(overview, tr("Allowance"))

        activity, activity_layout = _scroll_page()
        activity_layout.addWidget(_wrap(tr("Daily token activity reported by Codex. Tokens do not measure subscription allowance."), muted=True))
        self.activity_status = _wrap(tr("Not checked"), muted=True)
        activity_layout.addWidget(self.activity_status)
        self.activity_total = _wrap()
        activity_layout.addWidget(self.activity_total)
        self.activity_grid = QGridLayout()
        self.activity_grid.setColumnStretch(1, 1)
        self.activity_grid.setVerticalSpacing(2)
        activity_layout.addLayout(self.activity_grid)
        activity_layout.addStretch()
        self.tabs.addTab(activity, tr("Token activity"))
        root.addWidget(self.tabs, 1)

        self.read_status = _wrap(muted=True)
        self.read_status.hide()
        status_row = QHBoxLayout()
        status_row.addWidget(self.read_status, 1)
        self.connection_button = QPushButton(tr("Check connection"))
        self.connection_button.setObjectName("secondaryButton")
        self.connection_button.clicked.connect(self.connection_requested)
        self.connection_button.hide()
        status_row.addWidget(self.connection_button)
        root.addLayout(status_row)
        controls = QHBoxLayout()
        self.refresh_button = QPushButton(tr("Refresh usage"))
        self.refresh_button.setObjectName("secondaryButton")
        self.refresh_button.clicked.connect(self.read_requested)
        self.activity_button = QPushButton(tr("Read token activity"))
        self.activity_button.setObjectName("secondaryButton")
        self.activity_button.clicked.connect(self.activity_requested)
        controls.addWidget(self.refresh_button)
        controls.addWidget(self.activity_button)
        controls.addStretch()
        close = QPushButton(tr("Close"))
        close.setObjectName("secondaryButton")
        close.clicked.connect(self.close)
        controls.addWidget(close)
        root.addLayout(controls)
        self.tabs.currentChanged.connect(self._show_actions)
        self._show_actions(0)
        self.present(now=time.time())

    @staticmethod
    def _add_row(grid: QGridLayout, row: int, title: str) -> QLabel:
        name = _wrap(title)
        name.setObjectName("secondaryMetric")
        value = _wrap()
        grid.addWidget(name, row, 0)
        grid.addWidget(value, row, 1)
        return value

    def _show_actions(self, index: int) -> None:
        self.refresh_button.setVisible(index == 0)
        self.activity_button.setVisible(index == 1)

    def set_reading(self, reading: bool) -> None:
        for button in (self.refresh_button, self.activity_button):
            button.setEnabled(not reading)
        self.read_status.setText(tr("Reading Codex usage…") if reading else "")
        self.read_status.setVisible(reading)
        self.connection_button.hide()

    def set_status(self, message: str, *, troubleshoot: bool = False) -> None:
        self.set_reading(False)
        self.read_status.setText(message)
        self.read_status.show()
        self.connection_button.setVisible(troubleshoot)

    def set_snapshot(self, snapshot: MonitoringSnapshot | None) -> None:
        self.snapshot = snapshot
        self.set_reading(False)
        self.present(now=time.time())

    def set_activity(self, activity: TokenActivity | None) -> None:
        self.set_reading(False)
        self.activity_status.setText(
            tr("Last checked: {0}").format(activity_time(activity.observed_at))
            if activity else tr("Not checked")
        )
        total = activity.lifetime_tokens if activity else None
        self.activity_total.setText(
            tr("Lifetime tokens: {0}").format(ui_locale().toString(total)) if total is not None else ""
        )
        while self.activity_grid.count():
            self.activity_grid.takeAt(0).widget().deleteLater()
        if activity is None:
            return
        if activity.days is None:
            self.activity_grid.addWidget(_wrap(tr("Daily activity not reported"), muted=True), 0, 0, 1, 3)
            return
        peak = max((tokens for _, tokens in activity.days if tokens is not None), default=0)
        for row, (date, tokens) in enumerate(activity.days):
            self.activity_grid.addWidget(QLabel(date.isoformat()), row, 0)
            bar = QProgressBar()
            bar.setObjectName("activityBar")
            bar.setRange(0, 1000)
            bar.setValue(round(1000 * tokens / peak) if tokens is not None and peak else 0)
            bar.setTextVisible(False)
            bar.setEnabled(tokens is not None)
            bar.setFixedHeight(6)
            value = ui_locale().toString(tokens) if tokens is not None else tr("No data")
            bar.setAccessibleName(f"{date.isoformat()} · {value}")
            self.activity_grid.addWidget(bar, row, 1)
            self.activity_grid.addWidget(QLabel(value), row, 2)

    def present(self, *, now: float) -> None:
        snapshot = self.snapshot
        for name, label in (("five_hour", self.five_hour), ("weekly", self.weekly), ("monthly", self.monthly)):
            window = snapshot.window(name) if snapshot else None
            label.setText(_window_text(window, now=now))
        has_monthly = snapshot is not None and snapshot.window("monthly") is not None
        self.monthly.setVisible(has_monthly)
        self.monthly_title.setVisible(has_monthly)
        count = snapshot.quota.reset_credit_count if snapshot else None
        self.reset_credits.setText(str(count) if count is not None else tr("Not reported"))
        self.reset_details.setText(_reset_details(snapshot, now=now, interval=self.interval_minutes))
        self.reset_details.setVisible(bool(self.reset_details.text()))
        self.last_checked.setText(
            tr("Last checked: {0}").format(activity_time(snapshot.quota.observed_at))
            if snapshot else tr("Not checked")
        )
        if snapshot and not snapshot.is_fresh(now, self.interval_minutes):
            self.last_checked.setText(self.last_checked.text() + " · " + tr("Older reading"))


def _window_text(window: QuotaWindow | None, *, now: float) -> str:
    if window is None:
        return tr("Not reported")
    remaining = tr("{0:g}% remaining").format(100 - window.used_percent)
    if window.resets_at is None:
        return remaining + "\n" + tr("reset time unavailable")
    if window.resets_at <= now:
        return remaining + "\n" + tr("Reset time passed. Refresh for current usage.")
    return remaining + "\n" + tr("Reset: {0}").format(activity_time(window.resets_at))


def _reset_details(snapshot: MonitoringSnapshot | None, *, now: float, interval: int) -> str:
    if snapshot is None or not snapshot.quota.reset_credit_count:
        return ""
    lines = []
    for reset in snapshot.resets or ():
        expires = reset.expires_at
        if expires is None:
            line = tr("Expiration not reported")
        elif expires <= now:
            line = tr("Expiry passed: {0}").format(activity_time(expires))
        else:
            seconds = expires - now
            if seconds >= DAY:
                distance = tr("{0}d {1}h").format(int(seconds // DAY), int(seconds % DAY // 3600))
            else:
                hours, minutes = divmod(ceil(seconds / 60), 60)
                distance = tr("{0}h {1}m").format(hours, minutes)
            line = tr("Expires {0} · {1} left").format(activity_time(expires), distance)
        if reset.granted_at is not None:
            line += "\n" + tr("Received: {0}").format(activity_time(reset.granted_at))
        if expires is None or expires > now:
            line += "\n" + advice_text(snapshot, reset, now=now, interval=interval)
        lines.append(line)
    if len(lines) < snapshot.quota.reset_credit_count:
        lines.append(tr("Codex has not reported details for every available reset."))
    return "\n\n".join(lines)


def tray_allowance(snapshot: MonitoringSnapshot | None, *, now: float, interval: int) -> str:
    if snapshot is None:
        return ""
    if not snapshot.is_fresh(now, interval):
        return tr("Usage reading is old")
    values = []
    for name, pattern in (("five_hour", "5h {0:g}% left"), ("weekly", "Week {0:g}% left"),
                          ("monthly", "Month {0:g}% left")):
        window = snapshot.window(name)
        if window is not None and window.resets_at is not None and window.resets_at > now:
            values.append(tr(pattern).format(100 - window.used_percent))
    return " · ".join(values) if values else tr("No current allowance reading")

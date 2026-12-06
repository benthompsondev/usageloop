"""Usage monitor surfaces. These display server readings, not scheduler evidence."""

from math import ceil
import time

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QProgressBar, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from .activity import activity_time
from .i18n import tr, ui_locale
from .monitoring import (
    BACKGROUND_INTERVALS, DAY, WEEK, LOW_ALLOWANCE_THRESHOLDS, BankedReset, MonitoringSettings,
    MonitoringSnapshot, TokenActivity, reset_advice,
)
from .quota import QuotaWindow
from .ui_components import StatusPill, make_surface_card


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


class UsageCards:
    """Dashboard cards share the quick view's latest read-only snapshot."""

    def __init__(self):
        self.allowance, allowance = make_surface_card(tr("Allowance overview"))
        self.metrics = {}
        self.countdown = _wrap()
        self.countdown.setObjectName("reportedCountdown")
        self.countdown.hide()
        self.pace = _wrap(muted=True)
        self.pace.setToolTip(tr("An even-use guide compares allowance used with time elapsed at the last check. It cannot predict future usage."))
        for name in ("five_hour", "weekly", "monthly"):
            metric = QFrame()
            metric.setObjectName("usageMetric")
            layout = QVBoxLayout(metric)
            layout.setContentsMargins(13, 11, 13, 11)
            layout.setSpacing(5)
            row = QHBoxLayout()
            label = _wrap(window_label(name))
            label.setObjectName("secondaryMetric")
            value = QLabel()
            value.setObjectName("weeklyValue")
            row.addWidget(label, 1)
            row.addWidget(value)
            layout.addLayout(row)
            if name == "five_hour":
                layout.addWidget(self.countdown)
            bar = QProgressBar()
            bar.setObjectName("weeklyBar")
            bar.setRange(0, 100)
            bar.setFixedHeight(6)
            bar.setTextVisible(False)
            layout.addWidget(bar)
            reset = _wrap(muted=True)
            layout.addWidget(reset)
            if name == "five_hour":
                layout.addWidget(self.pace)
            allowance.addWidget(metric)
            self.metrics[name] = (metric, value, bar, reset)

        self.banked, banked = make_surface_card(tr("Banked resets"))
        count_row = QHBoxLayout()
        self.reset_count = _wrap()
        self.reset_count.setObjectName("weeklyValue")
        count_row.addWidget(self.reset_count, 1)
        self.urgency = StatusPill()
        count_row.addWidget(self.urgency)
        banked.addLayout(count_row)
        self.expiry = _wrap(muted=True)
        banked.addWidget(self.expiry)
        self.guidance = _wrap()
        banked.addWidget(self.guidance)
        self.reset_details_button = QPushButton(tr("See reset details"))
        self.reset_details_button.setObjectName("secondaryButton")
        banked.addWidget(self.reset_details_button, 0, Qt.AlignmentFlag.AlignLeft)

    def present(self, snapshot: MonitoringSnapshot | None, *, now: float, interval: int,
                verified_reset_at: int | None = None) -> None:
        latest = snapshot is not None and snapshot.is_fresh(now, interval)
        self.countdown.setText(window_countdown(snapshot, now=now, interval=interval,
                                                 verified_reset_at=verified_reset_at))
        self.countdown.setVisible(bool(self.countdown.text()))
        pace = snapshot.five_hour_pace(now=now, interval_minutes=interval) if snapshot else None
        self.pace.setText(tr("Even-use guide · {0}% used · {1}% of window elapsed").format(*pace) if pace else "")
        self.pace.setVisible(pace is not None)
        for name, (metric, value, bar, reset) in self.metrics.items():
            window = snapshot.window(name) if snapshot else None
            metric.setVisible(name != "monthly" or window is not None)
            if window is not None:
                remaining = 100 - window.used_percent
                value.setText(tr("{0:g}% remaining").format(remaining))
                bar.setValue(int(remaining))
                reset.setText(_reset_time(window, now=now))
            else:
                value.setText("—")
                bar.setValue(0)
                reset.setText(tr("Not reported" if snapshot else "Not checked"))
            bar.setEnabled(window is not None)
            bar.setAccessibleName(f"{window_label(name)} · {value.text()}")
            low = bool(latest and window is not None and window.used_percent >= 90
                       and (window.resets_at is None or window.resets_at > now))
            if bar.property("low") != low:
                bar.setProperty("low", low)
                bar.style().unpolish(bar)
                bar.style().polish(bar)

        count = snapshot.quota.reset_credit_count if snapshot else None
        next_reset = next_reported_reset(snapshot, now=now)
        expired = _has_passed_reset(snapshot, now=now)
        self.reset_details_button.setVisible(bool(count))
        self.urgency.hide()
        self.guidance.hide()
        if count is None:
            self.reset_count.setText(tr("Not reported" if snapshot else "Not checked"))
            self.expiry.setText(tr("Codex didn’t report a reset count." if snapshot else "Refresh usage to check for banked resets."))
            return
        self.reset_count.setText(tr("Last reported: {0}" if not latest or expired else "{0} available").format(count))
        if not latest or expired:
            self.expiry.setText(tr("Refresh usage to check which resets are still available."))
            return
        if count == 0:
            self.expiry.setText(tr("There are no banked resets available."))
        elif next_reset is None:
            self.expiry.setText(tr("Expiration not reported"))
        else:
            expires = next_reset.expires_at
            self.expiry.setText(tr("Next reported expiry: {0}").format(activity_time(expires)))
            self.urgency.set_status(tr("{0} left").format(_time_left(expires - now)),
                                    "warning" if expires - now <= WEEK else "info")
            self.urgency.show()
            self.guidance.setText(advice_text(snapshot, next_reset, now=now, interval=interval))
            self.guidance.show()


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
    ALLOWANCE_TAB = 0
    RESETS_TAB = 1
    ACTIVITY_TAB = 2

    read_requested = Signal()
    activity_requested = Signal()
    connection_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.snapshot: MonitoringSnapshot | None = None
        self.interval_minutes = 0
        self.reset_rows: list[tuple[BankedReset, QLabel, StatusPill, QLabel]] = []
        self.setWindowTitle(tr("Usage snapshot"))
        self.setObjectName("appRoot")
        self.resize(650, 650)
        self.setMinimumSize(460, 380)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        title = QLabel(tr("Usage snapshot"))
        title.setObjectName("pageTitle")
        root.addWidget(title)

        self.tabs = QTabWidget()
        overview, overview_layout = _scroll_page()
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.five_hour = self._add_row(grid, 0, window_label("five_hour"))
        self.weekly = self._add_row(grid, 1, window_label("weekly"))
        self.monthly = self._add_row(grid, 2, window_label("monthly"))
        self.monthly_title = grid.itemAtPosition(2, 0).widget()
        overview_layout.addLayout(grid)

        self.last_checked = _wrap(muted=True)
        root.addWidget(self.last_checked)
        overview_layout.addWidget(_wrap(tr("Reported reset times can change. A snapshot does not confirm a window start."), muted=True))
        self.reset_quick_button = QPushButton(tr("See reset details"))
        self.reset_quick_button.setObjectName("secondaryButton")
        self.reset_quick_button.clicked.connect(lambda: self.tabs.setCurrentIndex(self.RESETS_TAB))
        overview_layout.addWidget(self.reset_quick_button, 0, Qt.AlignmentFlag.AlignLeft)
        overview_layout.addStretch()
        self.tabs.addTab(overview, tr("Allowance"))

        resets, resets_layout = _scroll_page()
        self.reset_credits = _wrap()
        self.reset_credits.setObjectName("weeklyValue")
        self.reset_summary = _wrap(muted=True)
        count_row = QHBoxLayout()
        count_row.setSpacing(8)
        count_row.addWidget(self.reset_credits)
        count_row.addWidget(self.reset_summary, 1)
        resets_layout.addLayout(count_row)
        self.reset_rows_layout = QVBoxLayout()
        self.reset_rows_layout.setSpacing(8)
        resets_layout.addLayout(self.reset_rows_layout)
        self.reset_details = _wrap(muted=True)
        resets_layout.addWidget(self.reset_details)
        resets_layout.addWidget(_wrap(tr("To use a reset, open Codex Settings → Usage & billing → Usage limit resets."), muted=True))
        reset_help = QPushButton(tr("How banked resets work"))
        reset_help.setObjectName("secondaryButton")
        reset_help.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://help.openai.com/en/articles/20001498-how-resets-work-in-codex")))
        resets_layout.addWidget(reset_help, 0, Qt.AlignmentFlag.AlignLeft)
        resets_layout.addStretch()
        self.tabs.addTab(resets, tr("Banked resets"))

        activity, activity_layout = _scroll_page()
        activity_layout.addWidget(_wrap(tr("Tokens measure how much text Codex processed. Allowance is shown separately. Dates are UTC."), muted=True))
        self.activity_status = _wrap(tr("Not checked"), muted=True)
        activity_layout.addWidget(self.activity_status)
        self.activity_recent = _wrap()
        self.activity_recent.setObjectName("secondaryMetric")
        self.activity_recent.hide()
        activity_layout.addWidget(self.activity_recent)
        self.activity_grid = QGridLayout()
        self.activity_grid.setColumnStretch(1, 1)
        self.activity_grid.setVerticalSpacing(2)
        activity_layout.addLayout(self.activity_grid)
        self.activity_total = _wrap(muted=True)
        activity_layout.addWidget(self.activity_total)
        activity_layout.addStretch()
        self.tabs.addTab(activity, tr("Codex activity"))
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
        self.activity_button = QPushButton(tr("Load activity"))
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
        self._show_actions(self.ALLOWANCE_TAB)
        self.finished.connect(lambda: self.set_activity(None))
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
        self.refresh_button.setVisible(index != self.ACTIVITY_TAB)
        self.activity_button.setVisible(index == self.ACTIVITY_TAB)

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
        if snapshot is not self.snapshot:
            self._set_reset_rows(snapshot.resets if snapshot and snapshot.resets else ())
        self.snapshot = snapshot
        self.set_reading(False)
        self.present(now=time.time())

    def _set_reset_rows(self, resets: tuple[BankedReset, ...]) -> None:
        self.reset_rows.clear()
        while self.reset_rows_layout.count():
            row = self.reset_rows_layout.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        for reset in resets:
            card = QFrame()
            card.setObjectName("usageMetric")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(13, 11, 13, 11)
            layout.setSpacing(5)
            heading = QHBoxLayout()
            expiry = _wrap()
            expiry.setObjectName("sectionTitle")
            urgency = StatusPill()
            heading.addWidget(expiry, 1)
            heading.addWidget(urgency)
            layout.addLayout(heading)
            detail = _wrap(muted=True)
            layout.addWidget(detail)
            self.reset_rows.append((reset, expiry, urgency, detail))
            self.reset_rows_layout.addWidget(card)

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
        self.activity_recent.hide()
        if activity is None:
            return
        if activity.days is None:
            self.activity_grid.addWidget(_wrap(tr("Daily activity not reported"), muted=True), 0, 0, 1, 3)
            return
        recent = [(day, tokens) for day, tokens in activity.days[-7:] if tokens is not None]
        if recent:
            total = sum(tokens for _, tokens in recent)
            formatted = ui_locale().toString(total) if total <= 2**63 - 1 else str(total)
            summary = tr("Last 7 days · {0} tokens across {1} reported days").format(formatted, len(recent))
            if total and len(recent) > 1:
                busiest_day, _ = max(recent, key=lambda row: row[1])
                summary += "\n" + tr("Busiest reported day: {0}").format(busiest_day.isoformat())
            self.activity_recent.setText(summary)
            self.activity_recent.show()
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
        fresh = snapshot is not None and snapshot.is_fresh(now, self.interval_minutes)
        count = snapshot.quota.reset_credit_count if snapshot else None
        self.reset_credits.setText(str(count) if count is not None else tr("Not reported"))
        expired = _has_passed_reset(snapshot, now=now)
        self.reset_summary.setText(
            tr("Last reported") if count is not None and (not fresh or expired)
            else tr("available") if count is not None else ""
        )
        self.reset_quick_button.setText(
            tr("Banked resets: {0}").format(count) if fresh and not expired and count is not None
            else tr("See reset details")
        )
        summary = ""
        if not snapshot:
            summary = tr("Refresh usage to check for banked resets.")
        elif count is None:
            summary = tr("Codex didn’t report a reset count.")
        elif not fresh or expired:
            summary = tr("Refresh usage to check which resets are still available.")
        elif count == 0:
            summary = tr("There are no banked resets available.")
        elif len(self.reset_rows) < count:
            summary = tr("Codex has not reported details for every available reset.")
        self.reset_details.setText(summary)
        self.reset_details.setVisible(bool(self.reset_details.text()))
        for reset, expiry, urgency, detail in self.reset_rows:
            deadline = reset.expires_at
            remaining = deadline - now if deadline is not None else None
            if deadline is None:
                expiry.setText(tr("Expiration not reported"))
            elif remaining <= 0:
                expiry.setText(tr("Expiry passed: {0}").format(activity_time(deadline)))
            else:
                expiry.setText(tr("Expires {0}").format(activity_time(deadline)))
            show_urgency = bool(fresh and remaining is not None and remaining > 0)
            urgency.setVisible(show_urgency)
            if show_urgency:
                urgency.set_status(tr("{0} left").format(_time_left(remaining)),
                                   "warning" if remaining <= DAY else "info" if remaining <= WEEK else "neutral")
            guidance = (advice_text(snapshot, reset, now=now, interval=self.interval_minutes)
                        if fresh and (remaining is None or remaining > 0) else "")
            received = tr("Received: {0}").format(activity_time(reset.granted_at)) if reset.granted_at is not None else ""
            detail.setText("\n".join(part for part in (guidance, received) if part))
            detail.setVisible(bool(detail.text()))
        self.last_checked.setText(
            tr("Last checked: {0}").format(activity_time(snapshot.quota.observed_at))
            if snapshot else tr("Not checked")
        )
        if snapshot and not snapshot.is_fresh(now, self.interval_minutes):
            self.last_checked.setText(self.last_checked.text() + " · " + tr("Older reading"))


class MiniUsageWindow(QDialog):
    """A movable view of MainWindow's snapshot, refreshed by its existing clock."""

    refresh_requested = Signal()

    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(tr("Mini usage view"))
        self.setObjectName("appRoot")
        self.setMinimumWidth(288)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        card, readings = make_surface_card(tr("Codex allowance"))
        readings.setContentsMargins(14, 12, 14, 12)
        readings.setSpacing(6)
        self.five_hour = _wrap()
        self.five_hour.setObjectName("weeklyValue")
        self.bar = QProgressBar()
        self.bar.setObjectName("weeklyBar")
        self.bar.setRange(0, 100)
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName(window_label("five_hour"))
        self.countdown = _wrap(muted=True)
        self.weekly = _wrap()
        self.resets = _wrap()
        self.status = _wrap(muted=True)
        for widget in (self.five_hour, self.bar, self.countdown, self.weekly, self.resets, self.status):
            readings.addWidget(widget)
        layout.addWidget(card)
        actions = QHBoxLayout()
        self.refresh_button = QPushButton(tr("Refresh usage"))
        self.refresh_button.setObjectName("secondaryButton")
        self.refresh_button.clicked.connect(self.refresh_requested)
        self.always_on_top = QCheckBox(tr("Always on top"))
        self.always_on_top.toggled.connect(self._set_topmost)
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.always_on_top)
        actions.addStretch()
        layout.addLayout(actions)

    def _set_topmost(self, enabled: bool) -> None:
        position = self.pos()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        self.move(position)
        self.show()

    def present(self, snapshot: MonitoringSnapshot | None, *, now: float, interval: int,
                automation: bool, can_refresh: bool) -> None:
        current = snapshot is not None and snapshot.is_fresh(now, interval)
        five_hour = snapshot.window("five_hour") if snapshot else None
        remaining = 100 - five_hour.used_percent if five_hour else None
        self.five_hour.setText(tr("{0:g}% remaining").format(remaining) if remaining is not None
                               else tr("Not reported" if snapshot else "Not checked"))
        self.bar.setValue(remaining if remaining is not None else 0)
        self.bar.setEnabled(remaining is not None)
        clock = window_countdown(snapshot, now=now, interval=interval)
        if not clock and five_hour is not None:
            clock = _reset_time(five_hour, now=now)
        self.countdown.setText(clock)
        self.countdown.setVisible(bool(clock))
        weekly = snapshot.window("weekly") if snapshot else None
        self.weekly.setText(tr("Week {0:g}% left").format(100 - weekly.used_percent) if weekly else "")
        self.weekly.setVisible(weekly is not None)
        resets = tray_resets(snapshot, now=now, interval=interval)
        self.resets.setText(resets)
        self.resets.setVisible(bool(resets))
        status = tr("Automation is on" if automation else "Automation is off")
        if snapshot is not None and not current:
            status += " · " + tr("Older reading")
        self.status.setText(status)
        self.refresh_button.setEnabled(can_refresh)


def _window_text(window: QuotaWindow | None, *, now: float) -> str:
    if window is None:
        return tr("Not reported")
    remaining = tr("{0:g}% remaining").format(100 - window.used_percent)
    return remaining + "\n" + _reset_time(window, now=now)


def _reset_time(window: QuotaWindow, *, now: float) -> str:
    if window.resets_at is None:
        return tr("reset time unavailable")
    if window.resets_at <= now:
        return tr("Reset time passed. Refresh for current usage.")
    return tr("Reset: {0}").format(activity_time(window.resets_at))


def _time_left(seconds: float) -> str:
    if seconds >= DAY:
        return tr("{0}d {1}h").format(int(seconds // DAY), int(seconds % DAY // 3600))
    hours, minutes = divmod(ceil(seconds / 60), 60)
    return tr("{0}h {1}m").format(hours, minutes)


def window_countdown(snapshot: MonitoringSnapshot | None, *, now: float, interval: int,
                     verified_reset_at: int | None = None) -> str:
    window = snapshot.window("five_hour") if snapshot else None
    if window is not None and window.resets_at is not None and window.resets_at > now:
        title = "Reported reset in {0}" if snapshot.is_fresh(now, interval) else "Last reported reset in {0}"
        return tr(title).format(_time_left(window.resets_at - now))
    if verified_reset_at is not None and verified_reset_at > now:
        return tr("Verified reset in {0}").format(_time_left(verified_reset_at - now))
    return ""


def next_reported_reset(snapshot: MonitoringSnapshot | None, *, now: float) -> BankedReset | None:
    resets = (snapshot.resets or ()) if snapshot else ()
    return min((reset for reset in resets if reset.expires_at is not None and reset.expires_at > now),
               key=lambda reset: reset.expires_at, default=None)


def _has_passed_reset(snapshot: MonitoringSnapshot | None, *, now: float) -> bool:
    return snapshot is not None and any(
        reset.expires_at is not None and reset.expires_at <= now for reset in snapshot.resets or ()
    )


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


def tray_resets(snapshot: MonitoringSnapshot | None, *, now: float, interval: int) -> str:
    if snapshot is None or not snapshot.is_fresh(now, interval):
        return ""
    count = snapshot.quota.reset_credit_count
    if count is None or _has_passed_reset(snapshot, now=now):
        return ""
    text = tr("Banked resets: {0}").format(count)
    upcoming = next_reported_reset(snapshot, now=now)
    if upcoming is not None and upcoming.expires_at - now <= WEEK:
        text += " · " + tr("{0} left").format(_time_left(upcoming.expires_at - now))
    return text

"""Usage monitor surfaces. These display server readings, not scheduler evidence."""

from datetime import date
from math import ceil
import time

from PySide6.QtCore import QDate, QLocale, QSignalBlocker, Qt, QUrl, Signal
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
    layout.setContentsMargins(1, 10, 8, 2)
    layout.setSpacing(12)
    scroll.setWidget(surface)
    return scroll, layout


class UsageCards:
    """Dashboard cards share the quick view's latest read-only snapshot."""

    def __init__(self):
        self.allowance = QWidget()
        allowance = QVBoxLayout(self.allowance)
        allowance.setContentsMargins(0, 0, 0, 0)
        allowance.setSpacing(12)
        self.metrics = {}
        self.countdown = _wrap()
        self.countdown.setObjectName("windowCountdown")
        self.countdown.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.countdown.hide()
        self.reset_source = _wrap(muted=True)
        self.reset_source.setObjectName("windowResetSource")
        self.reset_source.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.pace = _wrap()
        self.pace.setObjectName("windowPace")
        for name in ("five_hour", "weekly", "monthly"):
            is_primary = name == "five_hour"
            metric = QFrame()
            metric.setObjectName("windowHero" if is_primary else "allowanceCard")
            layout = QVBoxLayout(metric)
            layout.setContentsMargins(20, 16, 20, 16)
            layout.setSpacing(9 if is_primary else 6)
            row = QHBoxLayout()
            row.setSpacing(16)
            label = _wrap(window_label(name))
            label.setObjectName("providerName" if is_primary else "sectionTitle")
            value = _wrap()
            value.setObjectName("windowRemaining" if is_primary else "weeklyValue")
            if is_primary:
                layout.addWidget(label)
                row.addWidget(value, 1)
                row.addWidget(self.countdown, 1)
            else:
                row.addWidget(label, 1)
                row.addWidget(value)
            layout.addLayout(row)
            bar = QProgressBar()
            bar.setObjectName("weeklyBar")
            bar.setRange(0, 100)
            bar.setFixedHeight(9 if is_primary else 6)
            bar.setTextVisible(False)
            layout.addWidget(bar)
            reset = _wrap(muted=True)
            if is_primary:
                timing = QHBoxLayout()
                timing.addWidget(reset, 1)
                timing.addWidget(self.reset_source, 1)
                layout.addLayout(timing)
                layout.addWidget(self.pace)
            else:
                layout.addWidget(reset)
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
        self.guidance.setObjectName("resetGuidance")
        banked.addWidget(self.guidance)
        self.reset_details_button = QPushButton(tr("See reset details"))
        self.reset_details_button.setObjectName("secondaryButton")
        banked.addWidget(self.reset_details_button, 0, Qt.AlignmentFlag.AlignLeft)

    def present(self, snapshot: MonitoringSnapshot | None, *, now: float, interval: int,
                verified_reset_at: int | None = None) -> None:
        latest = snapshot is not None and snapshot.is_fresh(now, interval)
        reported = snapshot.window("five_hour") if snapshot else None
        boundary = reported.resets_at if reported else None
        if boundary is not None and boundary > now:
            if not latest:
                source = "From an earlier usage check"
            elif boundary == verified_reset_at:
                source = "Matches schedule check"
            else:
                source = "From usage check"
        elif verified_reset_at is not None and verified_reset_at > now:
            boundary, source = verified_reset_at, "From schedule check"
        else:
            boundary, source = None, ""
        self.countdown.setText(tr("Reset in {0}").format(_time_left(boundary - now)) if boundary else "")
        self.countdown.setVisible(boundary is not None)
        self.reset_source.setText(tr(source) if source else "")
        self.reset_source.setVisible(bool(source))
        confirmed = source == "Matches schedule check"
        if self.reset_source.property("confirmed") != confirmed:
            self.reset_source.setProperty("confirmed", confirmed)
            self.reset_source.style().unpolish(self.reset_source)
            self.reset_source.style().polish(self.reset_source)
        pace = snapshot.five_hour_pace(now=now, interval_minutes=interval) if snapshot else None
        if pace is not None:
            used, elapsed = pace
            self.pace.setText(usage_pace_copy(used, elapsed))
            self.pace.setToolTip(tr("At the last check, you had used {0}% of your allowance and {1}% of the window had passed. This is a guide for the current window.").format(used, elapsed))
        self.pace.setVisible(pace is not None)
        for name, (metric, value, bar, reset) in self.metrics.items():
            window = snapshot.window(name) if snapshot else None
            metric.setVisible(name != "monthly" or window is not None)
            if (name == "five_hour" and source == "From schedule check" and window is not None
                    and window.resets_at is not None and window.resets_at <= now):
                # The remaining allowance belonged to the earlier reported window.
                window = None
            if window is not None:
                remaining = 100 - window.used_percent
                value.setText(tr("{0:g}% remaining").format(remaining))
                bar.setValue(int(remaining))
                reset.setText(_reset_time(window, now=now))
            else:
                value.setText("—")
                bar.setValue(0)
                reset.setText(tr("Not reported" if snapshot else "Not checked"))
            if name == "five_hour" and boundary is not None:
                reset.setText(tr("Reset: {0}").format(activity_time(boundary)))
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


def usage_pace_copy(used: int, elapsed: int) -> str:
    ahead = used - elapsed
    if ahead >= 8:
        status = "Running low for the time left" if used >= 90 else "Using allowance faster than time is passing"
    elif ahead <= -8:
        status = "Using allowance slower than time is passing"
    else:
        status = "Usage is on pace"
    return tr("Usage pace · {0}").format(tr(status))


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
        self.activity: TokenActivity | None = None
        self.interval_minutes = 0
        self.reset_rows: list[tuple[BankedReset, QLabel, StatusPill, QLabel]] = []
        self.setWindowTitle(tr("Usage snapshot"))
        self.setObjectName("appRoot")
        self.resize(760, 640)
        self.setMinimumSize(460, 380)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        header = QFrame()
        header.setObjectName("snapshotHeader")
        heading = QVBoxLayout(header)
        heading.setContentsMargins(16, 10, 16, 10)
        heading.setSpacing(3)
        title = QLabel(tr("Usage snapshot"))
        title.setObjectName("pageTitle")
        heading.addWidget(title)
        self.last_checked = _wrap(muted=True)
        heading.addWidget(self.last_checked)
        root.addWidget(header)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("snapshotTabs")
        overview, overview_layout = _scroll_page()
        self.allowance_rows = {}
        for name in ("five_hour", "weekly", "monthly"):
            card = QFrame()
            card.setObjectName("allowanceCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(16, 12, 16, 12)
            layout.setSpacing(6)
            header = QHBoxLayout()
            heading = _wrap(window_label(name))
            heading.setObjectName("sectionTitle")
            value = _wrap()
            value.setObjectName("snapshotAmount")
            header.addWidget(heading, 1)
            header.addWidget(value)
            layout.addLayout(header)
            bar = QProgressBar()
            bar.setObjectName("weeklyBar")
            bar.setRange(0, 100)
            bar.setFixedHeight(6)
            bar.setTextVisible(False)
            layout.addWidget(bar)
            reset = _wrap(muted=True)
            layout.addWidget(reset)
            self.allowance_rows[name] = (card, value, bar, reset)
            overview_layout.addWidget(card)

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
        reset_header = QFrame()
        reset_header.setObjectName("snapshotHeader")
        count_row = QHBoxLayout(reset_header)
        count_row.setContentsMargins(16, 10, 16, 10)
        count_row.setSpacing(8)
        count_row.addWidget(self.reset_credits)
        count_row.addWidget(self.reset_summary, 1)
        resets_layout.addWidget(reset_header)
        self.reset_rows_layout = QVBoxLayout()
        self.reset_rows_layout.setSpacing(8)
        resets_layout.addLayout(self.reset_rows_layout)
        self.reset_details = _wrap(muted=True)
        resets_layout.addWidget(self.reset_details)
        redeem_card = QFrame()
        redeem_card.setObjectName("allowanceCard")
        redeem_layout = QVBoxLayout(redeem_card)
        redeem_layout.setContentsMargins(16, 10, 16, 10)
        redeem_row = QHBoxLayout()
        redeem_title = _wrap(tr("Use a banked reset"))
        redeem_title.setObjectName("sectionTitle")
        redeem_row.addWidget(redeem_title, 1)
        reset_help = QPushButton(tr("How banked resets work"))
        reset_help.setObjectName("secondaryButton")
        reset_help.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://help.openai.com/en/articles/20001498-how-resets-work-in-codex")))
        redeem_row.addWidget(reset_help)
        redeem_layout.addLayout(redeem_row)
        redeem_layout.addWidget(_wrap(tr("Open Codex Settings → Usage & billing → Usage limit resets."), muted=True))
        resets_layout.addWidget(redeem_card)
        resets_layout.addStretch()
        self.tabs.addTab(resets, tr("Banked resets"))

        self.tabs.addTab(self._build_activity(), tr("Codex activity"))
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
        self.refresh_button.setObjectName("primaryButton")
        self.refresh_button.clicked.connect(self.read_requested)
        self.activity_button = QPushButton(tr("Load activity"))
        self.activity_button.setObjectName("primaryButton")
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

    def _show_actions(self, index: int) -> None:
        self.last_checked.setVisible(index != self.ACTIVITY_TAB)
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

    def _build_activity(self) -> QScrollArea:
        page, layout = _scroll_page()
        layout.addWidget(_wrap(tr("Compare how much text Codex processed each day. Your allowance is shown separately."), muted=True))
        controls = QHBoxLayout()
        self.activity_status = _wrap(tr("Not checked"), muted=True)
        controls.addWidget(self.activity_status, 1)
        self.activity_range = QComboBox()
        self.activity_range.setAccessibleName(tr("Activity date range"))
        self.activity_range.addItem(tr("Last 7 days"), 7)
        self.activity_range.addItem(tr("Last 14 days"), 14)
        self.activity_range.currentIndexChanged.connect(self._render_activity)
        controls.addWidget(self.activity_range)
        layout.addLayout(controls)

        self.activity_cards = QWidget()
        cards = QGridLayout(self.activity_cards)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(8)
        self.activity_values = []
        for col, title in enumerate((tr("Total tokens"), tr("Days with data"), tr("Busiest day"))):
            card, card_layout = make_surface_card(title)
            card_layout.setContentsMargins(12, 10, 12, 10)
            card_layout.setSpacing(3)
            card_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
            value = _wrap()
            value.setObjectName("snapshotAmount")
            card_layout.addWidget(value)
            self.activity_values.append(value)
            if col == 2:
                self.busiest_amount = _wrap(muted=True)
                card_layout.addWidget(self.busiest_amount)
            cards.setColumnStretch(col, 1)
            cards.addWidget(card, 0, col)
        layout.addWidget(self.activity_cards)

        self.activity_chart = QFrame()
        self.activity_chart.setObjectName("allowanceCard")
        chart_layout = QVBoxLayout(self.activity_chart)
        chart_layout.setContentsMargins(13, 9, 13, 10)
        chart_layout.setSpacing(7)
        chart_heading = QHBoxLayout()
        chart_heading.addWidget(_wrap(tr("Date (UTC)"), muted=True), 1)
        chart_heading.addWidget(_wrap(tr("Tokens processed"), muted=True))
        chart_layout.addLayout(chart_heading)
        self.activity_grid = QGridLayout()
        self.activity_grid.setColumnStretch(1, 1)
        self.activity_grid.setHorizontalSpacing(12)
        self.activity_grid.setVerticalSpacing(3)
        chart_layout.addLayout(self.activity_grid)
        layout.addWidget(self.activity_chart)
        self.activity_empty = _wrap(muted=True)
        layout.addWidget(self.activity_empty)
        self.activity_total = _wrap(muted=True)
        layout.addWidget(self.activity_total)
        layout.addStretch()
        self._render_activity()
        return page

    def set_activity(self, activity: TokenActivity | None) -> None:
        self.activity = activity
        self.set_reading(False)
        self.activity_button.setText(tr("Refresh activity" if activity else "Load activity"))
        self._render_activity()

    def _render_activity(self) -> None:
        activity = self.activity
        self.activity_status.setText(
            tr("Last checked: {0}").format(activity_time(activity.observed_at))
            if activity else tr("Not checked")
        )
        self.activity_status.setVisible(activity is not None)
        lifetime = activity.lifetime_tokens if activity else None
        self.activity_total.setText(
            tr("Lifetime tokens: {0}").format(_compact_tokens(lifetime)) if lifetime is not None else ""
        )
        self.activity_total.setToolTip(_exact_tokens(lifetime) if lifetime is not None else "")
        self.activity_total.setVisible(lifetime is not None)
        while self.activity_grid.count():
            widget = self.activity_grid.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        rows = activity.days[-self.activity_range.currentData():] if activity and activity.days else ()
        self.activity_cards.setVisible(bool(rows))
        self.activity_chart.setVisible(bool(rows))
        self.activity_range.setVisible(bool(rows))
        self.activity_empty.setText(tr("Daily activity not reported") if activity
                                    else tr("Load activity to see daily totals."))
        self.activity_empty.setVisible(not rows)
        if not rows:
            return
        reported = [(day, amount) for day, amount in rows if amount is not None]
        total = sum(amount for _, amount in reported)
        busiest = max(reported, key=lambda item: item[1], default=None)
        peak = busiest[1] if busiest else 0
        self.activity_values[0].setText(_compact_tokens(total) if reported else "—")
        self.activity_values[0].setToolTip(_exact_tokens(total) if reported else "")
        self.activity_values[1].setText(tr("{0} of {1}").format(
            ui_locale().toString(len(reported)), ui_locale().toString(len(rows))))
        self.activity_values[2].setText(_activity_day(busiest[0]) if peak else "—")
        self.busiest_amount.setText(tr("{0} tokens").format(_compact_tokens(peak)) if peak else "")
        self.busiest_amount.setVisible(bool(peak))
        for row, (day, tokens) in enumerate(rows):
            date_label = QLabel(_activity_day(day))
            date_label.setToolTip(ui_locale().toString(QDate(day.year, day.month, day.day), QLocale.FormatType.LongFormat))
            self.activity_grid.addWidget(date_label, row, 0)
            bar = QProgressBar()
            bar.setObjectName("activityBar")
            bar.setRange(0, 1000)
            bar.setValue(round(1000 * tokens / peak) if tokens is not None and peak else 0)
            bar.setTextVisible(False)
            bar.setEnabled(tokens is not None)
            bar.setFixedHeight(8)
            exact = _exact_tokens(tokens) if tokens is not None else tr("No data")
            value = _compact_tokens(tokens) if tokens is not None else tr("No data")
            bar.setAccessibleName(f"{date_label.toolTip()} · {exact}")
            bar.setToolTip(exact)
            self.activity_grid.addWidget(bar, row, 1)
            amount = QLabel(value)
            amount.setProperty("muted", tokens is None)
            amount.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            amount.setToolTip(exact)
            self.activity_grid.addWidget(amount, row, 2)

    def present(self, *, now: float) -> None:
        snapshot = self.snapshot
        for name, (card, value, bar, reset) in self.allowance_rows.items():
            window = snapshot.window(name) if snapshot else None
            card.setVisible(name != "monthly" or window is not None)
            remaining = 100 - window.used_percent if window else None
            value.setText(tr("{0:g}% remaining").format(remaining) if remaining is not None else "—")
            bar.setValue(remaining if remaining is not None else 0)
            bar.setEnabled(remaining is not None)
            bar.setAccessibleName(f"{window_label(name)} · {value.text()}")
            reset.setText(_reset_time(window, now=now) if window else tr("Not reported" if snapshot else "Not checked"))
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


def _activity_day(day: date) -> str:
    return ui_locale().toString(QDate(day.year, day.month, day.day), "MMM d")


def _exact_tokens(amount: int) -> str:
    return ui_locale().toString(amount) if amount <= 2**63 - 1 else str(amount)


def _compact_tokens(amount: int) -> str:
    for divisor, suffix in ((10**12, "T"), (10**9, "B"), (10**6, "M"), (1000, "K")):
        if amount >= divisor:
            scaled = amount / divisor
            digits = 1 if scaled < 100 and not round(scaled, 1).is_integer() else 0
            return ui_locale().toString(scaled, 'f', digits) + suffix
    return _exact_tokens(amount)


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

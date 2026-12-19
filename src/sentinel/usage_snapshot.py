"""Usage monitor surfaces. These display server readings, not scheduler evidence."""

from datetime import date, datetime
from html import escape
from math import ceil
import re
import time

from PySide6.QtCore import QDate, QLineF, QLocale, QRectF, QSignalBlocker, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from .activity import activity_time
from .allowance_history import AllowanceHistory, Forecast, forecast
from .history_chart import HistoryChart
from .i18n import tr, ui_locale
from .monitoring import (
    BACKGROUND_INTERVALS, DAY, WEEK, LOW_ALLOWANCE_THRESHOLDS, BankedReset, MonitoringSettings,
    MonitoringSnapshot, TokenActivity, reset_advice,
)
from .quota import QuotaWindow
from .ui_components import (
    Choice, HeaderTile, InfoChip, MeterBar, RowButton, SegmentedTabBar, StatusPill, ToggleSwitch, card_header, icon_label,
    pin_wrapped_heights, set_button_icon, set_icon_label, vertical_rule,
)
from .ui_icons import make_icon, paint_icon
from .ui_theme import PROVIDERS, TOKENS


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
    surface.setObjectName("pageSurface")
    layout = QVBoxLayout(surface)
    layout.setContentsMargins(0, 2, 6, 2)
    layout.setSpacing(12)
    scroll.setWidget(surface)
    return scroll, layout


def remaining_markup(remaining: float, *, number_px: int, word_px: int) -> str:
    """Render the translated "{0:g}% remaining" with the number emphasised.

    The catalogue owns word order, so the emphasis wraps whatever text the
    language puts around the percentage instead of assuming English order.
    """
    template = tr("{0:g}% remaining")
    match = re.search(r"\{0:g\}\s?%", template)
    if match is None:
        return escape(template.format(remaining))

    def words(text: str) -> str:
        if not text.strip():
            return ""
        body = escape(text).replace(" ", "&nbsp;")
        return (f'<span style="font-size:{word_px}px; font-weight:500; '
                f'color:{TOKENS.text_muted};">{body}</span>')

    number = escape(match.group(0).format(remaining))
    return (words(template[:match.start()])
            + f'<span style="font-size:{number_px}px; font-weight:700; color:{TOKENS.text};">{number}</span>'
            + words(template[match.end():]))


def _pace_markup(text: str, pattern: str = "Usage pace · {0}") -> str:
    """Lead with the translated label so the status scans quickly."""
    template = tr(pattern)
    label = template.split("{0}")[0].strip().rstrip("·:：").strip()
    status = text[len(template.split("{0}")[0]):] if text.startswith(template.split("{0}")[0]) else text
    return (f'<span style="color:{TOKENS.accent}; font-weight:650;">{escape(label)}</span>'
            f'&nbsp;&nbsp;{escape(status)}')


class _FitCard(QFrame):
    """A dashboard card that refits its rows and wrapped text when resized."""

    def __init__(self, cards: "UsageCards", object_name: str):
        super().__init__()
        self.cards = cards
        self.setObjectName(object_name)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.cards.fit_cards()


class UsageCards:
    """Dashboard cards share the quick view's latest read-only snapshot."""

    SOURCE_ICONS = {
        "Matches schedule check": ("check_circle", "success"),
        "From schedule check": ("calendar", "accent"),
        "From usage check": ("info", "neutral"),
        "From an earlier usage check": ("clock", "warning"),
    }

    def __init__(self):
        self.allowance = QWidget()
        allowance = QVBoxLayout(self.allowance)
        allowance.setContentsMargins(0, 0, 0, 0)
        allowance.setSpacing(14)
        self.metrics = {}
        self.estimate = _wrap()
        self.estimate.setObjectName("windowPace")
        self.estimate.setTextFormat(Qt.TextFormat.RichText)
        self.estimate_chip = InfoChip("clock", self.estimate)
        self.weekly_pace = _wrap()
        self.weekly_pace.setObjectName("heroMeta")
        self.recent = _wrap()
        self.recent.setObjectName("heroMeta")
        self.countdown = QLabel()
        self.countdown.setObjectName("windowCountdown")
        self.countdown.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.countdown.hide()
        self.reset_source = QLabel()
        self.reset_source.setObjectName("windowResetSource")
        self.source_chip = InfoChip("check_circle", self.reset_source)
        self.source_chip.layout().setContentsMargins(10, 6, 12, 6)
        self.reset_source.setWordWrap(False)
        self.pace = _wrap()
        self.pace.setObjectName("windowPace")
        self.pace.setTextFormat(Qt.TextFormat.RichText)
        self.pace_chip = InfoChip("trend_up", self.pace)
        self.pace_chip.setProperty("tone", "accent")
        for name in ("five_hour", "weekly", "monthly"):
            is_primary = name == "five_hour"
            metric = _FitCard(self, "windowHero" if is_primary else "allowanceCard")
            layout = QVBoxLayout(metric)
            layout.setContentsMargins(*((26, 20, 26, 22) if is_primary else (24, 17, 24, 17)))
            layout.setSpacing(0)
            label = QLabel(window_label(name))
            header, _ = card_header(label, {"five_hour": "clock", "weekly": "layers",
                                            "monthly": "calendar"}[name])
            value = QLabel()
            value.setObjectName("windowRemaining" if is_primary else "weeklyValue")
            if is_primary:
                value.setTextFormat(Qt.TextFormat.RichText)
                layout.addLayout(header)
                layout.addSpacing(6)
                self.value_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
                self.value_row.setSpacing(self.HERO_ROW_SPACING)
                self.value_row.addWidget(value, 0, Qt.AlignmentFlag.AlignVCenter)
                self.value_row.addStretch(1)
                self.countdown_rule = vertical_rule(46)
                self.value_row.addWidget(self.countdown_rule, 0, Qt.AlignmentFlag.AlignVCenter)
                self.value_row.addWidget(self.countdown, 0, Qt.AlignmentFlag.AlignVCenter)
                layout.addLayout(self.value_row)
                layout.addSpacing(12)
            else:
                header.addWidget(value, 0, Qt.AlignmentFlag.AlignVCenter)
                layout.addLayout(header)
                layout.addSpacing(12)
            bar = MeterBar(12 if is_primary else 10)
            bar.setObjectName("weeklyBar")
            layout.addWidget(bar)
            layout.addSpacing(12 if is_primary else 9)
            reset = _wrap()
            reset.setObjectName("heroMeta")
            if is_primary:
                # Where the reset time came from sits beside that time.
                self.reset_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
                self.reset_row.setSpacing(12)
                self.reset_row.addWidget(reset, 1, Qt.AlignmentFlag.AlignVCenter)
                self.reset_row.addWidget(self.source_chip, 0, Qt.AlignmentFlag.AlignVCenter)
                layout.addLayout(self.reset_row)
                layout.addWidget(self.recent)
                layout.addSpacing(12)
                layout.addWidget(self.pace_chip)
                layout.addSpacing(8)
                layout.addWidget(self.estimate_chip)
            else:
                layout.addWidget(reset)
                if name == "weekly":
                    layout.addSpacing(4)
                    layout.addWidget(self.weekly_pace)
            allowance.addWidget(metric)
            self.metrics[name] = (metric, value, bar, reset)
        self.hero = self.metrics["five_hour"][0]

        self.banked = _FitCard(self, "surfaceCard")
        banked = QVBoxLayout(self.banked)
        banked.setContentsMargins(24, 20, 24, 20)
        banked.setSpacing(8)
        banked_title = QLabel(tr("Banked resets"))
        banked_title.setObjectName("sectionTitle")
        title_row, _ = card_header(banked_title, "history", icon_size=19)
        self.banked_title = QWidget()
        self.banked_title.setLayout(title_row)
        # The details link sits beside the title, or under it when both cannot fit.
        self.banked_header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.banked_header.setSpacing(6)
        self.banked_header.addWidget(self.banked_title, 1)
        self.reset_details_button = QPushButton(tr("See reset details"))
        self.reset_details_button.setObjectName("ghostButton")
        self.reset_details_button.setIcon(make_icon("chevron_right", TOKENS.accent, 16, gap=-3))
        self.reset_details_button.setIconSize(QSize(19, 16))
        self.reset_details_button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.reset_details_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.banked_header.addWidget(self.reset_details_button, 0, Qt.AlignmentFlag.AlignVCenter)
        banked.addLayout(self.banked_header)
        banked.addSpacing(4)
        count_row = QHBoxLayout()
        count_row.setSpacing(12)
        self.reset_count = _wrap()
        self.reset_count.setObjectName("bankedCount")
        count_row.addWidget(self.reset_count, 1)
        self.urgency = StatusPill()
        count_row.addWidget(self.urgency, 0, Qt.AlignmentFlag.AlignVCenter)
        banked.addLayout(count_row)
        self.expiry = _wrap()
        self.expiry.setObjectName("heroMeta")
        banked.addWidget(self.expiry)
        self.guidance = _wrap()
        self.guidance.setObjectName("resetGuidance")
        self.guidance_chip = InfoChip("info", self.guidance)
        banked.addSpacing(6)
        banked.addWidget(self.guidance_chip)
        banked.addStretch(1)

    def fit_cards(self) -> None:
        """Restack rows that no longer fit, then size wrapped text to its lines."""
        self.fit_hero()
        self.fit_banked()
        for card in (*(metric[0] for metric in self.metrics.values()), self.banked):
            pin_wrapped_heights(card)

    def fit_banked(self) -> None:
        margins = self.banked.layout().contentsMargins()
        available = self.banked.width() - margins.left() - margins.right()
        needed = (self.banked_title.sizeHint().width() + self.banked_header.spacing()
                  + self.reset_details_button.sizeHint().width())
        stacked = not self.reset_details_button.isHidden() and needed > available
        self.banked_header.setDirection(QBoxLayout.Direction.TopToBottom if stacked
                                        else QBoxLayout.Direction.LeftToRight)
        self.banked_header.setStretch(0, 0 if stacked else 1)
        self.banked_header.setAlignment(self.reset_details_button, Qt.AlignmentFlag.AlignLeft if stacked
                                        else Qt.AlignmentFlag.AlignVCenter)

    #: The countdown's full size; the theme styles windowCountdown to match.
    COUNTDOWN_PX = 27
    HERO_ROW_SPACING = 24

    def fit_hero(self) -> None:
        """Stack the countdown under the percentage, and the chips, when space runs out."""
        margins = self.hero.layout().contentsMargins()
        available = self.hero.width() - margins.left() - margins.right()
        value = self.metrics["five_hour"][1]
        full = QFont(self.countdown.font())
        full.setPixelSize(self.COUNTDOWN_PX)
        countdown_width = QFontMetrics(full).horizontalAdvance(self.countdown.text())
        # Measure the side-by-side arrangement whatever the current one is;
        # the stacked spacing is smaller, and using it made the row flip back
        # and forth on every pass for lengths near the limit.
        needed = value.sizeHint().width() + countdown_width + self.HERO_ROW_SPACING * 2 + 1 + 24
        stacked = not self.countdown.isHidden() and needed > available
        # Stacked, the countdown has the card's full width; a long language can
        # still need more at full size, so it steps down rather than clipping.
        compact = stacked and countdown_width > available
        if bool(self.countdown.property("compact")) != compact:
            self.countdown.setProperty("compact", compact)
            self.countdown.style().unpolish(self.countdown)
            self.countdown.style().polish(self.countdown)
        self.value_row.setDirection(QBoxLayout.Direction.TopToBottom if stacked
                                    else QBoxLayout.Direction.LeftToRight)
        self.value_row.setSpacing(6 if stacked else self.HERO_ROW_SPACING)
        self.countdown_rule.setVisible(not stacked and not self.countdown.isHidden())
        self.countdown.setAlignment((Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignRight)
                                    | Qt.AlignmentFlag.AlignVCenter)
        reset = self.metrics["five_hour"][3]
        crowded = (not self.source_chip.isHidden() and reset.fontMetrics().horizontalAdvance(reset.text())
                   + self.source_chip.sizeHint().width() + 24 > available)
        self.reset_row.setDirection(QBoxLayout.Direction.TopToBottom if crowded
                                    else QBoxLayout.Direction.LeftToRight)
        self.reset_row.setAlignment(self.source_chip, Qt.AlignmentFlag.AlignLeft if crowded
                                    else Qt.AlignmentFlag.AlignVCenter)

    def present(self, snapshot: MonitoringSnapshot | None, *, now: float, interval: int,
                verified_reset_at: int | None = None, estimate: Forecast | None = None,
                recent: dict[str, tuple[int, int] | None] | None = None) -> None:
        self._present(snapshot, now=now, interval=interval, verified_reset_at=verified_reset_at)
        self.recent_use = recent or {}
        used = recent_use_copy(self.recent_use.get("five_hour"))
        self.recent.setText(used)
        self.recent.setVisible(bool(used))
        self._present_outlook(snapshot, estimate, now=now, interval=interval)
        self.fit_cards()

    def _present_outlook(self, snapshot: MonitoringSnapshot | None, estimate: Forecast | None, *,
                         now: float, interval: int) -> None:
        # Only an estimate worth acting on earns a place here. History has the rest.
        useful = estimate is not None and estimate.status in {"runs_out", "may_run_out"}
        self.estimate_chip.setVisible(useful)
        if useful:
            # The recent rate says more than the whole window, and two verdicts would compete.
            self.pace_chip.hide()
            plain = estimate_copy(estimate)
            self.estimate.setText(_pace_markup(plain, "Estimate · {0}"))
            self.estimate.setAccessibleName(plain)
            self.estimate.setToolTip(estimate_basis(estimate))
            self.estimate_chip.set_tone("warning" if estimate.status == "runs_out" else "accent")
        pace = snapshot.pace("weekly", now=now, interval_minutes=interval) if snapshot else None
        share = snapshot.daily_share("weekly", now=now, interval_minutes=interval) if snapshot else None
        weekly = self.recent_use.get("weekly")
        lines = [recent_use_copy(weekly)] if weekly and weekly[0] else []
        if pace:
            lines.append(usage_pace_copy(*pace))
        if share:
            lines.append(daily_share_copy(share))
        self.weekly_pace.setText("\n".join(lines))
        self.weekly_pace.setVisible(bool(lines))

    def _present(self, snapshot: MonitoringSnapshot | None, *, now: float, interval: int,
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
        self.source_chip.setVisible(bool(source))
        if source:
            icon, tone = self.SOURCE_ICONS[source]
            self.source_chip.set_tone(tone, icon)
        confirmed = source == "Matches schedule check"
        if self.reset_source.property("confirmed") != confirmed:
            self.reset_source.setProperty("confirmed", confirmed)
            self.reset_source.style().unpolish(self.reset_source)
            self.reset_source.style().polish(self.reset_source)
        pace = snapshot.pace("five_hour", now=now, interval_minutes=interval) if snapshot else None
        if pace is not None:
            used, elapsed = pace
            plain = usage_pace_copy(used, elapsed)
            self.pace.setText(_pace_markup(plain))
            self.pace.setAccessibleName(plain)
            self.pace.setToolTip(tr("At the last check, you had used {0}% of your allowance and {1}% of the window had passed. This is a guide for the current window.").format(used, elapsed))
            self.pace_chip.set_tone("warning" if used - elapsed >= 8 and used >= 90 else "accent")
        self.pace.setVisible(pace is not None)
        self.pace_chip.setVisible(pace is not None)
        for name, (metric, value, bar, reset) in self.metrics.items():
            window = snapshot.window(name) if snapshot else None
            metric.setVisible(window is not None if name == "monthly"
                              else not (name == "five_hour" and snapshot is not None and snapshot.weekly_only))
            if (name == "five_hour" and source == "From schedule check" and window is not None
                    and window.resets_at is not None and window.resets_at <= now):
                # The remaining allowance belonged to the earlier reported window.
                window = None
            if window is not None:
                remaining = 100 - window.used_percent
                plain = tr("{0:g}% remaining").format(remaining)
                value.setText(remaining_markup(remaining, number_px=56, word_px=24)
                              if name == "five_hour" else plain)
                value.setAccessibleName(plain)
                bar.setValue(int(remaining))
                reset.setText(_reset_time(window, now=now))
            else:
                value.setText("—")
                value.setAccessibleName(tr("Not reported" if snapshot else "Not checked"))
                bar.setValue(0)
                reset.setText(tr("Not reported" if snapshot else "Not checked"))
            if name == "five_hour" and boundary is not None:
                reset.setText(tr("Reset: {0}").format(activity_time(boundary)))
            bar.setEnabled(window is not None)
            bar.setAccessibleName(f"{window_label(name)} · {value.accessibleName()}")
            low = bool(latest and window is not None and window.used_percent >= 90
                       and (window.resets_at is None or window.resets_at > now))
            if bar.property("low") != low:
                bar.setProperty("low", low)
                bar.update()

        count = snapshot.quota.reset_credit_count if snapshot else None
        next_reset = next_reported_reset(snapshot, now=now)
        expired = _has_passed_reset(snapshot, now=now)
        self.reset_details_button.setVisible(bool(count))
        self.urgency.hide()
        self.guidance.hide()
        self.guidance_chip.hide()
        if self.reset_count.property("empty") != (count is None):
            self.reset_count.setProperty("empty", count is None)
            self.reset_count.style().unpolish(self.reset_count)
            self.reset_count.style().polish(self.reset_count)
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
            self.guidance_chip.set_tone("warning" if expires - now <= DAY else "accent")
            self.guidance_chip.show()


def plan_label(plan: str | None) -> str:
    name = {"go": "Go", "plus": "Plus", "business": "Business", "team": "Business",
            "prolite": "Pro", "pro": "Pro", "promax": "Pro"}.get(plan)
    return tr("{0} plan").format(name) if name else ""


def usage_pace_copy(used: int, elapsed: int) -> str:
    ahead = used - elapsed
    if ahead >= 8:
        status = "Running low for the time left" if used >= 90 else "Using allowance faster than time is passing"
    elif ahead <= -8:
        status = "Using allowance slower than time is passing"
    else:
        status = "Usage is on pace"
    return tr("Usage pace · {0}").format(tr(status))


def recent_use_copy(recent: tuple[int, int] | None) -> str:
    if recent is None:
        return ""
    used, since = recent
    today = datetime.fromtimestamp(since).date() == datetime.now().date()
    when = _clock(since, exact=True) if today else activity_time(since)
    return tr("Used {0}% since {1}.").format(used, when) if used else tr("No change since {0}.").format(when)


def estimate_copy(estimate: Forecast) -> str:
    """Times are rounded: whole percentages can't support minutes."""
    early, late = (_clock(at) for at in (estimate.earliest, estimate.latest)) if estimate.earliest else ("", "")
    if estimate.status == "runs_out":
        text = (tr("Could run out around {0} if you keep going at this rate.").format(early) if early == late else
                tr("Could run out between {0} and {1} if you keep going at this rate.").format(early, late))
    elif estimate.status == "may_run_out":
        text = tr("Could run out from {0}, or just last until the reset.").format(early)
    elif estimate.status == "lasts":
        text = tr("At this rate, it lasts until the reset.")
    elif estimate.status == "quiet":
        text = tr("No change in the last {0} minutes.").format(estimate.minutes)
    elif estimate.status == "reached":
        text = tr("None left until the reset.")
    else:
        text = tr("Not enough recent checks yet.")
    return tr("Estimate · {0}").format(text)


def estimate_basis(estimate: Forecast) -> str:
    return (tr("Based on {0}% used over {1} of checks. It can’t know what you’ll do next.")
            .format(estimate.rise, _time_left(estimate.minutes * 60)) if estimate.earliest else "")


def daily_share_copy(share: int) -> str:
    return tr("About {0}% a day would last until this resets.").format(share)


def _clock(timestamp: float, *, exact: bool = False) -> str:
    moment = datetime.fromtimestamp(timestamp if exact else round(timestamp / 300) * 300)
    locale = ui_locale()
    return locale.toString(moment.time(), locale.timeFormat(QLocale.FormatType.ShortFormat))


#: The interval offered wherever background refresh is turned on in one click.
REFRESH_MINUTES = 15
HISTORY_PRIVACY = ("Saves the percentage and reset time from each check for 90 days. A scrambled code keeps "
                   "accounts apart. Your name, email and messages are never saved.")


class MonitoringOptions(QWidget):
    changed = Signal(object)
    history_cleared = Signal()

    def __init__(self, settings: MonitoringSettings):
        super().__init__()
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.interval = Choice()
        for minutes in BACKGROUND_INTERVALS:
            text = tr("Off") if minutes == 0 else tr("Every {0} min").format(minutes)
            self.interval.addItem(text, minutes)
        form.addRow(tr("Background refresh"), self.interval)
        self.low = Choice()
        for value in LOW_ALLOWANCE_THRESHOLDS:
            text = tr("Off") if value == 0 else tr("{0:g}% remaining").format(value)
            self.low.addItem(text, value)
        form.addRow(tr("Low-allowance alert"), self.low)
        self.week = ToggleSwitch(tr("Remind me within 7 days"))
        self.day = ToggleSwitch(tr("Remind me within 1 day"))
        reminders = QWidget()
        controls = QVBoxLayout(reminders)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(self.week)
        controls.addWidget(self.day)
        form.addRow(tr("Banked reset reminders"), reminders)
        self.keep = ToggleSwitch(tr("Keep usage history on this PC"))
        self.clear_history = QPushButton(tr("Clear history"))
        self.clear_history.setObjectName("secondaryButton")
        self.clear_history.clicked.connect(self.history_cleared)
        history = QWidget()
        stored = QVBoxLayout(history)
        stored.setContentsMargins(0, 0, 0, 0)
        stored.setSpacing(8)
        stored.addWidget(self.keep)
        stored.addWidget(_wrap(tr(HISTORY_PRIVACY), muted=True))
        stored.addWidget(self.clear_history, 0, Qt.AlignmentFlag.AlignLeft)
        form.addRow(tr("Usage history"), history)
        self.set_preferences(settings)
        self.interval.currentIndexChanged.connect(self._emit_preferences)
        self.low.currentIndexChanged.connect(self._emit_preferences)
        self.week.toggled.connect(self._emit_preferences)
        self.day.toggled.connect(self._emit_preferences)
        self.keep.toggled.connect(self._emit_preferences)

    def set_preferences(self, settings: MonitoringSettings) -> None:
        with (QSignalBlocker(self.interval), QSignalBlocker(self.low), QSignalBlocker(self.week),
              QSignalBlocker(self.day), QSignalBlocker(self.keep)):
            self.interval.setCurrentIndex(self.interval.findData(settings.interval_minutes))
            self.low.setCurrentIndex(self.low.findData(settings.low_allowance))
            self.week.setChecked(settings.remind_week)
            self.day.setChecked(settings.remind_day)
            self.keep.setChecked(settings.keep_history)

    def check_regularly(self) -> None:
        if not self.interval.currentData():
            self.interval.setCurrentIndex(self.interval.findData(REFRESH_MINUTES))

    def _emit_preferences(self) -> None:
        self.changed.emit(MonitoringSettings(self.interval.currentData(), self.week.isChecked(),
                                            self.day.isChecked(), self.low.currentData(),
                                            self.keep.isChecked()))


class LegendKey(QWidget):
    """The mark a legend entry names, drawn as it appears in the chart."""

    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self.setFixedSize(20, 12)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(TOKENS.text_muted if self.kind == "pace" else TOKENS.accent)
        if self.kind == "estimate":
            color.setAlphaF(0.3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(0, 1, 20, 10), 3, 3)
            return
        pen = QPen(color, 1.5 if self.kind == "pace" else 2)
        if self.kind == "pace":
            pen.setDashPattern([4, 3])
        painter.setPen(pen)
        painter.drawLine(QLineF(1, 6, 19, 6))


class _MetricTile(QWidget):
    """A small round icon well for summary metrics."""

    def __init__(self, icon: str, size: int = 38):
        super().__init__()
        self.icon = icon
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(TOKENS.accent_tint))
        painter.drawEllipse(box)
        inset = box.width() * 0.25
        paint_icon(painter, self.icon, box.adjusted(inset, inset, -inset, -inset), TOKENS.accent)


class UsageSnapshotDialog(QDialog):
    ALLOWANCE_TAB = 0
    HISTORY_TAB = 1
    RESETS_TAB = 2
    ACTIVITY_TAB = 3
    TAB_ICONS = ("layers", "trend_up", "history", "bar_chart")
    #: Below this dialog width the activity figures drop their icon tiles, so
    #: each of the three cells keeps its number on one line.
    COMPACT_WIDTH = 680

    read_requested = Signal()
    activity_requested = Signal()
    connection_requested = Signal()
    keep_history_changed = Signal(bool)
    regular_checks_requested = Signal()

    def __init__(self, parent=None, *, history: AllowanceHistory | None = None):
        super().__init__(parent)
        self.history = history
        self._history_drawn = 0.0
        self.snapshot: MonitoringSnapshot | None = None
        self.activity: TokenActivity | None = None
        self._activity_view_waiting = False
        self.interval_minutes = 0
        self.reset_rows: list[tuple[BankedReset, QLabel, StatusPill, QLabel]] = []
        self.reset_cards: list[tuple[QFrame, QLabel]] = []
        self.setWindowTitle(tr("Usage snapshot"))
        self.setObjectName("appRoot")
        self.resize(800, 740)
        self.setMinimumSize(600, 460)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(0)

        header = QHBoxLayout()
        header.setSpacing(16)
        header.addWidget(HeaderTile("bar_chart"), 0, Qt.AlignmentFlag.AlignVCenter)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        title = QLabel(tr("Usage snapshot"))
        title.setObjectName("dialogTitle")
        heading.addWidget(title)
        self.last_checked = _wrap(muted=True)
        heading.addWidget(self.last_checked)
        self.activity_status = _wrap(tr("Not checked"), muted=True)
        heading.addWidget(self.activity_status)
        header.addLayout(heading, 1)
        root.addLayout(header)
        root.addSpacing(20)

        # A standalone, full-width tab bar drives the page stack. The stack is
        # still a QTabWidget, and the bar is a real QTabBar, so keyboard and
        # accessibility semantics stay native.
        self.tab_bar = SegmentedTabBar()
        self.tab_bar.set_icons(self.TAB_ICONS)
        root.addWidget(self.tab_bar)
        root.addSpacing(16)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("snapshotTabs")
        self.tabs.tabBar().hide()
        # The stack forwards focus to its hidden bar, which would trap Tab on
        # the segmented bar above. Keyboard focus belongs to that bar instead.
        self.tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        overview, overview_layout = _scroll_page()
        self.allowance_rows = {}
        self.allowance_left: dict[str, QLabel] = {}
        for name in ("five_hour", "weekly", "monthly"):
            card = QFrame()
            card.setObjectName("allowanceCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(22, 20, 22, 20)
            layout.setSpacing(0)
            row, _ = card_header(window_label(name), {"five_hour": "clock", "weekly": "layers",
                                                      "monthly": "calendar"}[name])
            value = QLabel()
            value.setObjectName("snapshotAmount")
            row.addWidget(value, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addLayout(row)
            layout.addSpacing(16)
            bar = MeterBar(12)
            bar.setObjectName("weeklyBar")
            layout.addWidget(bar)
            layout.addSpacing(12)
            reset = _wrap()
            reset.setObjectName("heroMeta")
            timing = QHBoxLayout()
            timing.setSpacing(12)
            timing.addWidget(reset, 1)
            left = QLabel()
            left.setObjectName("secondaryMetric")
            timing.addWidget(left, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addLayout(timing)
            self.allowance_left[name] = left
            self.allowance_rows[name] = (card, value, bar, reset)
            overview_layout.addWidget(card)

        overview_layout.addWidget(_wrap(tr(
            "Your plan may share this allowance with ChatGPT. Activity only shows Codex tokens."
        ), muted=True))
        self.reset_quick_button = RowButton(tr("See reset details"), "history")
        self.reset_quick_button.clicked.connect(lambda: self.tabs.setCurrentIndex(self.RESETS_TAB))
        overview_layout.addWidget(self.reset_quick_button)
        overview_layout.addLayout(self._note(tr("Reported reset times can change. A snapshot does not confirm a window start.")))
        overview_layout.addStretch()
        self.tabs.addTab(overview, tr("Allowance"))
        self.tabs.addTab(self._build_history(), tr("History"))

        resets, resets_layout = _scroll_page()
        self.reset_credits = QLabel()
        self.reset_credits.setObjectName("bankedCount")
        self.reset_summary = _wrap(muted=True)
        reset_header = QFrame()
        reset_header.setObjectName("allowanceCard")
        count_row = QHBoxLayout(reset_header)
        count_row.setContentsMargins(22, 16, 22, 16)
        count_row.setSpacing(12)
        count_row.addWidget(_MetricTile("history", 40), 0, Qt.AlignmentFlag.AlignVCenter)
        count_row.addWidget(self.reset_credits, 0, Qt.AlignmentFlag.AlignVCenter)
        count_row.addWidget(self.reset_summary, 1, Qt.AlignmentFlag.AlignVCenter)
        resets_layout.addWidget(reset_header)
        self.reset_rows_layout = QVBoxLayout()
        self.reset_rows_layout.setSpacing(10)
        resets_layout.addLayout(self.reset_rows_layout)
        self.reset_details = _wrap(muted=True)
        resets_layout.addWidget(self.reset_details)
        redeem_card = QFrame()
        redeem_card.setObjectName("allowanceCard")
        redeem_layout = QVBoxLayout(redeem_card)
        redeem_layout.setContentsMargins(22, 16, 22, 16)
        redeem_layout.setSpacing(8)
        redeem_title = _wrap(tr("Use a banked reset"))
        redeem_row, _ = card_header(redeem_title, "info", icon_size=18)
        reset_help = QPushButton(tr("How banked resets work"))
        reset_help.setObjectName("secondaryButton")
        set_button_icon(reset_help, "external", size=16)
        reset_help.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://help.openai.com/en/articles/20001498-how-resets-work-in-codex")))
        redeem_row.addWidget(reset_help, 0, Qt.AlignmentFlag.AlignVCenter)
        redeem_layout.addLayout(redeem_row)
        path = _wrap(tr("Open Codex Settings → Usage & billing → Usage limit resets."), muted=True)
        path.setContentsMargins(28, 0, 0, 0)
        redeem_layout.addWidget(path)
        resets_layout.addWidget(redeem_card)
        resets_layout.addStretch()
        self.tabs.addTab(resets, tr("Banked resets"))

        self.tabs.addTab(self._build_activity(), tr("Codex activity"))
        for index in range(self.tabs.count()):
            self.tab_bar.addTab(self.tabs.tabText(index))
        self.tab_bar.currentChanged.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self._sync_tab_bar)
        root.addWidget(self.tabs, 1)

        self.read_status = _wrap(muted=True)
        self.read_status.hide()
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 10, 0, 0)
        status_row.addWidget(self.read_status, 1)
        self.connection_button = QPushButton(tr("Check connection"))
        self.connection_button.setObjectName("secondaryButton")
        set_button_icon(self.connection_button, "plug")
        self.connection_button.clicked.connect(self.connection_requested)
        self.connection_button.hide()
        status_row.addWidget(self.connection_button)
        root.addLayout(status_row)
        root.addSpacing(14)
        rule = QFrame()
        rule.setObjectName("footerRule")
        rule.setFixedHeight(1)
        root.addWidget(rule)
        root.addSpacing(16)
        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.refresh_button = QPushButton(tr("Refresh usage"))
        self.refresh_button.setObjectName("primaryButton")
        set_button_icon(self.refresh_button, "refresh")
        self.refresh_button.clicked.connect(self.read_requested)
        self.activity_button = QPushButton(tr("Load activity"))
        self.activity_button.setObjectName("primaryButton")
        set_button_icon(self.activity_button, "bar_chart")
        self.activity_button.clicked.connect(self.activity_requested)
        controls.addWidget(self.refresh_button)
        controls.addWidget(self.activity_button)
        controls.addStretch()
        close = QPushButton(tr("Close"))
        close.setObjectName("secondaryButton")
        close.setMinimumWidth(96)
        close.clicked.connect(self.close)
        controls.addWidget(close)
        root.addLayout(controls)
        self.tabs.currentChanged.connect(self._show_actions)
        self._show_actions(self.ALLOWANCE_TAB)
        self._sync_tab_bar(self.ALLOWANCE_TAB)
        self.present(now=time.time())

    @staticmethod
    def _note(text: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(4, 4, 0, 0)
        row.setSpacing(10)
        row.addWidget(icon_label("info", TOKENS.text_muted, 16), 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(_wrap(text, muted=True), 1)
        return row

    def _sync_tab_bar(self, index: int) -> None:
        with QSignalBlocker(self.tab_bar):
            self.tab_bar.setCurrentIndex(index)

    def _show_actions(self, index: int) -> None:
        self.last_checked.setVisible(index != self.ACTIVITY_TAB)
        self.activity_status.setVisible(index == self.ACTIVITY_TAB)
        self.refresh_button.setVisible(index != self.ACTIVITY_TAB)
        self.activity_button.setVisible(index == self.ACTIVITY_TAB)
        if index != self.ACTIVITY_TAB:
            self.discard_activity()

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
        if snapshot is not None and snapshot.weekly_only and not (self.snapshot and self.snapshot.weekly_only):
            self.history_window.setCurrentIndex(self.history_window.findData("weekly"))
        self.snapshot = snapshot
        self.set_reading(False)
        self._history_drawn = 0.0
        self.present(now=time.time())

    def _set_reset_rows(self, resets: tuple[BankedReset, ...]) -> None:
        self.reset_rows.clear()
        self.reset_cards = []
        while self.reset_rows_layout.count():
            row = self.reset_rows_layout.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        for reset in resets:
            card = QFrame()
            card.setObjectName("resetCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(20, 15, 20, 15)
            layout.setSpacing(6)
            heading = QHBoxLayout()
            heading.setSpacing(10)
            icon = icon_label("clock", TOKENS.text_muted, 18)
            expiry = _wrap()
            expiry.setObjectName("resetExpiry")
            urgency = StatusPill()
            heading.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
            heading.addWidget(expiry, 1)
            heading.addWidget(urgency, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addLayout(heading)
            detail = _wrap(muted=True)
            detail.setContentsMargins(28, 0, 0, 0)
            layout.addWidget(detail)
            self.reset_cards.append((card, icon))
            self.reset_rows.append((reset, expiry, urgency, detail))
            self.reset_rows_layout.addWidget(card)

    def _build_history(self) -> QScrollArea:
        page, layout = _scroll_page()
        filters = QHBoxLayout()
        filters.setSpacing(10)
        self.history_window = Choice()
        self.history_window.setAccessibleName(tr("Allowance to show"))
        for name in ("five_hour", "weekly", "monthly"):
            self.history_window.addItem(window_label(name), name)
        self.history_range = Choice()
        self.history_range.setAccessibleName(tr("History date range"))
        self.history_range.addItem(tr("Until this resets"), 0)
        self.history_range.addItem(tr("Last 24 hours"), 1)
        for days in (7, 30, 90):
            self.history_range.addItem(tr({7: "Last 7 days", 30: "Last 30 days", 90: "Last 90 days"}[days]), days)
        for choice in (self.history_window, self.history_range):
            choice.currentIndexChanged.connect(self._render_history)
            filters.addWidget(choice)
        filters.addStretch()
        layout.addLayout(filters)

        # With nothing to plot yet, turning history on is the useful thing to do here.
        self.history_invite = QFrame()
        self.history_invite.setObjectName("allowanceCard")
        invite = QHBoxLayout(self.history_invite)
        invite.setContentsMargins(22, 20, 22, 20)
        invite.setSpacing(16)
        invite.addWidget(HeaderTile("trend_up"), 0, Qt.AlignmentFlag.AlignTop)
        offer = QVBoxLayout()
        offer.setSpacing(8)
        title = _wrap(tr("Keep track of your usage"))
        title.setObjectName("cardTitle")
        offer.addWidget(title)
        offer.addWidget(_wrap(tr("UsageLoop can remember each check so you can see how your allowance changes "
                                 "over days and weeks.")))
        offer.addWidget(_wrap(tr(HISTORY_PRIVACY), muted=True))
        self.start_history = QPushButton(tr("Keep my usage history"))
        self.start_history.setObjectName("primaryButton")
        self.start_history.clicked.connect(lambda: self.keep_history.setChecked(True))
        offer.addSpacing(4)
        offer.addWidget(self.start_history, 0, Qt.AlignmentFlag.AlignLeft)
        invite.addLayout(offer, 1)
        layout.addWidget(self.history_invite)

        self.history_panel = QFrame()
        self.history_panel.setObjectName("chartPanel")
        chart_layout = QVBoxLayout(self.history_panel)
        chart_layout.setContentsMargins(18, 14, 14, 10)
        chart_layout.setSpacing(6)
        legend = QHBoxLayout()
        legend.setSpacing(16)
        self.history_legend = {}
        for key, text in (("checked", "Allowance left at each check"), ("pace", "Even pace"), ("estimate", "Estimate")):
            item = QWidget()
            row = QHBoxLayout(item)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(7)
            row.addWidget(LegendKey(key))
            caption = QLabel(tr(text))
            caption.setObjectName("metricCaption")
            row.addWidget(caption)
            self.history_legend[key] = item
            legend.addWidget(item)
        legend.addStretch()
        chart_layout.addLayout(legend)
        self.history_chart = HistoryChart()
        chart_layout.addWidget(self.history_chart)
        layout.addWidget(self.history_panel)
        self.history_empty = _wrap(muted=True)
        layout.addWidget(self.history_empty)
        self.history_outlook = _wrap()
        layout.addWidget(self.history_outlook)
        layout.addLayout(self._note(tr(
            "These are account totals. On plans that share usage, ChatGPT and Codex are counted together, "
            "and nothing here can show which app, model or message used it.")))

        self.history_storage = QFrame()
        self.history_storage.setObjectName("allowanceCard")
        storage_layout = QVBoxLayout(self.history_storage)
        storage_layout.setContentsMargins(22, 16, 22, 16)
        storage_layout.setSpacing(8)
        self.keep_history = ToggleSwitch(tr("Keep usage history on this PC"))
        self.keep_history.toggled.connect(self.keep_history_changed)
        storage_layout.addWidget(self.keep_history)
        storage_layout.addWidget(_wrap(tr(HISTORY_PRIVACY), muted=True))
        self.history_status = _wrap(muted=True)
        storage_layout.addWidget(self.history_status)
        self.check_regularly = QPushButton(tr("Check every {0} minutes").format(REFRESH_MINUTES))
        self.check_regularly.setObjectName("secondaryButton")
        self.check_regularly.clicked.connect(self.regular_checks_requested)
        storage_layout.addWidget(self.check_regularly, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.history_storage)
        layout.addStretch()
        return page

    def set_keep_history(self, keep: bool) -> None:
        with QSignalBlocker(self.keep_history):
            self.keep_history.setChecked(keep)

    def redraw_history(self) -> None:
        self._history_drawn = 0.0
        self.present(now=time.time())

    def _render_history(self) -> None:
        now = time.time()
        self._history_drawn = now
        name, days = self.history_window.currentData(), self.history_range.currentData()
        window = self.snapshot.window(name) if self.snapshot else None
        readings = self.history.view(name) if self.history is not None else []
        estimate, even_pace = None, False
        if days:
            start, end = now - days * DAY, now
        elif window is not None and window.resets_at and window.duration_minutes and window.resets_at > now:
            start, end = window.resets_at - window.duration_minutes * 60, window.resets_at
            readings = self.history.period(name) if self.history is not None else []
            estimate = forecast(readings, now)
            # A window that hasn't started keeps sliding forward, so it has no pace yet.
            even_pace = end - self.snapshot.quota.observed_at < window.duration_minutes * 60
        else:
            start, end, readings = now - 5 * 3600, now, []
        self.history_chart.set_data(readings, start, end, even_pace=even_pace, forecast=estimate)
        self.history_legend["pace"].setVisible(even_pace)
        self.history_legend["estimate"].setVisible(self.history_chart.forecast is not None)
        shown = len(self.history_chart.readings)
        self.history_panel.setVisible(bool(shown))
        self.history_empty.setText(
            tr("No checks in this range yet. Refresh usage to add one.") if not shown else
            tr("One check so far. The line appears after the next one.") if shown == 1 else "")
        self.history_empty.setVisible(shown < 2)
        invite = shown < 2 and not self.keep_history.isChecked()
        self.history_invite.setVisible(invite)
        self.history_storage.setVisible(not invite)
        self.check_regularly.setVisible(self.keep_history.isChecked() and not self.interval_minutes)
        lines = []
        if estimate is not None and name == "five_hour" and shown:
            lines = [line for line in (estimate_copy(estimate), estimate_basis(estimate)) if line]
        share = (self.snapshot.daily_share(name, now=now, interval_minutes=self.interval_minutes)
                 if self.snapshot and not days else None)
        if share:
            lines.append(daily_share_copy(share))
        self.history_outlook.setText("\n".join(lines))
        self.history_outlook.setVisible(bool(lines))
        status = ""
        if self.history is not None and self.history.save_failed:
            status = tr("The last check couldn’t be saved to this PC.")
        elif self.keep_history.isChecked() and not self.interval_minutes:
            status = tr("Only your own refreshes are recorded. Regular checks give a fuller picture and don’t use your allowance.")
        elif not self.keep_history.isChecked():
            status = tr("Off. Earlier checks stay here until you clear them in Settings."
                        if self.history is not None and self.history.saved else
                        "Off. Checks from this session are shown until you close UsageLoop.")
        self.history_status.setText(status)
        self.history_status.setVisible(bool(status))

    def _build_activity(self) -> QScrollArea:
        page, layout = _scroll_page()
        intro = QHBoxLayout()
        intro.setSpacing(16)
        self.activity_note = _wrap(tr("Codex totals can arrive late or change after a check."), muted=True)
        intro.addWidget(self.activity_note, 1)
        self.activity_range = Choice()
        self.activity_range.setAccessibleName(tr("Activity date range"))
        self.activity_range.addItem(tr("Last 7 days"), 7)
        self.activity_range.addItem(tr("Last 14 days"), 14)
        self.activity_range.currentIndexChanged.connect(self._render_activity)
        intro.addWidget(self.activity_range, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(intro)

        self.activity_cards = QFrame()
        self.activity_cards.setObjectName("metricPanel")
        cards = QHBoxLayout(self.activity_cards)
        cards.setContentsMargins(6, 16, 6, 16)
        cards.setSpacing(0)
        self.activity_values = []
        self.activity_captions = []
        self.activity_tiles = []
        for col, (icon, title) in enumerate((("database", tr("Total tokens")),
                                             ("calendar", tr("Days with data")),
                                             ("flame", tr("Busiest day")))):
            if col:
                cards.addWidget(vertical_rule(52), 0, Qt.AlignmentFlag.AlignVCenter)
            cell = QHBoxLayout()
            cell.setContentsMargins(16, 0, 12, 0)
            cell.setSpacing(12)
            tile = _MetricTile(icon)
            self.activity_tiles.append(tile)
            cell.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)
            text = QVBoxLayout()
            text.setSpacing(1)
            caption = _wrap(title)
            caption.setObjectName("metricCaption")
            text.addWidget(caption)
            value = QLabel()
            value.setObjectName("metricValue")
            text.addWidget(value)
            self.activity_values.append(value)
            sub = _wrap()
            sub.setObjectName("metricCaption")
            text.addWidget(sub)
            self.activity_captions.append(sub)
            if col == 2:
                self.busiest_amount = sub
            text.addStretch()
            cell.addLayout(text, 1)
            cards.addLayout(cell, 1)
        layout.addWidget(self.activity_cards)

        self.activity_chart = QFrame()
        self.activity_chart.setObjectName("chartPanel")
        chart_layout = QVBoxLayout(self.activity_chart)
        chart_layout.setContentsMargins(22, 14, 22, 16)
        chart_layout.setSpacing(11)
        chart_heading = QHBoxLayout()
        date_heading = _wrap(tr("Date (UTC)"))
        date_heading.setObjectName("metricCaption")
        tokens_heading = QLabel(tr("Tokens processed"))
        tokens_heading.setObjectName("metricCaption")
        chart_heading.addWidget(date_heading, 1)
        chart_heading.addWidget(tokens_heading)
        chart_layout.addLayout(chart_heading)
        rule = QFrame()
        rule.setObjectName("cardRule")
        rule.setFixedHeight(1)
        chart_layout.addWidget(rule)
        self.activity_grid = QGridLayout()
        self.activity_grid.setColumnStretch(1, 1)
        self.activity_grid.setHorizontalSpacing(18)
        self.activity_grid.setVerticalSpacing(10)
        chart_layout.addLayout(self.activity_grid)
        layout.addWidget(self.activity_chart)
        self.activity_empty = _wrap(muted=True)
        layout.addWidget(self.activity_empty)
        self.activity_total = _wrap(muted=True)
        layout.addWidget(self.activity_total)
        layout.addStretch()
        self._render_activity()
        return page

    def start_activity_read(self) -> None:
        # The runtime can now be signed into a different account.
        self.discard_activity()
        self._activity_view_waiting = True

    def finish_activity_read(self, activity: TokenActivity | None) -> bool:
        self.set_reading(False)
        if not self._activity_view_waiting:
            return False
        self._activity_view_waiting = False
        self.set_activity(activity)
        return True

    def hideEvent(self, event) -> None:
        self.discard_activity()
        super().hideEvent(event)

    def discard_activity(self) -> None:
        self._activity_view_waiting = False
        if self.activity is not None:
            self.set_activity(None)

    def set_activity(self, activity: TokenActivity | None) -> None:
        self.activity = activity
        self.activity_button.setText(tr("Refresh activity" if activity else "Load activity"))
        set_button_icon(self.activity_button, "refresh" if activity else "bar_chart")
        self._render_activity()

    def _render_activity(self) -> None:
        activity = self.activity
        self.activity_status.setText(
            tr("Last successful check: {0}").format(activity_time(activity.observed_at))
            if activity else tr("Not checked")
        )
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
        # Name the period under the total so it is never read as a lifetime figure.
        self.activity_captions[0].setText(self.activity_range.currentText())
        self.activity_values[1].setText(tr("{0} of {1}").format(
            ui_locale().toString(len(reported)), ui_locale().toString(len(rows))))
        self.activity_values[2].setText(_activity_day(busiest[0]) if peak else "—")
        self.busiest_amount.setText(tr("{0} tokens").format(_compact_tokens(peak)) if peak else "")
        self.busiest_amount.setToolTip(_exact_tokens(peak) if peak else "")
        self.busiest_amount.setVisible(bool(peak))
        for row, (day, tokens) in enumerate(rows):
            date_label = QLabel(_activity_day(day))
            date_label.setObjectName("chartDate")
            date_label.setProperty("muted", tokens is None)
            date_label.setToolTip(ui_locale().toString(QDate(day.year, day.month, day.day), QLocale.FormatType.LongFormat))
            self.activity_grid.addWidget(date_label, row, 0)
            bar = MeterBar(10)
            bar.setObjectName("activityBar")
            bar.setRange(0, 1000)
            bar.setValue(round(1000 * tokens / peak) if tokens is not None and peak else 0)
            bar.setEnabled(tokens is not None)
            exact = _exact_tokens(tokens) if tokens is not None else tr("No data")
            value = _compact_tokens(tokens) if tokens is not None else tr("No data")
            bar.setAccessibleName(f"{date_label.toolTip()} · {exact}")
            bar.setToolTip(exact)
            self.activity_grid.addWidget(bar, row, 1, Qt.AlignmentFlag.AlignVCenter)
            amount = QLabel(value)
            amount.setObjectName("chartValue")
            amount.setProperty("muted", tokens is None)
            amount.setMinimumWidth(64)
            amount.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            amount.setToolTip(exact)
            self.activity_grid.addWidget(amount, row, 2)

    def present(self, *, now: float) -> None:
        snapshot = self.snapshot
        if now - self._history_drawn >= 60:
            self._render_history()
        fresh = snapshot is not None and snapshot.is_fresh(now, self.interval_minutes)
        for name, (card, value, bar, reset) in self.allowance_rows.items():
            window = snapshot.window(name) if snapshot else None
            card.setVisible(window is not None if name == "monthly"
                            else not (name == "five_hour" and snapshot is not None and snapshot.weekly_only))
            remaining = 100 - window.used_percent if window else None
            value.setText(tr("{0:g}% remaining").format(remaining) if remaining is not None else "—")
            bar.setValue(remaining if remaining is not None else 0)
            bar.setEnabled(remaining is not None)
            bar.setAccessibleName(f"{window_label(name)} · {value.text()}")
            low = bool(fresh and window is not None and window.used_percent >= 90
                       and (window.resets_at is None or window.resets_at > now))
            if bar.property("low") != low:
                bar.setProperty("low", low)
                bar.update()
            reset.setText(_reset_time(window, now=now) if window else tr("Not reported" if snapshot else "Not checked"))
            ahead = window.resets_at - now if window and window.resets_at is not None else 0
            self.allowance_left[name].setText(tr("Reset in {0}").format(_time_left(ahead)) if ahead > 0 else "")
            self.allowance_left[name].setVisible(ahead > 0)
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
        for (reset, expiry, urgency, detail), (card, icon) in zip(self.reset_rows, self.reset_cards):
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
            tone = "neutral"
            if show_urgency:
                tone = "warning" if remaining <= DAY else "info" if remaining <= WEEK else "neutral"
                urgency.set_status(tr("{0} left").format(_time_left(remaining)), tone)
            if card.property("tone") != tone:
                card.setProperty("tone", tone)
                card.style().unpolish(card)
                card.style().polish(card)
                set_icon_label(icon, "clock", {"warning": TOKENS.warning,
                                               "info": TOKENS.accent}.get(tone, TOKENS.text_muted))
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

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        compact = self.width() < self.COMPACT_WIDTH
        for tile in self.activity_tiles:
            tile.setVisible(not compact)


class MiniProvider(QFrame):
    """One extra subscription in the mini view: name, amount, bar, reset, weekly."""

    def __init__(self, key: str, name: str, icon: str):
        super().__init__()
        palette = PROVIDERS[key]
        self.setObjectName("usageStrip")
        self.setProperty("provider", key)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(7)
        top = QHBoxLayout()
        top.setSpacing(9)
        top.addWidget(icon_label(icon, palette.accent, 18), 0, Qt.AlignmentFlag.AlignVCenter)
        self.name = QLabel(name)
        self.name.setObjectName("sectionTitle")
        top.addWidget(self.name, 1)
        self.amount = QLabel()
        self.amount.setObjectName("stripValue")
        top.addWidget(self.amount)
        layout.addLayout(top)
        self.bar = MeterBar(8, colors=(palette.deep, palette.bright), track="#2A3E54")
        layout.addWidget(self.bar)
        self.detail = _wrap()
        self.detail.setObjectName("usageDate")
        layout.addWidget(self.detail)

    def present(self, view, now: float) -> None:
        from .provider_view import countdown_text, percent_text, short_label, window_state
        windows = [w for w in view.windows if w.remaining is not None]
        self.amount.setVisible(bool(windows))
        self.bar.setVisible(bool(windows))
        if not windows:
            self.detail.setText(view.empty_title)
            return
        first = windows[0]
        old = view.stale or window_state(first, now) == "passed"
        self.amount.setText(percent_text(first.remaining))
        self.bar.setValue(max(1, int(first.remaining)) if first.remaining > 0 else 0)
        self.bar.setProperty("stale", old)
        self.bar.setProperty("low", not old and first.remaining <= 20)
        self.bar.setAccessibleName(short_label(first) + " · " + self.amount.text())
        self.bar.update()
        parts = [countdown_text(first, now)]
        parts += [short_label(w) + " " + percent_text(w.remaining) for w in windows[1:2]]
        if view.stale:
            parts.append(tr("Older reading"))
        self.detail.setText(" · ".join(part for part in parts if part))


class MiniUsageWindow(QDialog):
    """A movable view of MainWindow's snapshot, refreshed by its existing clock."""

    refresh_requested = Signal()

    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(tr("Mini usage view"))
        self.setObjectName("appRoot")
        self.setMinimumWidth(300)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        card = QFrame()
        card.setObjectName("windowHero")
        readings = QVBoxLayout(card)
        readings.setContentsMargins(18, 16, 18, 16)
        readings.setSpacing(0)
        header, _ = card_header(tr("ChatGPT & Codex"), "clock", object_name="sectionTitle", icon_size=18)
        readings.addLayout(header)
        readings.addSpacing(6)
        self.five_hour = QLabel()
        self.five_hour.setObjectName("miniRemaining")
        self.five_hour.setTextFormat(Qt.TextFormat.RichText)
        readings.addWidget(self.five_hour)
        readings.addSpacing(8)
        self.bar = MeterBar(10)
        self.bar.setObjectName("weeklyBar")
        self.bar.setAccessibleName(window_label("five_hour"))
        readings.addWidget(self.bar)
        readings.addSpacing(8)
        self.countdown = _wrap()
        self.countdown.setObjectName("secondaryMetric")
        readings.addWidget(self.countdown)
        readings.addSpacing(12)
        rule = QFrame()
        rule.setObjectName("cardRule")
        rule.setFixedHeight(1)
        readings.addWidget(rule)
        readings.addSpacing(10)
        self.weekly = _wrap()
        self.weekly.setObjectName("secondaryMetric")
        self.resets = _wrap()
        self.resets.setObjectName("secondaryMetric")
        self.weekly_row = self._fact_row("layers", self.weekly)
        self.resets_row = self._fact_row("history", self.resets)
        readings.addWidget(self.weekly_row)
        readings.addSpacing(6)
        readings.addWidget(self.resets_row)
        readings.addSpacing(8)
        self.status = _wrap()
        self.status.setObjectName("lastAction")
        readings.addWidget(self.status)
        layout.addWidget(card)
        self.provider_panels = {}
        for key, name, icon in (("agy", "Gemini", "gemini"), ("claude", "Claude", "claude")):
            panel = MiniProvider(key, name, icon)
            panel.hide()
            layout.addWidget(panel)
            self.provider_panels[key] = panel
        actions = QHBoxLayout()
        actions.setSpacing(12)
        self.refresh_button = QPushButton(tr("Refresh usage"))
        self.refresh_button.setObjectName("secondaryButton")
        set_button_icon(self.refresh_button, "refresh", size=16)
        self.refresh_button.clicked.connect(self.refresh_requested)
        self.always_on_top = ToggleSwitch(tr("Always on top"))
        self.always_on_top.toggled.connect(self._set_topmost)
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.always_on_top)
        actions.addStretch()
        layout.addLayout(actions)
        self.actions = actions
        self._fit_actions()

    def _fit_actions(self) -> None:
        """Never narrower than the button and switch need in this language."""
        self.ensurePolished()
        self.setMinimumWidth(max(300, self.actions.sizeHint().width() + 24))

    @staticmethod
    def _fact_row(icon: str, label: QLabel) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(9)
        line.addWidget(icon_label(icon, TOKENS.text_muted, 16), 0, Qt.AlignmentFlag.AlignVCenter)
        line.addWidget(label, 1)
        return row

    def show_providers(self, views: dict, *, now: float, busy: bool) -> None:
        """A compact block for each extra subscription. One button refreshes them all."""
        before = [panel.isHidden() for panel in self.provider_panels.values()]
        for key, panel in self.provider_panels.items():
            view = views.get(key)
            panel.setVisible(view is not None)
            if view is not None:
                panel.present(view, now)
        self.refresh_button.setText(tr("Refresh all") if views else tr("Refresh usage"))
        if views:
            self.refresh_button.setEnabled(not busy)
        self._fit_actions()
        self._fit_height()
        if before != [panel.isHidden() for panel in self.provider_panels.values()]:
            self.resize(self.width(), self.minimumHeight())

    def _set_topmost(self, enabled: bool) -> None:
        position = self.pos()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        self.move(position)
        self.show()

    def present(self, snapshot: MonitoringSnapshot | None, *, now: float, interval: int,
                automation: bool, can_refresh: bool) -> None:
        current = snapshot is not None and snapshot.is_fresh(now, interval)
        weekly_only = snapshot is not None and snapshot.weekly_only
        headline = snapshot.window("weekly" if weekly_only else "five_hour") if snapshot else None
        remaining = 100 - headline.used_percent if headline else None
        plain = (tr("{0:g}% remaining").format(remaining) if remaining is not None
                 else tr("Not reported" if snapshot else "Not checked"))
        self.five_hour.setText(remaining_markup(remaining, number_px=34, word_px=16)
                               if remaining is not None else escape(plain))
        self.five_hour.setAccessibleName(plain)
        self.bar.setValue(remaining if remaining is not None else 0)
        self.bar.setEnabled(remaining is not None)
        self.bar.setAccessibleName(window_label("weekly" if weekly_only else "five_hour"))
        low = bool(current and headline is not None and headline.used_percent >= 90)
        if self.bar.property("low") != low:
            self.bar.setProperty("low", low)
            self.bar.update()
        clock = window_countdown(snapshot, now=now, interval=interval)
        if not clock and headline is not None:
            clock = _reset_time(headline, now=now)
        self.countdown.setText(clock)
        self.countdown.setVisible(bool(clock))
        weekly = snapshot.window("weekly") if snapshot else None
        self.weekly.setText(window_label("weekly") if weekly_only else
                            tr("Week {0:g}% left").format(100 - weekly.used_percent) if weekly else "")
        self.weekly.setVisible(weekly is not None)
        self.weekly_row.setVisible(weekly is not None)
        resets = tray_resets(snapshot, now=now, interval=interval)
        self.resets.setText(resets)
        self.resets.setVisible(bool(resets))
        self.resets_row.setVisible(bool(resets))
        status = tr("Automation is on" if automation else "Automation is off")
        if snapshot is not None and not current:
            status += " · " + tr("Older reading")
        self.status.setText(status)
        self.refresh_button.setEnabled(can_refresh)
        self._fit_height()

    def _fit_height(self) -> None:
        """Keep the window tall enough for its wrapped lines.

        Qt does not grow a top-level window for word-wrapped text, so a reading
        that wraps onto an extra line (common in longer languages) would
        otherwise squeeze the large headline instead.
        """
        layout = self.layout()
        if layout is None or not layout.hasHeightForWidth():
            return
        needed = layout.totalHeightForWidth(self.width())
        self.setMinimumHeight(needed)
        if self.height() < needed:
            self.resize(self.width(), needed)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit_height()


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

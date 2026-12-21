"""Reusable presentation widgets for the UsageLoop shell."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo
import math
import re
import time

from PySide6.QtCore import QPointF, QRectF, QSize, QTime, Qt, Signal
from PySide6.QtGui import (
    QColor, QFontMetrics, QFontMetricsF, QGuiApplication, QIcon, QLinearGradient, QPainter, QPen,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QStyle, QStyleOptionSpinBox, QTabBar, QTimeEdit,
    QVBoxLayout, QWidget,
)

from .i18n import format_datetime, tr, ui_locale

from .app_state import AppSettings, ProviderViewState, format_countdown, next_start
from .history import SafeHistory, HistoryStateError, window_seen
from .providers import LIGHTWEIGHT_MODEL_UNAVAILABLE_DETAIL
from .presentation import OperationalPresentation
from .schedule import (
    DAILY,
    FIVE_HOUR_WINDOW_SECONDS,
    WEEKLY,
    next_weekly_start_after,
    schedule_summary,
)
from .ui_icons import icon_pixmap, make_icon, paint_icon
from .ui_theme import TOKENS


CHAIN_OUTCOME_COPY = {
    "ALREADY_ANCHORED": "Current window was already running",
    "ANCHOR_VERIFIED": "Successful",
    "EVIDENCE_TOO_WEAK": "Waiting for clearer Codex status",
    "ROLLOVER_BOUNDARY_UNKNOWN": "Waiting for a confirmed reset time",
    "TRIGGER_NOT_SENT": "No request was sent",
    "RESET_BUFFER": "Waiting briefly after the reset",
    "NOT_ELIGIBLE": "No automatic start needed yet",
    "WEEKLY_UNAVAILABLE": "Weekly limit could not be checked · No request sent",
    "USAGE_POLICY_BLOCKED": "Codex usage policy blocked the start.",
    "WEEKLY_EXHAUSTED": "Weekly limit protected your quota · No request sent",
    "BOOTSTRAP_USAGE_UNSUITABLE": "First window was not safe to start",
    "ATTEMPT_ALREADY_RECORDED": "Start already handled safely",
    "BOOTSTRAP_COOLDOWN": "Waiting before another check",
    "HISTORY_REPAIRED": "Saved history was repaired · Waiting before the next start",
    "VERIFICATION_UNAVAILABLE": "Start could not be confirmed",
    "ANCHOR_NOT_VERIFIED": "Start outcome unclear",
    "CONSENT_REQUIRED": "Waiting for your approval",
    "DRY_RUN": "Dry run only · No request sent",
}


class ToggleSwitch(QCheckBox):
    """A keyboard-accessible switch with no platform-default chrome.

    An optional text label is painted to the right, so it can stand in for a
    labelled QCheckBox while the whole row stays clickable.
    """

    TRACK_WIDTH = 46
    TRACK_HEIGHT = 26

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("toggleSwitch")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if not text:
            self.setFixedSize(self.TRACK_WIDTH, self.TRACK_HEIGHT)

    def sizeHint(self) -> QSize:  # noqa: N802
        if not self.text():
            return QSize(self.TRACK_WIDTH, self.TRACK_HEIGHT)
        width = self.TRACK_WIDTH + 10 + self.fontMetrics().horizontalAdvance(self.text()) + 2
        return QSize(width, max(self.TRACK_HEIGHT, self.fontMetrics().height() + 4))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        top = (self.height() - self.TRACK_HEIGHT) / 2
        track = QRectF(1, top + 1, self.TRACK_WIDTH - 2, self.TRACK_HEIGHT - 2)
        checked = self.isChecked()
        if checked:
            fill = QLinearGradient(track.topLeft(), track.bottomRight())
            fill.setColorAt(0, QColor(TOKENS.accent_bright))
            fill.setColorAt(1, QColor(TOKENS.accent_deep))
            painter.setBrush(fill)
        else:
            painter.setBrush(QColor(TOKENS.surface_sunken))
        border = (TOKENS.text if checked and self.hasFocus() else TOKENS.accent
                  if checked or self.hasFocus() else TOKENS.border_strong)
        painter.setPen(QPen(QColor(border), 1.2 if self.hasFocus() else 1))
        radius = track.height() / 2
        painter.drawRoundedRect(track, radius, radius)
        diameter = track.height() - 6
        x = track.right() - diameter - 3 if checked else track.left() + 3
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF" if checked else TOKENS.text_muted))
        painter.drawEllipse(QRectF(x, track.top() + 3, diameter, diameter))
        if self.text():
            painter.setPen(QColor(TOKENS.text if self.isEnabled() else TOKENS.text_faint))
            painter.drawText(
                QRectF(self.TRACK_WIDTH + 10, 0, self.width() - self.TRACK_WIDTH - 10, self.height()),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self.text(),
            )


class TimeEntry(QTimeEdit):
    """A themed QTimeEdit that keeps Qt's native section-aware interaction."""

    def __init__(
        self,
        value: QTime | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(value or QTime(0, 0), parent)
        self.setLocale(ui_locale())
        self.setDisplayFormat(tr("h:mm AP"))
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self.setAccelerated(True)
        self.setWrapping(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCorrectionMode(
            QAbstractSpinBox.CorrectionMode.CorrectToNearestValue
        )
        self.setToolTip(
            tr("Select the hour, minute, or AM/PM. Type a value or use the arrow controls.")
        )
        self.setAccessibleDescription(
            tr("Local time. Select the hour, minute, or AM/PM, then type or use arrow keys.")
        )

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        color = (
            TOKENS.text_faint
            if not self.isEnabled()
            else TOKENS.accent
            if self.hasFocus()
            else TOKENS.text_muted
        )
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(color), 1.5))
        for control, points_up in (
            (QStyle.SubControl.SC_SpinBoxUp, True),
            (QStyle.SubControl.SC_SpinBoxDown, False),
        ):
            rect = self.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox,
                option,
                control,
                self,
            )
            center = rect.center()
            direction = 1 if points_up else -1
            painter.drawLine(
                QPointF(center.x() - 3.5, center.y() + 2 * direction),
                QPointF(center.x(), center.y() - 2 * direction),
            )
            painter.drawLine(
                QPointF(center.x(), center.y() - 2 * direction),
                QPointF(center.x() + 3.5, center.y() + 2 * direction),
            )


@dataclass(frozen=True)
class ProviderPresentation:
    status: str
    tone: str
    headline: str
    reset: str
    detail: str
    verified: str
    usage: str
    weekly: str
    action: str


@dataclass(frozen=True)
class WeeklySchedulePreview:
    """Scannable local-time values for the Weekly routine preview."""

    day: str
    first_start: str
    next_reset: str
    pause_start: str


def present_provider_state(
    state: ProviderViewState, *, now: float, automation_enabled: bool = False
) -> ProviderPresentation:
    """Map internal Codex evidence onto the five consumer-facing clock states."""
    usage = (
        tr('5-hour window  {0:g}% remaining · {1:g}% used').format(100 - state.used_percent, state.used_percent)
        if state.used_percent is not None else tr("5-hour window  Not checked")
    )
    if state.used_percent is not None and state.reset_at is not None and state.reset_at <= now:
        usage += tr(" · Reset passed; sync to update")
    weekly = (
        (tr('Weekly allowance  {0:g}% used').format(state.weekly_used_percent))
        if state.weekly_used_percent is not None else tr("Weekly allowance  Not available")
    )
    if state.weekly_reset_at is not None:
        weekly += f'  ·  {_reset_copy(state.weekly_reset_at, now=now)}'
    action = _automatic_action_copy(state, now=now)
    if not state.installed:
        return ProviderPresentation(
            tr("NEEDS ATTENTION"), "error", tr("ChatGPT or Codex not found"), tr("No reset information"),
            tr("Install the ChatGPT desktop app or Codex and sign in, then reopen UsageLoop."), tr("No local status yet"),
            usage, weekly, action,
        )

    unanchored_first_window = state.quota_state == "UNANCHORED" and state.last_verified_at is None
    reset = (tr("Reset time not verified") if unanchored_first_window
             else _reset_copy(state.reset_at, now=now))
    if state.usage_checked_at is not None:
        verified = (tr('Last synced {0}').format(_friendly_time(state.usage_checked_at, now=now)))
    elif state.last_verified_at is not None:
        verified = (tr('Last synced {0}').format(_friendly_time(state.last_verified_at, now=now)))
    else:
        verified = tr("Not checked yet")

    if state.status == "Needs attention":
        if state.detail == LIGHTWEIGHT_MODEL_UNAVAILABLE_DETAIL:
            return ProviderPresentation(
                tr("AUTOMATIC STARTS PAUSED"), "error",
                tr("No supported lightweight Codex model"), reset,
                state.detail, verified, usage, weekly, action,
            )
        return ProviderPresentation(
            tr("NEEDS ATTENTION"), "error", tr("A safe check needs attention"), reset,
            tr("Nothing was retried. Diagnostics has the technical reason."),
            verified, usage, weekly, action,
        )
    if state.status == "Checking":
        return ProviderPresentation(
            tr("CHECKING CONNECTION"), "info", tr("Checking Codex compatibility"), reset,
            tr("Reading usage and supported models. No model request is sent."),
            verified, usage, weekly, action,
        )
    if state.status == "Starting":
        return ProviderPresentation(
            tr("STARTING NEXT WINDOW"), "info", tr("Starting the next reset clock"), reset,
            tr("One minimal Codex request is in progress."),
            verified, usage, weekly, action,
        )
    if state.reset_at is None or unanchored_first_window:
        return ProviderPresentation(
            tr("WAITING FOR RESET") if automation_enabled else tr("AUTOMATION OFF"),
            "info" if automation_enabled else "neutral",
            tr("No clock running yet") if unanchored_first_window else tr("No reset clock verified yet"), reset,
            (
                tr("UsageLoop will check Codex and start the first window only after every safety gate passes.")
                if automation_enabled
                else tr("Turn on UsageLoop when you want it to start and maintain the Codex reset clock.")
            ),
            verified, usage, weekly, action,
        )
    if state.status == "Ready":
        return ProviderPresentation(
            tr("CLOCK RUNNING") if automation_enabled else tr("AUTOMATION OFF"),
            "success" if automation_enabled else "neutral",
            format_countdown(state.reset_at, now), reset,
            tr("Codex confirms this reset time. The countdown runs locally with no Codex traffic."),
            verified, usage, weekly, action,
        )
    return ProviderPresentation(
        tr("WAITING FOR RESET") if automation_enabled else tr("AUTOMATION OFF"),
        "info" if automation_enabled else "neutral", format_countdown(state.reset_at, now), reset,
        (
            tr("The previous clock ended. UsageLoop will start the next one after the reset buffer and safety checks.")
            if automation_enabled else
            tr("The previous clock ended. Turn UsageLoop on to keep the next one ready.")
        ),
        verified, usage, weekly, action,
    )


class Choice(QComboBox):
    """A drop-down that looks like one. The theme removes the native arrow."""

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        active = self.isEnabled() and (self.underMouse() or self.hasFocus())
        pen = QPen(QColor(TOKENS.accent if active else TOKENS.text_muted), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        x, y = self.width() - 17, self.height() / 2
        painter.drawPolyline([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)])


class StatusPill(QLabel):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("statusPill")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_status(self, text: str, tone: str) -> None:
        self.setText(tr(text))
        self.setProperty("tone", tone)
        self.style().unpolish(self)
        self.style().polish(self)


def screen_ratio() -> float:
    screen = QGuiApplication.primaryScreen()
    return max(1.0, screen.devicePixelRatio()) if screen is not None else 1.0


def icon_label(name: str, color: str = TOKENS.accent, size: int = 20) -> QLabel:
    """A fixed-size, non-focusable label that shows one line icon."""
    label = QLabel()
    label.setObjectName("cardIcon")
    label.setFixedSize(size, size)
    label.setPixmap(icon_pixmap(name, color, size, screen_ratio()))
    label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
    return label


def set_icon_label(label: QLabel, name: str, color: str) -> None:
    label.setPixmap(icon_pixmap(name, color, label.width(), screen_ratio()))


ICON_GAP = 5


def set_button_icon(button: QPushButton, name: str, *, size: int = 18,
                    color: str | None = None) -> None:
    """Primary buttons carry dark ink icons; every other button a soft one.

    The choice is remembered on the button, so a crowded layout can drop the
    icon (see set_button_icon_hidden) and bring it back without knowing it.
    """
    button.setProperty("iconName", name)
    button.setProperty("iconPx", size)
    button.setProperty("iconColor", color)
    if button.property("iconHidden"):
        button.setIcon(QIcon())
        return
    primary = button.objectName() == "primaryButton"
    color = color or (TOKENS.accent_ink if primary else TOKENS.text_soft)
    button.setIcon(make_icon(name, color, size, disabled=TOKENS.text_faint, gap=ICON_GAP))
    button.setIconSize(QSize(size + ICON_GAP, size))


def button_icon_width(button: QPushButton) -> int:
    """What the icon adds to the button's width: icon, built-in gap, Qt's 4 px."""
    size = button.property("iconPx")
    return 0 if size is None else int(size) + ICON_GAP + 4


def set_button_icon_hidden(button: QPushButton, hidden: bool) -> None:
    if bool(button.property("iconHidden")) == hidden or button.property("iconName") is None:
        return
    button.setProperty("iconHidden", hidden)
    set_button_icon(button, button.property("iconName"), size=button.property("iconPx"),
                    color=button.property("iconColor"))


def card_header(title: str | QLabel, icon: str, *, object_name: str = "cardTitle",
                icon_size: int = 20) -> tuple[QHBoxLayout, QLabel]:
    """Icon plus title, the one header treatment every card shares."""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)
    label = title if isinstance(title, QLabel) else QLabel(title)
    if not label.objectName():
        label.setObjectName(object_name)
    row.addWidget(icon_label(icon, TOKENS.accent, icon_size), 0, Qt.AlignmentFlag.AlignVCenter)
    row.addWidget(label, 1, Qt.AlignmentFlag.AlignVCenter)
    return row, label


def page_scroll() -> QScrollArea:
    """A page that scrolls up and down, and is the same width whether or not it has to.

    If the scroll bar took its space only when needed, a page that gets shorter
    as it gets narrower could switch between the two widths forever.
    """
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    bar = scroll.verticalScrollBar()
    bar.setEnabled(False)  # drawn empty until there is something to scroll
    bar.rangeChanged.connect(lambda low, high: bar.setEnabled(high > low))
    return scroll


def pin_wrapped_heights(root: QWidget) -> None:
    """Give each wrapped label inside ``root`` the height its text needs.

    The dashboard columns size cards from size hints, and Qt estimates a
    wrapped label's hint at a guessed width. Text that wraps onto more lines
    than guessed (longer languages, narrow columns) is then cut off. Clearing
    the minimum first matters: QLabel.heightForWidth never answers below it,
    so a narrow moment would otherwise keep the card tall for good.
    """
    for label in root.findChildren(QLabel):
        if label.wordWrap() and not label.isHidden() and label.width() > 0:
            label.setMinimumHeight(0)
            label.setMinimumHeight(max(0, label.heightForWidth(label.width())))


def vertical_rule(height: int = 40) -> QFrame:
    rule = QFrame()
    rule.setObjectName("verticalRule")
    rule.setFixedWidth(1)
    rule.setFixedHeight(height)
    return rule


class MeterBar(QProgressBar):
    """A pill-shaped meter painted directly, so short values never deform.

    It keeps QProgressBar's value, range and accessibility. A disabled bar
    means "not reported" and shows only a dimmer track; ``low`` switches the
    fill to the warning colour.
    """

    def __init__(self, height: int = 10, parent: QWidget | None = None, *,
                 colors: tuple[str, str] | None = None, track: str = TOKENS.track):
        super().__init__(parent)
        self.colors = colors or (TOKENS.accent_deep, TOKENS.accent_bright)
        self.track = track
        self.setObjectName("meterBar")
        self.setRange(0, 100)
        self.setTextVisible(False)
        self.setFixedHeight(height)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track = QRectF(self.rect())
        radius = track.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.track if self.isEnabled() else "#121E2B"))
        painter.drawRoundedRect(track, radius, radius)
        span = self.maximum() - self.minimum()
        if not self.isEnabled() or span <= 0 or self.value() <= self.minimum():
            return
        fraction = min(1.0, (self.value() - self.minimum()) / span)
        width = min(track.width(), max(track.height(), track.width() * fraction))
        fill = QRectF(track.left(), track.top(), width, track.height())
        gradient = QLinearGradient(fill.topLeft(), fill.topRight())
        if self.property("low"):
            gradient.setColorAt(0, QColor(TOKENS.warning_deep))
            gradient.setColorAt(1, QColor(TOKENS.warning))
        else:
            for stop, name in enumerate(self.colors):
                color = QColor(name)
                if self.property("stale"):
                    color.setAlpha(110)
                gradient.setColorAt(stop, color)
        painter.setBrush(gradient)
        painter.drawRoundedRect(fill, radius, radius)


class StatusGlyph(QLabel):
    """A painted status badge. The label text stays the semantic glyph."""

    COLORS = {"success": TOKENS.accent, "info": TOKENS.accent,
              "warning": TOKENS.warning, "error": TOKENS.error}

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(self.COLORS.get(self.property("tone"), TOKENS.accent))
        glyph = self.text()
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if glyph == "✓" or glyph == "!":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(box)
            ink = QColor(TOKENS.accent_ink)
            if glyph == "✓":
                inset = box.width() * 0.2
                paint_icon(painter, "check", box.adjusted(inset, inset, -inset, -inset), ink, stroke=3.0)
            else:
                pen = QPen(ink, box.width() * 0.11)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                cx = box.center().x()
                painter.drawLine(QPointF(cx, box.top() + box.height() * 0.26),
                                 QPointF(cx, box.top() + box.height() * 0.56))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(ink)
                dot = box.width() * 0.07
                painter.drawEllipse(QPointF(cx, box.top() + box.height() * 0.73), dot, dot)
        else:
            inner = box.adjusted(1, 1, -1, -1)
            painter.setPen(QPen(color, 2))
            painter.setBrush(QColor(TOKENS.accent_tint))
            painter.drawEllipse(inner)
            inset = inner.width() * 0.2
            paint_icon(painter, "clock", inner.adjusted(inset, inset, -inset, -inset), color, stroke=2.4)


class InfoChip(QFrame):
    """A compact icon-and-text chip for supporting facts under a headline."""

    def __init__(self, icon: str, label: QLabel | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("infoChip")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 8, 12, 8)
        layout.setSpacing(9)
        self.icon = icon_label(icon, TOKENS.accent, 16)
        self.label = label or QLabel()
        if not self.label.objectName():
            self.label.setObjectName("chipText")
        self.label.setWordWrap(True)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.label, 1, Qt.AlignmentFlag.AlignVCenter)
        self._icon_name = icon

    def set_tone(self, tone: str, icon: str | None = None) -> None:
        color = {"warning": TOKENS.warning, "neutral": TOKENS.text_muted}.get(tone, TOKENS.accent)
        self._icon_name = icon or self._icon_name
        set_icon_label(self.icon, self._icon_name, color)
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            self.style().unpolish(self)
            self.style().polish(self)


class RowButton(QPushButton):
    """A full-width navigation row with a leading icon and trailing chevron."""

    def __init__(self, text: str = "", icon: str | None = None, parent: QWidget | None = None,
                 *, trailing: str = "chevron_right"):
        super().__init__(text, parent)
        self.setObjectName("rowButton")
        self.trailing = trailing
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if icon:
            self.setIcon(make_icon(icon, TOKENS.accent, 18, gap=ICON_GAP + 3))
            self.setIconSize(QSize(18 + ICON_GAP + 3, 18))

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        size = 16
        rect = QRectF(self.width() - 16 - size, (self.height() - size) / 2, size, size)
        active = self.underMouse() or self.hasFocus()
        paint_icon(painter, self.trailing, rect, TOKENS.accent if active else TOKENS.text_muted)


CHECK_ICONS = {"success": ("check", TOKENS.accent), "warning": ("info", TOKENS.warning), "info": ("info", TOKENS.info)}


class CheckLine(QPushButton):
    """The headline on the Dashboard. Opens the full page."""

    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("checkLine")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(21, 16))
        self.setToolTip(tr("See what happens next and what could stop it."))
        self.shown = None

    def present(self, tone: str, text: str) -> None:
        if (tone, text) != self.shown:
            self.shown = tone, text
            name, color = CHECK_ICONS[tone]
            self.setIcon(make_icon(name, color, 16, gap=5))
            self.setText(text + "  ›")
            self.setAccessibleName(tr("Schedule status") + " · " + text)
            self.changed.emit()


class SegmentedTabBar(QTabBar):
    """Full-width tabs that centre an icon and label together.

    Painted directly so the selected tab matches the cards' teal treatment;
    it is still a QTabBar, so arrow keys and screen readers behave natively.
    """

    HEIGHT = 46
    GAP = 8

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("segmentedTabs")
        self.setExpanding(True)
        self.setDrawBase(False)
        self.setUsesScrollButtons(False)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._icons: list[str] = []
        self._hover = -1

    def set_icons(self, names) -> None:
        self._icons = list(names)
        self.update()

    def _label_width(self, index: int) -> int:
        return self.fontMetrics().horizontalAdvance(self.tabText(index))

    def _compact(self) -> bool:
        """Give up the icons before cutting any label short."""
        return sum(self._label_width(index) + 75 for index in range(self.count())) > self.width()

    def tabSizeHint(self, index: int) -> QSize:  # noqa: N802
        return QSize(self._label_width(index) + (30 if self._compact() else 75), self.HEIGHT)

    def minimumTabSizeHint(self, index: int) -> QSize:  # noqa: N802
        return QSize(min(96, self.tabSizeHint(index).width()), self.HEIGHT)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        hover = self.tabAt(event.position().toPoint())
        if hover != self._hover:
            self._hover = hover
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        metrics = self.fontMetrics()
        last = self.count() - 1
        compact = self._compact()
        for index in range(self.count()):
            rect = QRectF(self.tabRect(index))
            box = rect.adjusted(0.5 if index == 0 else self.GAP / 2, 0.5,
                                -0.5 if index == last else -self.GAP / 2, -0.5)
            selected = index == self.currentIndex()
            gradient = QLinearGradient(box.topLeft(), box.bottomLeft())
            if selected:
                gradient.setColorAt(0, QColor("#143C3D"))
                gradient.setColorAt(1, QColor("#0F2D31"))
                border = TOKENS.accent if self.hasFocus() else "#2FB894"
            elif index == self._hover:
                gradient.setColorAt(0, QColor(TOKENS.surface_hover))
                gradient.setColorAt(1, QColor(TOKENS.surface_raised))
                border = "#3A5068"
            else:
                gradient.setColorAt(0, QColor("#122030"))
                gradient.setColorAt(1, QColor("#0E1A27"))
                border = TOKENS.border_strong
            painter.setBrush(gradient)
            painter.setPen(QPen(QColor(border), 1.6 if selected and self.hasFocus() else 1))
            painter.drawRoundedRect(box, 11, 11)
            text = metrics.elidedText(self.tabText(index), Qt.TextElideMode.ElideRight,
                                      int(box.width() - (12 if compact else 18 + 9 + 24)))
            has_icon = index < len(self._icons) and not compact
            width = (18 + 9 if has_icon else 0) + metrics.horizontalAdvance(text)
            x = box.center().x() - width / 2
            if has_icon:
                paint_icon(painter, self._icons[index], QRectF(x, box.center().y() - 9, 18, 18),
                           TOKENS.accent if selected else TOKENS.text_muted)
                x += 18 + 9
            painter.setPen(QColor("#FFFFFF" if selected else TOKENS.text_soft))
            painter.drawText(QRectF(x, box.top(), width + 4, box.height()),
                             int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)


class HeaderTile(QWidget):
    """The dialog's icon tile: a tinted rounded square holding one line icon."""

    def __init__(self, icon: str, size: int = 50):
        super().__init__()
        self.icon = icon
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(TOKENS.accent_line), 1))
        painter.setBrush(QColor(TOKENS.accent_tint))
        painter.drawRoundedRect(box, 13, 13)
        inset = box.width() * 0.26
        paint_icon(painter, self.icon, box.adjusted(inset, inset, -inset, -inset), TOKENS.accent, stroke=2.2)


class ProviderCard(QFrame):
    def __init__(self, state: ProviderViewState, schedule: ScheduleCard, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("providerCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(280)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 21, 24, 21)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self.name_label = QLabel(tr("Current 5-hour window"))
        self.name_label.setObjectName("providerName")
        self.status_label = StatusPill()
        header.addWidget(self.name_label)
        header.addStretch()
        header.addWidget(self.status_label)
        layout.addLayout(header)
        self.countdown_label = QLabel()
        self.countdown_label.setObjectName("countdown")
        layout.addWidget(self.countdown_label)
        self.reset_label = QLabel()
        self.reset_label.setObjectName("secondaryMetric")
        layout.addWidget(self.reset_label)
        self.detail_label = QLabel()
        self.detail_label.setObjectName("detail")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)
        self.update_button = QPushButton(tr("Check for updates"))
        self.update_button.setObjectName("secondaryButton")
        self.update_button.setVisible(False)
        layout.addWidget(self.update_button, 0, Qt.AlignmentFlag.AlignLeft)

        rule = QFrame()
        rule.setObjectName("cardRule")
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFixedHeight(1)
        layout.addSpacing(3)
        layout.addWidget(rule)
        self.metadata_label = QLabel()
        self.metadata_label.setProperty("muted", True)
        self.metadata_label.setWordWrap(True)
        layout.addWidget(self.metadata_label)
        self.usage_label = QLabel()
        self.usage_label.setObjectName("metricLabel")
        self.usage_label.setWordWrap(True)
        layout.addWidget(self.usage_label)
        self.usage_bar = _metric_bar("usageBar")
        layout.addWidget(self.usage_bar)
        layout.addSpacing(2)
        self.sync_button = QPushButton(tr("Sync schedule"))
        self.sync_button.setObjectName("secondaryButton")
        set_button_icon(self.sync_button, "refresh")
        self.sync_button.setToolTip(tr("Rechecks the reset clock for scheduling. Sends no model request."))
        self.sync_status = QLabel('')
        self.sync_status.setProperty("muted", True)
        self.sync_status.setWordWrap(True)
        self.sync_status.hide()
        schedule.actions.addWidget(self.sync_button, 1, 0)
        schedule.layout().addWidget(self.sync_status)
        self.action_button = QPushButton(tr("Start my first window now"))
        self.action_button.setObjectName("primaryButton")
        self.action_button.setVisible(False)
        schedule.layout().addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.update_state(state, now=time.time(), automation_enabled=False)

    def update_state(
        self, state: ProviderViewState, *, now: float, automation_enabled: bool = False,
        operational: OperationalPresentation | None = None,
    ) -> None:
        presented = present_provider_state(state, now=now, automation_enabled=automation_enabled)
        if operational is not None:
            presented = replace(presented, status=operational.card_status,
                                tone=operational.tone,
                                headline=operational.card_headline,
                                detail=operational.card_detail)
        self.status_label.set_status(presented.status, presented.tone)
        if self.property("tone") != presented.tone:
            self.setProperty("tone", presented.tone)
            self.style().unpolish(self)
            self.style().polish(self)
        self.countdown_label.setText(tr(presented.headline))
        self.reset_label.setText(tr(presented.reset))
        self.detail_label.setText(tr(presented.detail))
        self.update_button.setVisible(
            state.detail == LIGHTWEIGHT_MODEL_UNAVAILABLE_DETAIL
        )
        self.metadata_label.setText(tr(presented.verified))
        self.usage_label.setText(tr(presented.usage))
        self.usage_bar.setEnabled(state.used_percent is not None)
        self.usage_bar.setValue(int(100 - state.used_percent) if state.used_percent is not None else 0)
        self.usage_bar.setAccessibleName(presented.usage)

    def set_sync_state(self, state: str) -> None:
        messages = {
            "idle": "",
            "syncing": tr("Syncing…"),
            "updated": tr("Sync complete"),
            "inconclusive": tr("Couldn’t confirm Codex usage"),
            "unavailable": tr("ChatGPT or Codex not found"),
        }
        self.sync_status.setText(tr(messages[state]))
        self.sync_status.setVisible(state != "idle")
        self.sync_button.setEnabled(state != "syncing")


class ScheduleCard(QFrame):
    """Consumer-facing summary of when the next window can start."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("scheduleCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(8)

        header, self.automation_heading = card_header(tr("Automation"), "bolt")
        self.automation_toggle = ToggleSwitch()
        self.automation_toggle.setAccessibleName(tr("Keep my 5-hour windows ready"))
        self.automation_toggle.setToolTip(tr("Turn UsageLoop automation on or off"))
        header.addWidget(self.automation_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)
        layout.addSpacing(4)

        self.mode_label = QLabel()
        self.mode_label.setObjectName("scheduleMode")
        self.mode_label.setWordWrap(True)
        layout.addWidget(self.mode_label)
        self.detail_label = QLabel()
        self.detail_label.setObjectName("detail")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)
        layout.addSpacing(6)
        layout.addStretch(1)

        next_title = QLabel(tr("NEXT ACTION"))
        next_title.setObjectName("eyebrow")
        layout.addWidget(next_title)
        next_row = QHBoxLayout()
        next_row.setSpacing(10)
        self.next_icon = icon_label("calendar", TOKENS.accent, 20)
        # Three pixels taller than the icon so it centres on the first text line.
        self.next_icon.setFixedSize(20, 23)
        self.next_icon.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        next_row.addWidget(self.next_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.next_label = QLabel()
        self.next_label.setObjectName("scheduleNext")
        self.next_label.setWordWrap(True)
        self.next_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        next_row.addWidget(self.next_label, 1)
        layout.addLayout(next_row)
        self.check_line = CheckLine()
        layout.addWidget(self.check_line, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(6)
        self.pause_button = QPushButton(tr("Pause until tomorrow"))
        self.pause_button.setObjectName("secondaryButton")
        set_button_icon(self.pause_button, "pause")
        self.manage_button = QPushButton(tr("Manage schedule"))
        self.manage_button.setObjectName("secondaryButton")
        set_button_icon(self.manage_button, "calendar")
        self.history_button = QPushButton(tr("Recent starts"))
        self.history_button.setObjectName("secondaryButton")
        set_button_icon(self.history_button, "history")
        self.history_button.setToolTip(tr("See which window starts were confirmed, not sent, or left uncertain."))
        self.actions = QGridLayout()
        self.actions.setHorizontalSpacing(8)
        self.actions.setVerticalSpacing(10)
        self.actions.setColumnStretch(0, 1)
        self.actions.setColumnStretch(1, 1)
        self.actions.addWidget(self.manage_button, 0, 0)
        self.actions.addWidget(self.history_button, 0, 1)
        self.actions.addWidget(self.pause_button, 1, 1)
        layout.addLayout(self.actions)
        self.last_action_label = QLabel()
        self.last_action_label.setObjectName("lastAction")
        self.last_action_label.setWordWrap(True)
        layout.addWidget(self.last_action_label)

    def fit_wrapped_text(self) -> None:
        margins = self.layout().contentsMargins()
        width = max(1, self.width() - margins.left() - margins.right())
        # QLabel.heightForWidth never answers below the label's own minimum
        # height, so clear it first; otherwise a narrow window leaves the card
        # permanently too tall once it widens again.
        for label, available in ((self.mode_label, width), (self.detail_label, width),
                                 (self.last_action_label, width),
                                 # The next action sits beside its 20 px icon and 10 px gap.
                                 (self.next_label, max(1, width - 30))):
            label.setMinimumHeight(0)
            label.setMinimumHeight(max(0, label.heightForWidth(available)))
        self._fit_actions(width)

    def _fit_actions(self, width: int) -> None:
        """Keep every action label whole as the card narrows.

        Two dashboard columns at 1024 px leave each button about 210 px, which
        longer French and Portuguese labels need on their own. The icons go
        first, together; if the labels still cannot share a row (a larger UI
        font, wider system fonts), the buttons stack in one column. Both steps
        undo themselves as soon as there is room.
        """
        sync = getattr(self, "_sync_action", None)
        if sync is None:
            # ProviderCard adds its Sync button to this grid after construction.
            own = (self.manage_button, self.history_button, self.pause_button)
            found = [self.actions.itemAt(index).widget() for index in range(self.actions.count())]
            sync = self._sync_action = next(
                (widget for widget in found if isinstance(widget, QPushButton) and widget not in own), None)
        buttons = [self.manage_button, self.history_button, sync, self.pause_button]
        buttons = [button for button in buttons if isinstance(button, QPushButton)]

        def text_width(button: QPushButton) -> int:
            if button.isHidden():
                return 0
            icon = 0 if button.property("iconHidden") else button_icon_width(button)
            return button.sizeHint().width() - icon

        # Row-major pairs: the first column holds every other button.
        left = max((text_width(button) for button in buttons[0::2]), default=0)
        right = max((text_width(button) for button in buttons[1::2]), default=0)
        icon = max((button_icon_width(button) for button in buttons), default=0)
        spacing = self.actions.horizontalSpacing()
        for button in buttons:
            set_button_icon_hidden(button, left + right + 2 * icon + spacing > width)
        self._stack_actions(left + right + spacing > width, buttons)

    def _stack_actions(self, stacked: bool, buttons: list[QPushButton]) -> None:
        if getattr(self, "_actions_stacked", False) == stacked:
            return
        self._actions_stacked = stacked
        for button in buttons:
            self.actions.removeWidget(button)
        for index, button in enumerate(buttons):
            row, column = (index, 0) if stacked else divmod(index, 2)
            self.actions.addWidget(button, row, column)
        self.actions.setColumnStretch(1, 0 if stacked else 1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_wrapped_text()

    def update_schedule(
        self,
        settings: AppSettings,
        state: ProviderViewState,
        *,
        now: float,
        next_action: str | None = None,
        weekly_only: bool = False,
    ) -> None:
        enabled = settings.automation_enabled
        if settings.schedule_mode == DAILY:
            time_text = format_datetime(
                datetime(2000, 1, 1, settings.daily_start_hour, settings.daily_start_minute),
                "%I:%M %p",
            )
            self.mode_label.setText(tr('At {0} each day').format(time_text))
            self.detail_label.setText(
                tr("Starts only after the current window ends and this local time arrives.")
            )
        elif settings.schedule_mode == WEEKLY:
            self.mode_label.setText(tr("Weekly routine"))
            self.detail_label.setText(
                tr("Keeps windows rolling during the day, then pauses so tomorrow's first start stays on schedule.")
            )
        elif not enabled and not settings.first_run_complete:
            # Nobody has chosen a routine yet, so say what this is instead of describing one.
            self.mode_label.setText(tr("No five-hour start to schedule" if weekly_only else "Start windows automatically"))
            self.detail_label.setText(
                tr("Codex isn't reporting a five-hour window right now. There's no five-hour start to schedule."
                   if weekly_only else
                   "Optional. Sends one small Codex request after a reset, so your next five hours start right away.")
            )
        else:
            self.mode_label.setText(tr("As soon as reset passes"))
            self.detail_label.setText(
                tr("Starts the next window after the current reset and safety buffer.")
            )

        if next_action is not None:
            self.next_label.setText(tr(next_action))
            return
        if not enabled:
            self.next_label.setText(tr("No automatic requests while automation is off"))
            return

        if settings.pause_active(now):
            self.detail_label.setText(tr("Automation stays on.\nYour routine is unchanged."))
            self.next_label.setText(tr('Resumes {0}').format(pause_until_text(settings.automation_paused_until)))
            return

        summary = next_start(settings, state, now=now)
        if summary is None:
            self.next_label.setText(tr("First window starts only when you ask"))
            return
        if settings.schedule_mode == WEEKLY and summary.phase == "overnight_pause":
            target = _schedule_time(summary.next_action_at, now=now)
            target = target[0].lower() + target[1:]
            self.next_label.setText(tr('Overnight pause · first start {0}').format(target))
        elif settings.schedule_mode == WEEKLY and summary.phase == "active_window":
            self.next_label.setText(
                tr("Current window stays active until it resets")
            )
        elif summary.due and summary.phase == "scheduled_first_start":
            self.next_label.setText(tr("Scheduled first start is due now"))
        elif summary.due and summary.phase == "continuous_rollover":
            self.next_label.setText(tr("Daytime rollover safety checks are due now"))
        elif summary.due:
            self.next_label.setText(tr("Safety checks are due now"))
        elif summary.next_action_at is not None:
            self.next_label.setText(tr(_schedule_time(summary.next_action_at, now=now)))


def pause_until_text(timestamp: float) -> str:
    return format_datetime(datetime.fromtimestamp(timestamp), "%a, %b %d, %Y at %I:%M %p")


def automatic_start_history_copy(history: SafeHistory | None, *, now: float) -> str:
    """Use existing rollover records, never a quota-observation timestamp."""
    if history is None:
        return tr("Last automatic start: None yet")
    try:
        attempts = [item for item in history.trigger_attempts() if item.mode == "rollover"]
    except (OSError, HistoryStateError):
        return tr("Last automatic start: History unavailable")
    if not attempts:
        return tr("Last automatic start: None yet")
    attempt = attempts[-1]
    when = _schedule_time(attempt.updated_at, now=now)
    if window_seen(attempt):
        reset = attempt.window_reset_at
        outcome = (tr("Window active") + " · " + tr("Resets at {0}").format(
            format_datetime(_local_datetime(reset, None), "%I:%M %p"))
            if reset is not None and reset > now else tr("Window seen"))
        return tr('Last automatic start: {0} · {1}').format(when, outcome)
    outcome = {
        "reserved": tr("Preparing"),
        "launch_attempted": tr("Starting"),
        "request_possibly_sent": tr("Outcome unclear"),
        "verified": tr("Successful"),
        "failed_recoverable": tr("Stopped before sending"),
        "failed_guarded": tr("Not verified"),
    }[attempt.state]
    return (tr('Last automatic start: {0} · {1}').format(when, outcome))


def _schedule_time(
    timestamp: float, *, now: float, timezone: tzinfo | None = None
) -> str:
    try:
        local = _local_datetime(timestamp, timezone)
        current = _local_datetime(now, timezone)
    except (OSError, OverflowError, ValueError):
        return tr("After the current reset")
    time_text = format_datetime(local, "%I:%M %p")
    if local.date() == current.date():
        return (tr('Today at {0}').format(time_text))
    if local.date() == current.date() + timedelta(days=1):
        return (tr('Tomorrow at {0}').format(time_text))
    return format_datetime(local, "%a, %b %d at %I:%M %p")


def daily_schedule_example(
    reset_at: int | float | None,
    *,
    hour: int,
    minute: int,
    now: float | None = None,
    timezone: tzinfo | None = None,
) -> str:
    """Explain the selected daily schedule using the current cached reset."""
    current = time.time() if now is None else float(now)
    selected = format_datetime(datetime(2000, 1, 1, hour, minute), "%I:%M %p")
    if reset_at is None:
        return (
            (tr('After the current window ends, UsageLoop will start the next one at {0}.').format(selected))
        )
    try:
        summary = schedule_summary(
            DAILY,
            boundary_reset_at=float(reset_at),
            now=current,
            hour=hour,
            minute=minute,
            timezone=timezone,
        )
    except (OSError, OverflowError, ValueError):
        return (
            (tr('After the current window ends, UsageLoop will start the next one at {0}.').format(selected))
        )
    reset = _inline_schedule_time(float(reset_at), now=current, timezone=timezone)
    if reset is None:
        return (
            (tr('After the current window ends, UsageLoop will start the next one at {0}.').format(selected))
        )
    tense = tr("previous window ended") if reset_at <= current else tr("current window ends")
    if summary.due:
        next_action = tr("UsageLoop is due to start the next one now.")
    else:
        scheduled = _inline_schedule_time(
            summary.next_action_at, now=current, timezone=timezone
        )
        if scheduled is None:
            return (
                (tr('After the current window ends, UsageLoop will start the next one at {0}.').format(selected))
            )
        next_action = tr('UsageLoop will start the next one {0}.').format(scheduled)
    return (
        tr('Your {0} {1}. {2}').format(tense, reset, next_action)
    )


def weekly_schedule_preview(
    weekly_times: tuple[tuple[int, int], ...],
    *,
    now: float | None = None,
    timezone: tzinfo | None = None,
) -> str:
    """Describe the next weekly target and its derived overnight pause."""
    details = weekly_schedule_preview_details(
        weekly_times, now=now, timezone=timezone
    )
    return (
        (tr('{0}: first start around {1} · next reset around {2}\nOvernight pause begins around {3}.').format(details.day, details.first_start, details.next_reset, details.pause_start))
    )


def weekly_schedule_preview_details(
    weekly_times: tuple[tuple[int, int], ...],
    *,
    now: float | None = None,
    timezone: tzinfo | None = None,
) -> WeeklySchedulePreview:
    """Return the same Weekly preview as separate presentation fields."""
    current = time.time() if now is None else float(now)
    target = next_weekly_start_after(current, weekly_times, timezone=timezone)

    def clock(timestamp: float) -> str:
        return format_datetime(_local_datetime(timestamp, timezone), "%I:%M %p")

    target_local = _local_datetime(target, timezone)
    current_local = _local_datetime(current, timezone)
    if target_local.date() == current_local.date():
        day = tr("Today")
    elif target_local.date() == current_local.date() + timedelta(days=1):
        day = tr("Tomorrow")
    else:
        day = tr(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")[target_local.weekday()])
    return WeeklySchedulePreview(
        day=day,
        first_start=clock(target),
        next_reset=clock(target + FIVE_HOUR_WINDOW_SECONDS),
        pause_start=clock(target - FIVE_HOUR_WINDOW_SECONDS),
    )


def _local_datetime(timestamp: float, timezone: tzinfo | None) -> datetime:
    if timezone is None:
        return datetime.fromtimestamp(timestamp).astimezone()
    return datetime.fromtimestamp(timestamp, timezone)


def _inline_schedule_time(
    timestamp: float | None, *, now: float, timezone: tzinfo | None
) -> str | None:
    if timestamp is None:
        return None
    label = _schedule_time(timestamp, now=now, timezone=timezone)
    if label == tr("After the current reset"):
        return None
    if label.startswith((tr("Today"), tr("Tomorrow"))):
        return label[0].lower() + label[1:]
    return label


def _automatic_action_copy(state: ProviderViewState, *, now: float) -> str:
    action = state.last_action
    if not action:
        return tr("Last automatic start: None yet")
    outcome = re.sub(r"[^A-Z0-9]+", "_", action.upper()).strip("_")
    if outcome == "ANCHOR_VERIFIED":
        return tr("Last automatic start: Successful")
    if outcome in CHAIN_OUTCOME_COPY:
        return (tr('Last automatic start: {0}').format(tr(CHAIN_OUTCOME_COPY[outcome])))
    normalized = action.casefold()
    if "unclear" in normalized or "not verified" in normalized:
        return tr("Last automatic start: Outcome unclear")
    if "before" in normalized and "sent" in normalized:
        return tr("Last automatic start: Stopped before sending")
    if "preparing" in normalized or "starting" in normalized:
        return tr("Automatic start in progress")
    if "verified" in normalized or "successful" in normalized:
        return tr("Last automatic start: Successful")
    return tr("Last automatic start: Action recorded · See Technical details")


def _metric_bar(name: str) -> QProgressBar:
    bar = MeterBar(8)
    bar.setObjectName(name)
    return bar


def make_surface_card(
    title: str, description: str | None = None, *, icon: str | None = None,
    parent: QWidget | None = None,
) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame(parent)
    card.setObjectName("surfaceCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(22, 20, 22, 20)
    layout.setSpacing(10)
    title_label = QLabel(tr(title))
    title_label.setObjectName("sectionTitle")
    if icon:
        # A widget rather than a bare layout, so every item in the card stays a
        # widget that layout checks can measure.
        header_widget = QWidget()
        header, _ = card_header(title_label, icon, icon_size=19)
        header_widget.setLayout(header)
        layout.addWidget(header_widget)
    else:
        layout.addWidget(title_label)
    if description:
        description_label = QLabel(tr(description))
        description_label.setProperty("muted", True)
        description_label.setWordWrap(True)
        layout.addWidget(description_label)
    return card, layout


def _reset_copy(reset_at: int | None, *, now: float) -> str:
    if reset_at is None:
        return tr("Reset time not verified")
    try:
        local = datetime.fromtimestamp(reset_at).astimezone()
        current = datetime.fromtimestamp(now).astimezone()
    except (OSError, OverflowError, ValueError):
        return tr("Reset time unavailable")
    if reset_at <= now:
        return (tr('Previous window ended {0}').format(format_datetime(local, "%a at %I:%M %p")))
    if local.date() == current.date():
        return (tr('Resets at {0}').format(format_datetime(local, "%I:%M %p")))
    return (tr('Resets {0}').format(format_datetime(local, "%a at %I:%M %p")))


def _friendly_time(timestamp: float | None, *, now: float) -> str:
    if timestamp is None:
        return tr("at an unknown time")
    try:
        local = datetime.fromtimestamp(timestamp).astimezone()
        current = datetime.fromtimestamp(now).astimezone()
    except (OSError, OverflowError, ValueError):
        return tr("at an unknown time")
    if local.date() == current.date():
        return format_datetime(local, "%I:%M %p")
    return format_datetime(local, "%b %d at %I:%M %p")


class ElidingLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._full_text = tr(text)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        super().setText(tr(text))

    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802
        self._full_text = tr(text)
        self._apply_elision()

    def sizeHint(self):
        # Text can end partway through a pixel on scaled displays. Rounding down
        # cut the last letters off at 125% and above.
        width = math.ceil(QFontMetricsF(self.font()).horizontalAdvance(self._full_text))
        return QSize(width, super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elision()

    def _apply_elision(self) -> None:
        elided = QFontMetrics(self.font()).elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, max(0, self.width())
        )
        if elided != super().text():
            super().setText(tr(elided))


class HealthRowWidget(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("healthRow")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.label = QLabel()
        self.label.setObjectName("healthLabel")
        self.detail = QLabel()
        self.detail.setObjectName("healthDetail")
        self.detail.setWordWrap(True)
        self.detail.setMinimumWidth(160)
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text.addWidget(self.label)
        text.addWidget(self.detail)
        layout.addLayout(text, 1)
        self.badge = StatusPill()
        self.badge.setFixedHeight(24)
        self.badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)

    def update_row(self, row) -> None:
        self.label.setText(tr(row.label))
        self.detail.setText(tr(row.detail))
        self.badge.set_status(row.status.upper(), row.tone)


class Disclosure(QWidget):
    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.toggle = QPushButton(f'▸  {title}')
        self.toggle.setObjectName("disclosureToggle")
        self.toggle.setCheckable(True)
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._title = title
        self.body = QWidget()
        self.body.setVisible(False)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        layout.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.body)
        self.toggle.toggled.connect(self._on_toggled)

    def _on_toggled(self, checked: bool) -> None:
        self.body.setVisible(checked)
        self.toggle.setText(f"{('▾' if checked else '▸')}  {self._title}")

    def add_widget(self, widget: QWidget) -> None:
        self.body_layout.addWidget(widget)

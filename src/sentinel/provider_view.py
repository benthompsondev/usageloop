"""Shared provider cards, strips and schedule rows.

Every provider hands over the same small view objects, so a new one gets the
same card, stale and empty states, bars and schedule row without new widgets.
Nothing here reads usage or sends a request.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from html import escape
from math import ceil, floor
import re

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QKeyEvent, QTextDocument
from PySide6.QtWidgets import (
    QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from .activity import activity_time
from .i18n import format_datetime, tr, ui_locale
from .ui_components import CheckLine, MeterBar, StatusPill, _schedule_time, icon_label, set_button_icon, vertical_rule
from .ui_icons import make_icon
from .ui_theme import PROVIDERS, TOKENS
from .usage_snapshot import _time_left


LOW_REMAINING = 20
CARD_TRACK = "#2A3E54"


@dataclass(frozen=True)
class WindowView:
    """One allowance window. ``remaining`` is None when nothing was reported."""

    name: str  # five_hour, weekly or monthly
    remaining: float | None
    reset_at: float | None = None
    label: str = ""
    #: What an unused window is waiting for, in the provider's own terms.
    idle_hint: str = ""
    #: Full, with a reset time that could be a running window's or just a moving one.
    unclear: bool = False


@dataclass(frozen=True)
class ProviderView:
    windows: tuple[WindowView, ...] = ()
    checked_at: float | None = None
    stale: bool = False
    pill: str = ""
    tone: str = "neutral"
    #: Shown instead of readings until there is something to show.
    empty_title: str = ""
    empty_detail: str = ""
    action: str = ""
    busy: bool = False
    #: One plain sentence under the readings, such as why a refresh failed.
    note: str = ""


@dataclass(frozen=True)
class ScheduleView:
    state: str = "off"  # on, paused, off, busy or attention
    text: str = ""
    detail: str = ""
    #: How the last start went, or why the last chosen time sent nothing.
    last: str = ""
    edit_label: str = ""
    #: The one action that fits this state: Pause, Resume, Cancel or Sign in.
    action_label: str = ""
    action_icon: str = "pause"


PILLS = {"on": ("On", "success"), "paused": ("Paused", "warning"), "off": ("Off", "neutral"),
         "busy": ("Checking…", "info"), "attention": ("Needs attention", "warning")}


def friendly_number(value: float) -> str:
    """Whole numbers stay whole; anything else keeps one decimal.

    A partly used allowance never reads as 100%, and the last of one never as 0%.
    """
    value = max(0.0, min(100.0, float(value)))
    shown = round(value, 1)
    if value < 100:
        shown = min(shown, 99.9)
    if value > 0:
        shown = max(shown, 0.1)
    return str(int(shown)) if shown.is_integer() else ui_locale().toString(shown, "f", 1)


def percent_text(value: float, template: str = "{0:g}% left") -> str:
    return tr(template).replace("{0:g}", friendly_number(value))


def percent_markup(value: float, template: str, *, number_px: int, word_px: int,
                   color: str = TOKENS.text) -> str:
    """Emphasise the number inside a translated percentage, whatever the word order."""
    text = tr(template)
    match = re.search(r"\{0:g\}\s?%", text)
    if match is None:
        return escape(percent_text(value, template))

    def words(part: str) -> str:
        if not part.strip():
            return ""
        body = escape(part).replace(" ", "&nbsp;")
        return f'<span style="font-size:{word_px}px; font-weight:500; color:#B4C2D2;">{body}</span>'

    number = escape(match.group(0).replace("{0:g}", friendly_number(value)))
    return (words(text[:match.start()])
            + f'<span style="font-size:{number_px}px; font-weight:750; color:{color};">{number}</span>'
            + words(text[match.end():]))


def window_state(window: WindowView | None, now: float) -> str:
    """missing, passed, running, idle (nothing used yet), unclear (full, but it takes
    another reading to tell) or unknown (no reset time given)."""
    if window is None or (window.remaining is None and window.reset_at is None):
        return "missing"
    if window.reset_at is not None:
        return "passed" if window.reset_at <= now else "running"
    if window.unclear:
        return "unclear"
    return "idle" if window.remaining is not None and window.remaining >= 100 else "unknown"


def short_label(window: WindowView) -> str:
    return window.label or {"five_hour": tr("5-hour window"), "weekly": tr("Weekly"),
                            "monthly": tr("Monthly")}[window.name]


def countdown_text(window: WindowView, now: float) -> str:
    state = window_state(window, now)
    if state == "running":
        return tr("Resets in {0}").format(_time_left(window.reset_at - now))
    if state == "idle" and window.name != "five_hour":
        return tr("Not used yet")
    return {"passed": tr("This window has reset"), "idle": tr("No window running"),
            "unclear": tr("Reset time not confirmed yet"),
            "unknown": tr("Reset time unavailable")}.get(state, "")


def date_text(window: WindowView, now: float) -> str:
    state = window_state(window, now)
    if state == "running":
        return _schedule_time(window.reset_at, now=now)
    if state == "passed":
        return tr("Refresh to see your new allowance")
    return window.idle_hint if state in {"idle", "unclear"} else ""


def summary_line(name: str, view: ProviderView, now: float) -> str:
    """One compact line for the tray: the name, then each current window."""
    parts = []
    for window in view.windows:
        if window.remaining is None or window_state(window, now) == "passed":
            continue
        period = window.label or {"five_hour": tr("5-hour"), "weekly": tr("Weekly"),
                                  "monthly": tr("Monthly")}[window.name]
        parts.append(period + " " + percent_text(window.remaining))
    if not parts:
        return name + " · " + (view.empty_title or tr("Not checked"))
    return name + " · " + " · ".join(parts) + (" · " + tr("Older reading") if view.stale else "")


def checked_time(at: float, now: float) -> str:
    """The time alone today, with the day once that could be misread."""
    try:
        when, today = datetime.fromtimestamp(at), datetime.fromtimestamp(now)
    except (OSError, OverflowError, ValueError):
        return tr("Time unavailable")
    return format_datetime(when, "%I:%M %p" if when.date() == today.date() else "%a, %b %d at %I:%M %p")


def repolish(widget: QWidget, name: str, value) -> None:
    if widget.property(name) != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def named_label(name: str, text: str = "", *, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setObjectName(name)
    label.setWordWrap(wrap)
    return label


def text_width(label: QLabel) -> int:
    """How wide the words are on one line, whether or not the label wraps them."""
    label.ensurePolished()
    return label.fontMetrics().horizontalAdvance(label.text()) + 2


def markup_width(label: QLabel, markup: str) -> int:
    """How wide formatted words would be in this label's own font."""
    label.ensurePolished()
    words = QTextDocument()
    words.setDefaultFont(label.font())
    words.setDocumentMargin(0)
    words.setHtml(markup)
    return ceil(words.idealWidth()) + 2


def wrapped_height(metrics: QFontMetrics, text: str, width: int) -> int:
    """How tall the words are when they wrap, with the same small allowance as text_width."""
    return metrics.boundingRect(QRect(0, 0, width - 2, 1000), Qt.TextFlag.TextWordWrap, text).height()


def keep_height(widget: QWidget) -> None:
    """Hold the height wrapped words need at this width, so a short page can't squeeze them."""
    layout = widget.layout()
    # Innermost first. A nested row otherwise answers with the size of the words it had before.
    for child in reversed(widget.findChildren(QWidget)):
        if child.layout() is not None:
            child.layout().invalidate()
            child.layout().activate()
    layout.invalidate()
    layout.activate()
    # Back to the plain minimum once nothing wraps, or it stays as tall as it was when narrow.
    hold_height(widget, layout.totalHeightForWidth(widget.width()) if layout.hasHeightForWidth() else 0)


def hold_height(widget: QWidget, height: int) -> None:
    """Set a minimum height and lay the contents out in it.

    While a page is being shown, Qt grows a widget to its new minimum without
    telling its layout, which would leave the contents squeezed into the old height.
    """
    widget.setMinimumHeight(max(0, height))
    widget.layout().setGeometry(widget.contentsRect())


class WindowBlock(QWidget):
    """One window's readings, as the card's headline or its smaller second row."""

    def __init__(self, provider: str, *, primary: bool):
        super().__init__()
        self.primary = primary
        self.number_px, self.word_px = (64, 23) if primary else (21, 17)
        palette = PROVIDERS[provider]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.value = named_label("usageValue")
        self.value.setTextFormat(Qt.TextFormat.RichText)
        self.bar = MeterBar(14 if primary else 12, colors=(palette.deep, palette.bright), track=CARD_TRACK)
        self.date = named_label("usageDate", wrap=True)
        if primary:
            self.title = named_label("usageLabel")
            self.countdown = named_label("usageCountdown", wrap=True)
            #: Takes the card's status when there is no room for it beside the name.
            self.heading = QHBoxLayout()
            self.heading.setSpacing(9)
            self.heading.addWidget(self.title, 1)
            layout.addLayout(self.heading)
            layout.addWidget(self.value)
            layout.addWidget(self.countdown)
            layout.addSpacing(12)
            layout.addWidget(self.bar)
            layout.addSpacing(8)
            layout.addWidget(self.date)
        else:
            self.title = named_label("usageSecondaryTitle")
            self.countdown = named_label("usageSecondaryReset")
            self.countdown.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
            self.header.setSpacing(9)
            named = QHBoxLayout()
            named.setSpacing(9)
            named.addWidget(icon_label("layers", palette.accent, 20), 0, Qt.AlignmentFlag.AlignVCenter)
            named.addWidget(self.title)
            named.addStretch(1)
            self.header.addLayout(named, 1)
            self.header.addWidget(self.countdown)
            layout.addLayout(self.header)
            layout.addSpacing(4)
            layout.addWidget(self.value)
            layout.addSpacing(8)
            layout.addWidget(self.bar)
            layout.addSpacing(7)
            layout.addWidget(self.date)

    def set_size(self, width: int) -> None:
        if self.primary:
            sizes = ((68, 25), (58, 21), (46, 18), (40, 16), (34, 15))
            # Fonts differ a lot in width, so measure the longest reading. Every card in a row gets the same size.
            for self.number_px, self.word_px in sizes[0 if width >= 420 else 1 if width >= 300 else 2:]:
                longest = percent_markup(99.9, "{0:g}% remaining", number_px=self.number_px, word_px=self.word_px)
                if markup_width(self.value, longest) <= width:
                    break
            repolish(self.countdown, "compact", width < 300)
            return
        needed = self.title.sizeHint().width() + self.countdown.sizeHint().width() + 48
        stacked = needed > width
        self.header.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
        self.header.setSpacing(2 if stacked else 9)
        self.countdown.setAlignment((Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignRight)
                                    | Qt.AlignmentFlag.AlignVCenter)

    def present(self, window: WindowView | None, *, now: float, stale: bool, show_date: bool) -> None:
        self.setVisible(window is not None)
        if window is None:
            return
        state = window_state(window, now)
        old = stale or state == "passed"
        known = window.remaining is not None
        self.title.setText(short_label(window))
        template = "{0:g}% remaining" if self.primary else "{0:g}% left"
        if known:
            self.value.setText(percent_markup(window.remaining, template, number_px=self.number_px,
                                              word_px=self.word_px, color="#9AA9BA" if old else TOKENS.text))
            plain = percent_text(window.remaining, template)
            exact = tr(template).format(round(window.remaining, 4))
        else:
            self.value.setText(f'<span style="font-size:{self.number_px}px; font-weight:700; '
                               f'color:{TOKENS.text_faint};">—</span>')
            plain = exact = tr("Not checked")
        self.value.setAccessibleName(plain)
        self.value.setToolTip(exact if exact != plain else "")
        when = activity_time(window.reset_at) if window.reset_at is not None else ""
        self.countdown.setText(countdown_text(window, now))
        self.countdown.setVisible(bool(self.countdown.text()))
        self.countdown.setToolTip(when)
        self.date.setText(date_text(window, now))
        self.date.setToolTip(when)
        self.date.setVisible(bool(self.date.text()) and (self.primary or show_date or state == "passed"))
        self.bar.setEnabled(known)
        # The last sliver of an allowance still shows; none at all does not.
        self.bar.setValue(max(1, floor(window.remaining)) if known and window.remaining > 0 else 0)
        self.bar.setProperty("low", known and not old and window.remaining <= LOW_REMAINING)
        self.bar.setProperty("stale", old)
        self.bar.update()
        self.bar.setAccessibleName(short_label(window) + " · " + plain)


class UsageCard(QFrame):
    """One provider's allowance at a glance."""

    action_requested = Signal()
    details_requested = Signal()

    def __init__(self, provider: str, name: str, subtitle: str, icon: str, *, details: bool = True):
        super().__init__()
        palette = PROVIDERS[provider]
        self.setObjectName("usageCard")
        self.setProperty("provider", provider)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        # A details page has the room to spell out every reset date.
        self.show_dates = not details
        self.wide = False
        self.view = ProviderView()
        self._now = 0.0
        #: Every card in the same row, so their readings line up.
        self.row: list[UsageCard] = [self]
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 18, 26, 12)
        root.setSpacing(0)
        header = QHBoxLayout()
        header.setSpacing(16)
        self.header = header
        header.addWidget(icon_label(icon, palette.accent, 46), 0, Qt.AlignmentFlag.AlignVCenter)
        names = QVBoxLayout()
        names.setSpacing(0)
        self.title = named_label("usageCardTitle", name)
        self.subtitle = named_label("usageCardSubtitle", subtitle)
        names.addWidget(self.title)
        names.addWidget(self.subtitle)
        header.addLayout(names, 1)
        self.pill = StatusPill()
        self.pill.hide()
        header.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignTop)
        self._spot = header
        # Every card's heading sits at the same height, with or without a status.
        for part in (self.title, self.subtitle):
            part.setSizePolicy(part.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Fixed)
        root.addLayout(header)
        root.addSpacing(14)

        self.readings = QWidget()
        self.body = QBoxLayout(QBoxLayout.Direction.TopToBottom, self.readings)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(14)
        self.primary = WindowBlock(provider, primary=True)
        self.body.addWidget(self.primary, 1, Qt.AlignmentFlag.AlignTop)
        self.rule = QFrame()
        self.rule.setObjectName("usageRule")
        self.body.addWidget(self.rule)
        self.others = QWidget()
        others = QVBoxLayout(self.others)
        others.setContentsMargins(0, 0, 0, 0)
        others.setSpacing(14)
        self.secondary = [WindowBlock(provider, primary=False) for _ in range(3)]
        for block in self.secondary:
            others.addWidget(block)
        self.body.addWidget(self.others, 1, Qt.AlignmentFlag.AlignTop)
        root.addWidget(self.readings)

        self.empty = QWidget()
        empty = QVBoxLayout(self.empty)
        empty.setContentsMargins(0, 8, 0, 10)
        empty.setSpacing(10)
        self.empty_top = QWidget()
        self.empty_heading = QHBoxLayout(self.empty_top)
        self.empty_heading.setContentsMargins(0, 0, 0, 0)
        self.empty_heading.addStretch(1)
        empty.addWidget(self.empty_top)
        empty.addStretch(1)
        self.empty_title = named_label("usageEmptyTitle", wrap=True)
        self.empty_detail = named_label("usageEmptyDetail", wrap=True)
        self.action = QPushButton()
        self.action.setObjectName("providerAction")
        self.action.setProperty("provider", provider)
        self.action.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action.clicked.connect(self.action_requested)
        empty.addWidget(self.empty_title)
        empty.addWidget(self.empty_detail)
        empty.addSpacing(6)
        empty.addWidget(self.action, 0, Qt.AlignmentFlag.AlignLeft)
        empty.addStretch(1)
        root.addWidget(self.empty, 20)

        root.addSpacing(8)
        self.note = named_label("usageEmptyDetail", wrap=True)
        self.note.setContentsMargins(0, 0, 0, 8)
        root.addWidget(self.note)
        root.addStretch(1)
        self.footer = footer = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.details = QPushButton(tr("View details"))
        self.details.setObjectName("providerLink")
        self.details.setProperty("provider", provider)
        self.details.setIcon(make_icon("chevron_right", palette.accent, 16, gap=-3))
        self.details.setIconSize(QSize(19, 16))
        self.details.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.details.setCursor(Qt.CursorShape.PointingHandCursor)
        self.details.setAccessibleName(name + " · " + tr("View details"))
        self.details.clicked.connect(self.details_requested)
        self.checked = named_label("usageDate")
        footer.addWidget(self.details)
        self.details.setVisible(details)
        footer.addStretch(1)
        footer.addWidget(self.checked)
        root.addLayout(footer)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # Text resizes with the card, so today's large number must not stop
        # the window from getting narrower.
        return QSize(180, super().minimumSizeHint().height())

    def set_wide(self, wide: bool) -> None:
        """Put the windows side by side when one card has a whole row."""
        self.wide = wide
        self.present(self.view, now=self._now)

    def _fit(self) -> None:
        margins = self.layout().contentsMargins()
        outer, count = self.width(), len(self.row)
        if count > 1:
            # Columns can differ by a pixel. Going by the narrowest keeps the cards alike.
            grid = self.parentWidget()
            outer = (grid.width() - (count - 1) * grid.layout().spacing()) // count
        width = outer - margins.left() - margins.right()
        split = self.wide and width >= 520 and not self.others.isHidden()
        self.body.setDirection(QBoxLayout.Direction.LeftToRight if split else QBoxLayout.Direction.TopToBottom)
        self.body.setSpacing(28 if split else 14)
        # Limits, never a fixed width: a width taken from the card would feed back into its minimum.
        self.rule.setMinimumSize(1, 150 if split else 1)
        self.rule.setMaximumSize(1 if split else 16777215, 150 if split else 1)
        block = (width - 57) // 2 if split else width
        for item in (self.primary, *self.secondary):
            item.set_size(block)
        repolish(self.title, "compact", width < 330)
        self._fit_heading(width, block)

    def _title_metrics(self, width: int) -> QFontMetrics:
        self.title.ensurePolished()
        font = QFont(self.title.font())
        font.setPixelSize(20 if width < 330 else 24)
        return QFontMetrics(font)

    def _fit_heading(self, width: int, block: int) -> None:
        """The status sits beside the name while both fit in full, and above the readings when they don’t.

        One crowded name moves every status in the row, so the cards keep matching.
        """
        room = width - 62  # the icon and the space after it
        names = [(card.title.text(), card._title_metrics(width)) for card in self.row]
        details = [(card.subtitle.text(), card.subtitle.fontMetrics()) for card in self.row]
        low = any(card.has_status and max(metrics.horizontalAdvance(text) for text, metrics in pair) + 18
                  + card.pill.sizeHint().width() > room for card, *pair in zip(self.row, names, details))
        spot = self.header if not low else self.empty_heading if self.readings.isHidden() else self.primary.heading
        if spot is not self._spot:
            self._spot.removeWidget(self.pill)
            spot.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignTop if spot is self.header else Qt.AlignmentFlag.AlignVCenter)
            self._spot = spot
        # The same heights with or without a status or a second line, again so the cards match.
        pills = [card.pill.sizeHint() for card in self.row if card.has_status] if low else []
        status = max((pill.height() for pill in pills), default=0)
        self.empty_top.setFixedHeight(status)
        self.empty_top.setVisible(low)
        label = self.primary.title
        beside = block - max((pill.width() for pill in pills), default=0) - 6
        wraps = text_width(label) > beside
        if wraps:
            status = max(status, wrapped_height(label.fontMetrics(), label.text(), beside))
        label.setWordWrap(wraps and spot is self.primary.heading)
        label.setMinimumHeight(status)
        self.primary.heading.setSpacing(6)
        for label, row in ((self.title, names), (self.subtitle, details)):
            wraps = any(metrics.horizontalAdvance(text) + 2 > room for text, metrics in row)
            label.setWordWrap(wraps)
            label.setMinimumHeight(max(wrapped_height(metrics, text, room) if wraps else metrics.height()
                                       for text, metrics in row))
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | (
                Qt.AlignmentFlag.AlignTop if wraps else Qt.AlignmentFlag.AlignVCenter))

    @property
    def has_status(self) -> bool:
        return bool(self._status(self.view)[0])

    def _status(self, view: ProviderView) -> tuple[str, str]:
        if not view.pill and view.stale and any(window_state(w, self._now) != "missing" for w in view.windows):
            return "Older reading", "warning"
        return view.pill, view.tone

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.present(self.view, now=self._now)

    def present(self, view: ProviderView, *, now: float) -> None:
        self.view, self._now = view, now
        windows = [w for w in view.windows if window_state(w, now) != "missing"]
        self.readings.setVisible(bool(windows))
        self.empty.setVisible(not windows)
        pill, tone = self._status(view)
        self.pill.setVisible(bool(pill))
        if pill and (self.pill.text() != tr(pill) or self.pill.property("tone") != tone):
            self.pill.set_status(pill, tone)
        self.others.setVisible(len(windows) > 1)
        self.rule.setVisible(len(windows) > 1)
        self._fit()
        if windows:
            self.primary.present(windows[0], now=now, stale=view.stale, show_date=True)
            for index, block in enumerate(self.secondary, 1):
                block.present(windows[index] if index < len(windows) else None, now=now,
                              stale=view.stale, show_date=self.show_dates)
        self.empty_title.setText(view.empty_title)
        self.empty_detail.setText(view.empty_detail)
        self.empty_detail.setVisible(bool(view.empty_detail))
        self.action.setText(view.action)
        self.action.setVisible(bool(view.action))
        self.action.setEnabled(not view.busy)
        self.note.setText(view.note)
        self.note.setVisible(bool(view.note and windows))
        self.checked.setText(tr("Checked {0}").format(checked_time(view.checked_at, now)) if view.checked_at else "")
        self.checked.setToolTip(activity_time(view.checked_at) if view.checked_at else "")
        # An older reading names its day, which can need a line of its own above the link.
        link = 0 if self.details.isHidden() else self.details.sizeHint().width() + 10
        margins = self.layout().contentsMargins()
        room = self.width() - margins.left() - margins.right()
        stacked = link + text_width(self.checked) > room
        self.checked.setWordWrap(text_width(self.checked) > room)
        self.footer.setDirection(QBoxLayout.Direction.BottomToTop if stacked else QBoxLayout.Direction.LeftToRight)
        self.footer.setSpacing(2 if stacked else 10)
        # Absolute, because the button itself is laid out right to left for its arrow.
        self.footer.setAlignment(self.details, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute)
        keep_height(self)


class UsageStrip(QFrame):
    """A slim, clickable row for something that belongs next to the cards."""

    clicked = Signal()

    def __init__(self, provider: str, title: str, detail: str, icon: str):
        super().__init__()
        self.setObjectName("usageStrip")
        self.setProperty("provider", provider)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(22, 12, 16, 12)
        row.setSpacing(14)
        row.addWidget(icon_label(icon, PROVIDERS[provider].accent, 26), 0, Qt.AlignmentFlag.AlignVCenter)
        self.names = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.names.setSpacing(12)
        self.title = named_label("stripTitle", title)
        self.detail = named_label("stripDetail", detail)
        self.names.addWidget(self.title)
        self.names.addWidget(self.detail)
        self.names.addStretch(1)
        row.addLayout(self.names, 1)
        self.value = named_label("stripValue")
        self.second = named_label("stripDetail")
        self.amounts = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.amounts.addWidget(self.value)
        self.amounts.addWidget(self.second)
        row.addLayout(self.amounts)
        row.addWidget(icon_label("chevron_right", TOKENS.text_soft, 18), 0, Qt.AlignmentFlag.AlignVCenter)

    def present(self, value: str, second: str = "", *, detail: str | None = None) -> None:
        self.value.setText(value)
        self.second.setText(second)
        self.second.setVisible(bool(second))
        if detail is not None:
            self.detail.setText(detail)
        self.setAccessibleName(" · ".join(
            part for part in (self.title.text(), self.detail.text(), value, second) if part))
        self._fit()

    def _fit(self) -> None:
        """One line when it fits, then the names over each other, then the amounts, then wrapped words."""
        value, second = text_width(self.value), text_width(self.second) if self.second.text() else 0
        title, detail = text_width(self.title), text_width(self.detail)
        room = self.width() - 130 - value - (second + 14 if second else 0)
        stacked = title + detail + 12 > room
        tall = stacked and bool(second) and max(title, detail) > room
        if tall:
            room = self.width() - 130 - max(value, second)
        self.names.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
        self.names.setSpacing(1 if stacked else 12)
        self.amounts.setDirection(QBoxLayout.Direction.TopToBottom if tall else QBoxLayout.Direction.LeftToRight)
        self.amounts.setSpacing(1 if tall else 14)
        for label in (self.value, self.second):
            label.setAlignment((Qt.AlignmentFlag.AlignRight if tall else Qt.AlignmentFlag.AlignLeft)
                               | Qt.AlignmentFlag.AlignVCenter)
        self.title.setWordWrap(stacked and title > room)
        self.detail.setWordWrap(stacked and detail > room)
        keep_height(self)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space}:
            self.clicked.emit()
        else:
            super().keyPressEvent(event)


class CardGrid(QWidget):
    """Equal-height cards: three across, or two and a wide third, or stacked."""

    THREE, TWO = 930, 620

    def __init__(self):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(14)
        self.cards: list[QWidget] = []
        self._shape = None

    def set_cards(self, cards: list[QWidget]) -> None:
        if cards == self.cards:
            return
        for card in self.cards:
            if card not in cards:
                self.grid.removeWidget(card)
                card.hide()
        self.cards, self._shape = list(cards), None
        self._arrange()

    def _arrange(self) -> None:
        width, count = self.width(), len(self.cards)
        columns = 1 if width < self.TWO else min(count, 3 if width >= self.THREE else 2)
        if not count or (count, columns) == self._shape:
            return
        self._shape = (count, columns)
        for card in self.cards:
            self.grid.removeWidget(card)
        for column in range(3):
            self.grid.setColumnStretch(column, 1 if column < columns else 0)
        for index, card in enumerate(self.cards):
            row, column = divmod(index, columns)
            if isinstance(card, UsageCard):
                card.row = [other for other in self.cards[row * columns:(row + 1) * columns] if isinstance(other, UsageCard)]
            alone = columns > 1 and index == count - 1 and column == 0
            self.grid.addWidget(card, row, column, 1, columns if alone else 1)
            card.show()
            if isinstance(card, UsageCard):
                card.set_wide(alone or columns == 1)

    def match(self) -> None:
        """Settle the cards against each other once they all have their newest readings."""
        for card in self.cards:
            if isinstance(card, UsageCard):
                card.present(card.view, now=card._now)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()


class ScheduleRow(QFrame):
    """One provider's schedule: what it is doing, what happens next, and the controls."""

    edit_requested = Signal()
    action_requested = Signal()

    def __init__(self, provider: str, name: str, icon: str):
        super().__init__()
        self.setObjectName("scheduleRow")
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(18, 7, 10, 7)
        self.box.setSpacing(12)
        info = QHBoxLayout()
        info.setSpacing(14)
        info.addWidget(icon_label(icon, PROVIDERS[provider].accent, 26), 0, Qt.AlignmentFlag.AlignVCenter)
        self.name = named_label("scheduleRowName", name)
        self.name.setMinimumWidth(72)
        info.addWidget(self.name)
        self.pill = StatusPill()
        # Wide enough for On, Off and Paused, so the rows line up.
        self.pill.setMinimumWidth(66)
        info.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.copy = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.copy.setSpacing(1)
        self.text = named_label("scheduleRowText", wrap=True)
        self.detail = named_label("scheduleRowDetail", wrap=True)
        self.divider = vertical_rule(20)
        self.copy.addWidget(self.text)
        self.copy.addWidget(self.divider, 0, Qt.AlignmentFlag.AlignVCenter)
        self.copy.addWidget(self.detail, 1)
        self.last = named_label("scheduleRowDetail", wrap=True)
        words = QVBoxLayout()
        words.setSpacing(1)
        words.addLayout(self.copy)
        words.addWidget(self.last)
        info.addLayout(words, 1)
        self.box.addLayout(info, 1)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.edit = QPushButton()
        set_button_icon(self.edit, "edit", size=16)
        self.edit.clicked.connect(self.edit_requested)
        self.action = QPushButton()
        self.action.clicked.connect(self.action_requested)
        self.more = QPushButton()
        self.more.setIcon(make_icon("more", TOKENS.text_soft, 18))
        self.more.setIconSize(QSize(18, 18))
        self.more.setAccessibleName(name + " · " + tr("More actions"))
        self.more.setToolTip(tr("More actions"))
        self.menu = QMenu(self.more)
        self.menu.setToolTipsVisible(True)
        self.more.setMenu(self.menu)
        for button in (self.edit, self.action, self.more):
            button.setObjectName("rowAction")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            buttons.addWidget(button)
        self.box.addLayout(buttons)
        self._icon = None

    def present(self, view: ScheduleView) -> None:
        pill, tone = PILLS[view.state]
        if self.pill.text() != tr(pill):
            self.pill.set_status(pill, tone)
        self.text.setText(view.text)
        self.detail.setText(view.detail)
        self.detail.setVisible(bool(view.detail))
        self.last.setText(view.last)
        self.last.setVisible(bool(view.last))
        self.edit.setText(view.edit_label or tr("Edit schedule"))
        self.edit.setEnabled(view.state != "busy")
        self.action.setText(view.action_label)
        self.action.setVisible(bool(view.action_label))
        if view.action_icon != self._icon:
            self._icon = view.action_icon
            set_button_icon(self.action, view.action_icon, size=16)
        self._fit()

    def set_supported(self, supported: bool) -> None:
        self.edit.setVisible(supported)
        self.more.setVisible(supported)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        """One line when it fits, two lines of text when it doesn't, buttons below when narrow."""
        buttons = sum(button.sizeHint().width() + 8 for button in (self.edit, self.action, self.more)
                      if not button.isHidden())
        taken = self.name.sizeHint().width() + self.pill.sizeHint().width() + 150
        # The buttons also go below when they'd leave too little room for the words.
        narrow = self.width() < max(700, taken + buttons + 120)
        self.box.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        copy = [label.fontMetrics().horizontalAdvance(label.text()) for label in (self.text, self.detail)]
        line = sum(copy) + 60 <= self.width() - taken - (0 if narrow else buttons)
        self.copy.setDirection(QBoxLayout.Direction.LeftToRight if line else QBoxLayout.Direction.TopToBottom)
        self.copy.setSpacing(14 if line else 1)
        self.divider.setVisible(line and bool(self.detail.text()))
        self.text.setWordWrap(not line)
        self.detail.setWordWrap(not line)
        # The page can measure itself wider than it is, which would squeeze wrapped words.
        self.box.activate()  # Nested rows otherwise answer with the size of the words they had before.
        hold_height(self, self.heightForWidth(self.width()))


class SchedulePanel(QFrame):
    def __init__(self, title: str = ""):
        super().__init__()
        self.setObjectName("schedulePanel")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(20, 12, 20, 14)
        self.body.setSpacing(8)
        self.header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        named = QHBoxLayout()
        named.setSpacing(12)
        named.addWidget(icon_label("calendar", TOKENS.text_soft, 24), 0, Qt.AlignmentFlag.AlignVCenter)
        self.title = named_label("schedulePanelTitle", title or tr("Schedules"))
        named.addWidget(self.title)
        self.check_line = CheckLine()
        self.check_line.changed.connect(self.arrange)
        named.addWidget(self.check_line)
        named.addStretch(1)
        self.header.addLayout(named)
        self.explainer = named_label("usageDate", tr(
            "Refreshing only reads your usage. A schedule sends one short request, from your included allowance, "
            "to start a window. Each provider keeps its own reset time."), wrap=True)
        self.header.addWidget(self.explainer, 1, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(self.header)
        self.body.addSpacing(2)

    def add(self, row: ScheduleRow) -> None:
        self.body.addWidget(row)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.arrange()

    def arrange(self) -> None:
        # The margins, the icon and the gaps around the title.
        line = 0 if self.check_line.isHidden() else self.check_line.sizeHint().width() + 12
        needed = text_width(self.explainer) + max(220, text_width(self.title) + 100 + line)
        beside = needed <= self.width()
        self.header.setDirection(QBoxLayout.Direction.LeftToRight if beside else QBoxLayout.Direction.TopToBottom)
        self.header.setSpacing(24 if beside else 6)
        self.explainer.setWordWrap(not beside)
        self.explainer.setAlignment((Qt.AlignmentFlag.AlignRight if beside else Qt.AlignmentFlag.AlignLeft)
                                    | Qt.AlignmentFlag.AlignVCenter)

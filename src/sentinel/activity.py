"""A read-only view of UsageLoop's existing start records."""

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from .i18n import format_datetime, tr

from .history import HistoryStateError, SafeHistory, window_seen
from .ui_components import HeaderTile, StatusPill, page_scroll, set_button_icon


# Saved intermediate states are not proof that a worker is still running.
START_OUTCOMES = {
    "reserved": (
        "Not confirmed", "warning",
        "Preparation was recorded, but no completed start was saved.",
    ),
    "launch_attempted": (
        "Not confirmed", "warning",
        "A start was attempted, but its outcome was not saved. UsageLoop will not retry this attempt.",
    ),
    "request_possibly_sent": (
        "Not confirmed", "warning",
        "A request may have reached Codex. No confirmed reset was saved; this attempt will not be retried.",
    ),
    "verified": (
        "Confirmed", "success",
        "Codex confirmed a running five-hour reset clock after this start.",
    ),
    "failed_recoverable": (
        "Not sent", "warning",
        "No start request was sent. The normal schedule can check again when it is safe.",
    ),
    "failed_guarded": (
        "Not confirmed", "warning",
        "The start could not be confirmed. UsageLoop will not retry this attempt because a request may have been sent.",
    ),
}


# A window running after the send is shown as seen, not as UsageLoop's start:
# Codex's readings can't always tell this request from another client's.
WINDOW_SEEN = (
    "Seen", "info",
    "A five-hour window was running after this request, but UsageLoop couldn’t confirm which request started it. This attempt won’t be retried.",
)


def start_outcome(attempt) -> tuple[str, str, str]:
    """Pill, tone and translated detail for one saved Codex start."""
    status, tone, detail = WINDOW_SEEN if window_seen(attempt) else START_OUTCOMES[attempt.state]
    detail = tr(detail)
    reset = attempt.window_reset_at
    if reset is not None and attempt.state in {"verified", "failed_guarded"} and attempt.observed_state == "ANCHORED":
        detail += " · " + tr("Resets at {0}").format(_reset_time(reset, attempt.updated_at))
    return status, tone, detail


def _reset_time(reset: float, at: float) -> str:
    try:
        when, then = datetime.fromtimestamp(reset), datetime.fromtimestamp(at)
    except (OSError, OverflowError, ValueError):
        return tr("Time unavailable")
    return format_datetime(when, "%I:%M %p" if when.date() == then.date() else "%a, %b %d at %I:%M %p")


def activity_time(timestamp: float) -> str:
    """Absolute local dates remain understandable across restart and midnight."""
    try:
        return format_datetime(datetime.fromtimestamp(timestamp), "%a, %b %d, %Y at %I:%M %p")
    except (OSError, OverflowError, ValueError):
        return tr("Time unavailable")


class RecentStartsDialog(QDialog):
    def __init__(self, history: SafeHistory | None, parent=None):
        super().__init__(parent)
        self.history = history
        self.setWindowTitle(tr("Recent starts · UsageLoop"))
        self.setObjectName("appRoot")
        self.resize(660, 640)
        self.setMinimumSize(460, 360)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(12)
        heading = QHBoxLayout()
        heading.setSpacing(16)
        heading.addWidget(HeaderTile("history"), 0, Qt.AlignmentFlag.AlignVCenter)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel(tr("Did my window start?"))
        title.setObjectName("dialogTitle")
        titles.addWidget(title)
        intro = QLabel(tr("Your latest 10 start attempts, newest first. All times are local to this PC."))
        intro.setWordWrap(True)
        intro.setProperty("muted", True)
        titles.addWidget(intro)
        heading.addLayout(titles, 1)
        root.addLayout(heading)
        root.addSpacing(8)
        self.scroll = page_scroll()
        root.addWidget(self.scroll, 1)
        note = QLabel(
            tr("Only UsageLoop start attempts appear here. Syncs, pauses, and time with the app closed "
            "or the PC asleep are not recorded as starts. A confirmed start is not a guarantee of remaining quota.")
        )
        note.setWordWrap(True)
        note.setProperty("muted", True)
        root.addWidget(note)
        rule = QFrame()
        rule.setObjectName("footerRule")
        rule.setFixedHeight(1)
        root.addSpacing(4)
        root.addWidget(rule)
        root.addSpacing(4)
        actions = QHBoxLayout()
        refresh = QPushButton(tr("Refresh history"))
        refresh.setObjectName("secondaryButton")
        set_button_icon(refresh, "refresh")
        refresh.setToolTip(tr("Reread local history only. Makes no Codex requests."))
        refresh.clicked.connect(self.refresh)
        actions.addWidget(refresh)
        actions.addStretch()
        close = QPushButton(tr("Close"))
        close.setObjectName("secondaryButton")
        close.setMinimumWidth(96)
        close.clicked.connect(self.close)
        actions.addWidget(close)
        root.addLayout(actions)
        self.refresh()

    def refresh(self) -> None:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 10, 0)
        layout.setSpacing(10)
        try:
            attempts = self.history.trigger_attempts() if self.history is not None else []
            message = tr("No starts recorded yet. Starts made by UsageLoop will appear here after you use it.")
        except (OSError, HistoryStateError):
            attempts = []
            message = tr("History unavailable. UsageLoop could not read its saved records safely. Nothing has been changed.")
        if not attempts:
            label = QLabel(tr(message))
            label.setWordWrap(True)
            layout.addWidget(label)
        for attempt in reversed(attempts[-10:]):
            card = QFrame()
            card.setObjectName("resetCard")
            body = QVBoxLayout(card)
            body.setContentsMargins(20, 16, 20, 16)
            body.setSpacing(6)
            header = QHBoxLayout()
            name = QLabel(tr("Automatic start" if attempt.mode == "rollover" else "Manual first start"))
            name.setObjectName("sectionTitle")
            name.setWordWrap(True)
            header.addWidget(name)
            header.addStretch()
            status, tone, detail = start_outcome(attempt)
            pill = StatusPill()
            pill.set_status(status, tone)
            header.addWidget(pill)
            body.addLayout(header)
            for text in (activity_time(attempt.created_at), detail):
                label = QLabel(tr(text))
                label.setWordWrap(True)
                body.addWidget(label)
            selection = QLabel(
                tr('Model: {0} · Reasoning: {1}').format(attempt.model or tr('Not recorded'), attempt.reasoning_effort or tr('Not recorded'))
            )
            selection.setWordWrap(True)
            selection.setProperty("muted", True)
            body.addWidget(selection)
            if attempt.updated_at != attempt.created_at:
                updated = QLabel(tr('Last recorded: {0}').format(activity_time(attempt.updated_at)))
                updated.setWordWrap(True)
                updated.setProperty("muted", True)
                body.addWidget(updated)
            layout.addWidget(card)
        layout.addStretch()
        self.scroll.setWidget(content)

"""Every provider's recorded starts in one place. Reads local files only."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from .activity import START_OUTCOMES, activity_time
from .i18n import tr
from .agy_controls import skipped_text
from .provider_view import checked_time, named_label
from .ui_components import StatusPill, icon_label
from .ui_theme import PROVIDERS


MAX_ROWS = 40
ICONS = {"codex": "codex", "agy": "gemini", "claude": "claude"}
NAMES = {"codex": "Codex", "agy": "Gemini", "claude": "Claude"}


@dataclass(frozen=True)
class StartRow:
    at: float
    provider: str
    title: str
    detail: str
    pill: str
    tone: str


def codex_rows(history) -> list[StartRow]:
    if history is None:
        return []
    rows = []
    for attempt in history.trigger_attempts():
        status, tone, detail = START_OUTCOMES[attempt.state]
        rows.append(StartRow(attempt.created_at, "codex",
                             tr("Automatic start" if attempt.mode == "rollover" else "Manual first start"),
                             tr(detail), status, tone))
    return rows


def provider_rows(provider: str, events) -> list[StartRow]:
    """Rows for a provider whose history also records windows it did not start."""
    name = NAMES[provider]
    titles = {
        "manual": tr("Manual start"), "scheduled": tr("Scheduled start"), "bootstrap": tr("Manual start"),
        "rollover": tr("Start after a reset"),
    }
    seen = {
        "agy_provider_continued": (tr("Google renewed the window"), tr("No request was needed.")),
        "agy_clock_recovered": (tr("Reset time confirmed again"), tr("No request was sent.")),
        "agy_observed_activity": (tr("Window already running"), tr("{0} was used outside UsageLoop.").format(name)),
        "observed": (tr("Window already running"), tr("{0} was used outside UsageLoop.").format(name)),
        "agy_hold_released": (tr("Starts back on"),
                              tr("Any window from the unclear start was over, and a new check showed it was safe to continue.")),
    }
    outcomes = {
        "verified": ("Confirmed", "success", tr("{0} showed a running five-hour window after this start.").format(name)),
        "failed_recoverable": ("Not sent", "neutral", tr("No start request was sent. The normal schedule can check again when it is safe.")),
    }
    unclear = ("Not confirmed", "warning",
               tr("The request may have been received, so UsageLoop won’t repeat it."))
    rows = []
    for at, kind, state, *known in events:
        reset, version = (*known, None, "")[:2]
        if kind in seen:
            rows.append(StartRow(at, provider, *seen[kind], "Seen", "info"))
        elif kind == "skipped":
            rows.append(StartRow(at, provider, titles["scheduled"], skipped_text(state, version), "Skipped", "neutral"))
        else:
            pill, tone, detail = outcomes.get(state, unclear)
            if state == "verified" and reset:
                detail += " · " + tr("Window confirmed until {0}").format(checked_time(reset, at))
            rows.append(StartRow(at, provider, titles.get(kind, tr("Manual start")), detail, pill, tone))
    return rows


class StartHistory(QFrame):
    """A filterable list. Each provider's file is read on its own, so one bad file hides only its rows."""

    def __init__(self, sources: dict[str, Callable[[], list[StartRow]]], errors: tuple):
        super().__init__()
        self.setObjectName("schedulePanel")
        self.sources = sources
        self.errors = errors
        self.enabled = {"codex"}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(named_label("schedulePanelTitle", tr("Window starts")), 1)
        self.group = QButtonGroup(self)
        self.filters = {}
        for key in ("all", *sources):
            button = QPushButton(tr("All") if key == "all" else NAMES[key])
            button.setObjectName("filterButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.clicked.connect(self.refresh)
            self.group.addButton(button)
            self.filters[key] = button
            header.addWidget(button)
        self.filters["all"].setChecked(True)
        layout.addLayout(header)
        layout.addWidget(named_label("usageDate", tr(
            "Starts UsageLoop made, and windows it saw already running. Newest first. Times are local to this PC."), wrap=True))
        self.content = QWidget()
        self.list = QVBoxLayout(self.content)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(8)
        layout.addWidget(self.content)

    def set_enabled(self, providers: set[str]) -> None:
        """Filters appear once there is more than one provider to tell apart."""
        self.enabled = providers = providers & set(self.sources)
        for key, button in self.filters.items():
            button.setVisible(len(providers) > 1 and (key == "all" or key in providers))
        if not any(button.isChecked() and not button.isHidden() for button in self.filters.values()):
            self.filters["all"].setChecked(True)

    def select(self, provider: str) -> None:
        self.filters[provider if provider in self.enabled and len(self.enabled) > 1 else "all"].setChecked(True)
        self.refresh()

    def rows(self) -> tuple[list[StartRow], list[str]]:
        chosen = next(key for key, button in self.filters.items() if button.isChecked())
        rows, unreadable = [], []
        for key, source in self.sources.items():
            if key not in self.enabled or chosen not in ("all", key):
                continue
            try:
                rows.extend(source())
            except self.errors:
                unreadable.append(NAMES[key])
        return sorted(rows, key=lambda row: row.at, reverse=True)[:MAX_ROWS], unreadable

    def refresh(self, _checked: bool = False) -> None:
        while self.list.count():
            widget = self.list.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        rows, unreadable = self.rows()
        for name in unreadable:
            self.list.addWidget(named_label("scheduleRowText", tr(
                "{0} history couldn’t be read. Nothing has been changed.").format(name), wrap=True))
        if not rows and not unreadable:
            self.list.addWidget(named_label("scheduleRowText", tr(
                "No starts yet. When a schedule or a manual start runs, you’ll see here whether it worked."), wrap=True))
        for row in rows:
            self.list.addWidget(self._row(row))

    @staticmethod
    def _row(row: StartRow) -> QFrame:
        frame = QFrame()
        frame.setObjectName("scheduleRow")
        line = QHBoxLayout(frame)
        line.setContentsMargins(18, 10, 16, 10)
        line.setSpacing(14)
        line.addWidget(icon_label(ICONS[row.provider], PROVIDERS[row.provider].accent, 24), 0, Qt.AlignmentFlag.AlignVCenter)
        copy = QVBoxLayout()
        copy.setSpacing(1)
        copy.addWidget(named_label("scheduleRowName", NAMES[row.provider] + " · " + row.title, wrap=True))
        copy.addWidget(named_label("scheduleRowText", activity_time(row.at)))
        copy.addWidget(named_label("usageDate", row.detail, wrap=True))
        line.addLayout(copy, 1)
        pill = StatusPill()
        pill.set_status(row.pill, row.tone)
        line.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        return frame

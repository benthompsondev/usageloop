"""What uses the shared allowance, and a way to measure it for yourself."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .allowance_history import used_between
from .i18n import tr
from .monitoring import MonitoringSnapshot
from .ui_components import HeaderTile, card_header, icon_label, set_button_icon
from .ui_theme import TOKENS
from .usage_snapshot import _clock, _scroll_page, _wrap, window_label


OPENAI_EXPLANATION = "https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-shared-usage-limits"
OPENAI_USAGE_PAGE = "https://chatgpt.com/settings/usage"


def _point(icon: str, color: str, text: str) -> QWidget:
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)
    layout.addWidget(icon_label(icon, color, 17), 0, Qt.AlignmentFlag.AlignTop)
    layout.addWidget(_wrap(tr(text)), 1)
    return row


def _card(title: str, icon: str) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("allowanceCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(22, 16, 22, 18)
    layout.setSpacing(9)
    header, _ = card_header(tr(title), icon, icon_size=18)
    layout.addLayout(header)
    layout.addSpacing(2)
    return card, layout


class AllowanceGuide(QDialog):
    """Measuring compares two ordinary usage checks. It never sends a message."""

    check_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.before: MonitoringSnapshot | None = None
        self.waiting = ""  # "", "start" or "finish"
        self.setWindowTitle(tr("What uses your allowance"))
        self.setObjectName("appRoot")
        self.resize(640, 720)
        self.setMinimumSize(460, 420)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(0)
        header = QHBoxLayout()
        header.setSpacing(16)
        header.addWidget(HeaderTile("layers"), 0, Qt.AlignmentFlag.AlignVCenter)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        title = QLabel(tr("What uses your allowance"))
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        heading.addWidget(title)
        heading.addWidget(_wrap(tr("ChatGPT and Codex share one allowance on Plus, Pro and Business."), muted=True))
        header.addLayout(heading, 1)
        root.addLayout(header)
        root.addSpacing(18)

        page, layout = _scroll_page()
        counts, body = _card("Counts toward it", "flame")
        for text in ("Higher reasoning levels and advanced models in ChatGPT",
                     "ChatGPT Voice",
                     "Images you make",
                     "Everything you do in Codex"):
            body.addWidget(_point("check", TOKENS.accent, text))
        layout.addWidget(counts)
        free, body = _card("Doesn’t count", "check_circle")
        body.addWidget(_point("check", TOKENS.accent,
                              "Text chats on Instant. You can keep using it even with nothing left."))
        body.addWidget(_point("info", TOKENS.warning,
                              "ChatGPT can move from Instant to higher reasoning on its own, and that does count. "
                              "To stop it, turn off Higher Intelligence in ChatGPT under Settings → General."))
        layout.addWidget(free)

        measure, body = _card("Measure it yourself", "trend_up")
        self.measure_text = _wrap()
        body.addWidget(self.measure_text)
        self.measure_result = _wrap()
        self.measure_result.setObjectName("resetExpiry")
        body.addWidget(self.measure_result)
        self.measure_note = _wrap(muted=True)
        body.addWidget(self.measure_note)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.measure_button = QPushButton()
        self.measure_button.setObjectName("primaryButton")
        self.measure_button.clicked.connect(self._measure)
        self.restart_button = QPushButton(tr("Start over"))
        self.restart_button.setObjectName("secondaryButton")
        self.restart_button.clicked.connect(self.reset)
        buttons.addWidget(self.measure_button)
        buttons.addWidget(self.restart_button)
        buttons.addStretch()
        body.addLayout(buttons)
        layout.addWidget(measure)
        layout.addWidget(_wrap(tr(
            "Based on OpenAI’s help pages in December 2026, and OpenAI can change this. Shared usage was still "
            "reaching some Plus accounts then, so ChatGPT and Codex may be counted separately on yours."), muted=True))
        layout.addStretch()
        root.addWidget(page, 1)
        root.addSpacing(14)
        rule = QFrame()
        rule.setObjectName("footerRule")
        rule.setFixedHeight(1)
        root.addWidget(rule)
        root.addSpacing(14)
        footer = QHBoxLayout()
        footer.setSpacing(10)
        for text, url in (("OpenAI’s explanation", OPENAI_EXPLANATION), ("Your usage on ChatGPT", OPENAI_USAGE_PAGE)):
            link = QPushButton(tr(text))
            link.setObjectName("secondaryButton")
            set_button_icon(link, "external", size=16)
            link.clicked.connect(lambda _checked=False, target=url: QDesktopServices.openUrl(QUrl(target)))
            footer.addWidget(link)
        footer.addStretch()
        close = QPushButton(tr("Close"))
        close.setObjectName("secondaryButton")
        close.clicked.connect(self.close)
        footer.addWidget(close)
        root.addLayout(footer)
        self.reset()

    def reset(self) -> None:
        self.before, self.waiting = None, ""
        self.measure_result.hide()
        self.measure_note.hide()
        self.restart_button.hide()
        self.measure_text.setText(tr(
            "Check your allowance, do one thing in ChatGPT or Codex, then check again to see the difference."))
        self._button("Start measuring")

    def _button(self, text: str, *, enabled: bool = True) -> None:
        self.measure_button.setText(tr(text))
        self.measure_button.setEnabled(enabled)

    def _measure(self) -> None:
        self.waiting = "finish" if self.before is not None else "start"
        self._button("Checking…", enabled=False)
        self.check_requested.emit()

    def check_failed(self) -> None:
        if self.waiting:
            self.waiting = ""
            self.measure_note.setText(tr("Couldn’t check your usage just now. Try again in a moment."))
            self.measure_note.show()
            self._button("Check the difference" if self.before is not None else "Start measuring")

    def take(self, snapshot: MonitoringSnapshot) -> None:
        """Use a check only when the person asked this dialog for one."""
        waiting, self.waiting = self.waiting, ""
        if waiting == "start":
            self.before = snapshot
            self.measure_text.setText(tr(
                "Started at {0}. Now do one thing in ChatGPT or Codex, wait for it to finish, then come back.")
                .format(_clock(snapshot.quota.observed_at, exact=True)))
            self.measure_result.hide()
            self.measure_note.hide()
            self.restart_button.show()
            self._button("Check the difference")
        elif waiting == "finish":
            changes = used_between(self.before, snapshot)
            self.measure_result.setText("\n".join(
                difference_copy(window, change) for window, change in changes.items())
                or tr("Your plan didn’t report an allowance to compare."))
            self.measure_result.show()
            moved = any(change and change[0] != change[1] for change in changes.values())
            self.measure_note.setText(tr(
                "This covers everything on your account since you started, on any device. Percentages are whole "
                "numbers, so it can be off by one.") if moved else tr(
                "A small request can use less than 1%, and the total can update late. Check again in a few minutes."))
            self.measure_note.show()
            self._button("Check again")


def difference_copy(window: str, change: tuple[int, int] | None) -> str:
    if change is None:
        return tr("{0}: it reset or the account changed, so there’s nothing to compare.").format(window_label(window))
    before, after = change
    if before == after:
        return tr("{0}: no change showing yet.").format(window_label(window))
    return tr("{0}: {1}% used, from {2}% to {3}% remaining.").format(
        window_label(window), after - before, 100 - before, 100 - after)

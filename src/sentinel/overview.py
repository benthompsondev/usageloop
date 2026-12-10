"""Provider cards and the shared five-hour overview."""

from datetime import datetime
from html import escape

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .app_state import ProviderViewState
from .i18n import tr
from .quota import QuotaWindow
from .ui_components import MeterBar, StatusPill, ToggleSwitch, card_header, icon_label
from .usage_snapshot import UsageCards, _time_left


CODEX_GREEN = "#35D68B"
AGY_CYAN = "#32CADE"
WINDOW_SECONDS = 5 * 60 * 60


def verified_boundary(state: ProviderViewState, now: float) -> int | None:
    if (state.installed and state.last_verified_at is not None
            and state.reset_at is not None and state.reset_at > now):
        return state.reset_at
    return None


def window_fraction(boundary: int, now: float) -> float:
    return min(1.0, max(0.0, (boundary - now) / WINDOW_SECONDS))


class WindowRing(QWidget):
    def __init__(self, color: str):
        super().__init__()
        self.color = color
        self.fraction = 0.0
        self.setFixedSize(42, 42)
        self.setToolTip(tr("Time remaining in the verified five-hour window"))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        track = QColor(self.color)
        track.setAlpha(52)
        painter.setPen(QPen(track, 5))
        painter.drawEllipse(area)
        if self.fraction > 0:
            pen = QPen(QColor(self.color), 5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(area, 90 * 16, -round(360 * 16 * self.fraction))


class CombinedWindow(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("combinedWindow")
        body = QVBoxLayout(self)
        body.setContentsMargins(18, 13, 18, 14)
        body.setSpacing(9)
        self.label = QLabel()
        self.label.setObjectName("combinedLabel")
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setWordWrap(True)
        body.addWidget(self.label)
        self.bar = MeterBar(8, colors=(CODEX_GREEN, AGY_CYAN))
        self.bar.setToolTip(tr("Tracks the earliest verified reset across the available providers."))
        body.addWidget(self.bar)

    def present(self, states: dict[str, ProviderViewState], *, now: float) -> None:
        windows = [(boundary, state.display_name) for state in states.values()
                   if (boundary := verified_boundary(state, now)) is not None]
        if windows:
            boundary = min(time for time, _ in windows)
            providers = " / ".join(name for time, name in windows if time == boundary)
            title = tr("Combined 5-hour window · {0}").format(
                tr("Reset in {0}").format(_time_left(boundary - now))
            )
            timestamp = datetime.fromtimestamp(boundary).strftime("%Y-%m-%d %H:%M")
            detail = f"{timestamp} · {providers} · {tr('From schedule check')}"
            self.label.setText(f'{escape(title)} &nbsp; <span style="color:#8FA6B8">{escape(detail)}</span>')
            description = f"{title} · {detail}"
            self.bar.setValue(round(window_fraction(boundary, now) * 100))
        else:
            description = tr("Combined 5-hour window · No verified reset yet")
            self.label.setText(escape(description))
            self.bar.setValue(0)
        self.bar.setEnabled(bool(windows))
        self.label.setAccessibleName(description)
        self.bar.setAccessibleName(description)


class DualUsageCard(QFrame):
    def __init__(self, provider_id: str):
        super().__init__()
        self.setObjectName("dualUsageCard")
        self.setProperty("provider", provider_id)
        is_agy = provider_id == "agy"
        color = AGY_CYAN if is_agy else CODEX_GREEN
        name = "Antigravity (AGY)" if is_agy else "Codex"
        body = QVBoxLayout(self)
        body.setContentsMargins(16, 15, 16, 14)
        body.setSpacing(11)
        title = QLabel(tr("{0} windows and usage").format(name))
        title.setWordWrap(True)
        header, _ = card_header(title, "antigravity" if is_agy else "terminal",
                                object_name="dualCardTitle", icon_color=color, icon_size=23)
        body.addLayout(header)
        self.status = StatusPill()
        body.addWidget(self.status, 0, Qt.AlignmentFlag.AlignLeft)

        self.usage = UsageCards(compact=True, limit_id="agy-gemini" if is_agy else "codex", accent=color)
        self.ring = WindowRing(color)
        self.usage.countdown_row.addWidget(self.ring)
        weekly, _, weekly_bar, reset = self.usage.metrics["weekly"]
        weekly_bar.colors = (color, color)
        detect_row = QHBoxLayout()
        weekly.layout().removeWidget(reset)
        detect_row.addWidget(reset, 1)
        self.detect_button = QPushButton(tr("Check usage"))
        self.detect_button.setObjectName("detectUsage")
        detect_row.addWidget(self.detect_button)
        weekly.layout().addLayout(detect_row)
        body.addWidget(self.usage.allowance)
        body.addWidget(self.usage.banked)
        body.addStretch(1)

        footer = QHBoxLayout()
        footer.addWidget(icon_label("bolt", color, 18))
        footer.addWidget(QLabel(tr("Automatic starts")), 1)
        self.automation_toggle = ToggleSwitch(accent=color)
        self.automation_toggle.setAccessibleName(tr("{0} automatic starts").format(name))
        footer.addWidget(self.automation_toggle)
        body.addLayout(footer)

    def present(self, state, operational, snapshot, *, now: float, interval: int,
                busy: bool, failed: bool) -> None:
        boundary = verified_boundary(state, now)
        self.ring.fraction = window_fraction(boundary, now) if boundary else 0
        self.ring.update()
        self.status.set_status(
            tr("Usage refresh failed") if failed else operational.card_status,
            "warning" if failed else operational.tone,
        )
        self.status.setToolTip(operational.card_detail)
        self.detect_button.setEnabled(state.installed and state.runtime_identity is not None and not busy)
        weekly = None
        if state.installed and state.weekly_used_percent is not None:
            weekly = QuotaWindow(
                self.usage.limit_id, "secondary", state.weekly_used_percent, 10080, state.weekly_reset_at, None,
            )
        self.usage.present(snapshot, now=now, interval=interval, verified_reset_at=boundary,
                           synced_weekly=weekly)

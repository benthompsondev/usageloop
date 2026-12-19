"""The dashboard for two or more providers, and each optional provider's details."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import QLocale, QTime, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QBoxLayout, QVBoxLayout, QWidget

from .app_state import AppSettings, ProviderViewState
from .i18n import tr, ui_locale
from .monitoring import MonitoringSnapshot
from .presentation import OperationalPresentation
from .provider_view import (
    CardGrid, ProviderView, SchedulePanel, ScheduleRow, ScheduleView, UsageCard, UsageStrip, WindowView,
    countdown_text, named_label, percent_text, short_label, window_state,
)
from .schedule import DAILY, WEEKLY, schedule_summary
from .ui_components import _schedule_time
from .usage_snapshot import _time_left, next_reported_reset


def codex_view(snapshot: MonitoringSnapshot | None, *, now: float, interval: int, installed: bool,
               reading: bool, failed: bool) -> ProviderView:
    """The same card contract every provider uses, filled from Codex's own reading."""
    pill, tone = ("Checking…", "info") if reading else ("", "neutral")
    if snapshot is not None:
        windows = tuple(
            WindowView(name, 100 - window.used_percent, window.resets_at)
            for name in ("five_hour", "weekly", "monthly") if (window := snapshot.window(name)) is not None)
        if windows:
            return ProviderView(
                windows, checked_at=snapshot.quota.observed_at, stale=not snapshot.is_fresh(now, interval),
                pill=pill, tone=tone, busy=reading,
                note=tr("The last refresh didn’t work. {0}").format(
                    tr("Try again, or check that ChatGPT or Codex is signed in.")) if failed and not reading else "")
    if not installed:
        return ProviderView(
            empty_title=tr("Connect ChatGPT to see your usage"),
            empty_detail=tr("UsageLoop reads your allowance through the ChatGPT desktop app or Codex on this PC."),
            action=tr("Check connection"), pill="Setup needed", tone="warning")
    if reading:
        return ProviderView(pill=pill, tone=tone, busy=True, empty_title=tr("Checking Codex…"))
    if failed:
        return ProviderView(empty_title=tr("Couldn’t refresh usage."),
                            empty_detail=tr("Try again, or check that ChatGPT or Codex is signed in."),
                            action=tr("Check connection"), pill="Setup needed", tone="warning")
    return ProviderView(empty_title=tr("See how much you have left"),
                        empty_detail=tr("Refresh reads your ChatGPT & Codex allowance. It doesn’t send a message. Scheduling is optional."),
                        action=tr("Check now"))


def codex_schedule(settings: AppSettings, state: ProviderViewState | None, operational: OperationalPresentation,
                   *, now: float, busy: bool, weekly_only: bool = False) -> ScheduleView:
    """Codex's schedule in the same one-row form as the others."""
    if settings.schedule_mode == DAILY:
        clock = ui_locale().toString(QTime(settings.daily_start_hour, settings.daily_start_minute),
                                     QLocale.FormatType.ShortFormat)
        mode = tr("Once each day at {0}").format(clock)
    elif settings.schedule_mode == WEEKLY:
        mode = tr("Weekly routine")
    else:
        mode = tr("Starts again after every reset")
    if busy:
        return ScheduleView("busy", operational.banner_title if operational.kind == "checking" else tr("Checking Codex…"))
    if not settings.automation_enabled:
        if operational.tone == "warning":
            return ScheduleView("attention", operational.banner_title, "", edit_label=tr("Set up schedule"))
        return ScheduleView("off", tr("No automatic starts. UsageLoop only reads your usage."), edit_label=tr("Set up schedule"))
    if settings.pause_active(now):
        return ScheduleView("paused", mode,
                            tr("Resumes: {0}").format(_schedule_time(settings.automation_paused_until, now=now)),
                            action_label=tr("Resume"), action_icon="play")
    stop = tr("Pause") if settings.tomorrow_first_start(now) is not None else tr("Turn off")
    if operational.tone == "warning":
        return ScheduleView("attention", operational.banner_title, operational.next_action, action_label=stop)
    detail = (tr("No five-hour limit right now, so there is nothing to start.") if weekly_only
              else operational.next_action)
    if not weekly_only and state is not None and state.reset_at is not None and operational.kind != "active_window_guarded":
        summary = schedule_summary(
            settings.schedule_mode, boundary_reset_at=state.reset_at, now=now, hour=settings.daily_start_hour,
            minute=settings.daily_start_minute, weekly_times=settings.weekly_start_times)
        if summary.next_action_at is not None and summary.next_action_at > now:
            detail = tr("Next start: {0}").format(_schedule_time(summary.next_action_at, now=now))
    return ScheduleView("on", mode, detail, action_label=stop)


def headline(view: ProviderView, now: float) -> tuple[str, str]:
    """The first window as a strip shows it: amount, then countdown."""
    window = view.windows[0] if view.windows else None
    if window is None or window.remaining is None or window_state(window, now) == "passed":
        return tr("Checking…") if view.busy else tr("Not checked"), ""
    return percent_text(window.remaining, "{0:g}% remaining"), countdown_text(window, now)


class Overview(QWidget):
    """Every enabled provider side by side, then what each schedule does next."""

    details_requested = Signal(str)
    action_requested = Signal(str)
    resets_requested = Signal()

    def __init__(self, codex_row: ScheduleRow, agy_row: ScheduleRow, claude_row: ScheduleRow | None):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.grid = CardGrid()
        self.cards = {
            "codex": UsageCard("codex", tr("ChatGPT & Codex"), tr("Shared allowance"), "codex"),
            "agy": UsageCard("agy", "Antigravity", "Gemini", "layers"),
            "claude": UsageCard("claude", "Claude", tr("Direct subscription"), "claude"),
        }
        for key, card in self.cards.items():
            card.details_requested.connect(lambda key=key: self.details_requested.emit(key))
            card.action_requested.connect(lambda key=key: self.action_requested.emit(key))
        layout.addWidget(self.grid)
        self.strips = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.strips.setSpacing(14)
        self.resets = UsageStrip("codex", tr("Banked resets"), "", "history")
        self.resets.clicked.connect(self.resets_requested)
        self.partner = UsageStrip("partner", tr("Antigravity partner models"), tr("Claude & GPT via Google"), "partner")
        self.partner.clicked.connect(lambda: self.details_requested.emit("agy"))
        self.strips.addWidget(self.partner, 3)
        self.strips.addWidget(self.resets, 2)
        layout.addLayout(self.strips)
        self.schedules = SchedulePanel()
        self.rows = {"codex": codex_row, "agy": agy_row, **({"claude": claude_row} if claude_row else {})}
        for row in self.rows.values():
            self.schedules.add(row)
        layout.addWidget(self.schedules)
        layout.addStretch(1)

    def present(self, views: dict[str, ProviderView], *, now: float, partner: ProviderView | None,
                snapshot: MonitoringSnapshot | None, plans: dict[str, str]) -> None:
        self.grid.set_cards([self.cards[key] for key in self.cards if key in views])
        for key, view in views.items():
            # Extra limits, such as one model's own week, belong in the details.
            base = {"codex": tr("Shared allowance"), "agy": "Gemini", "claude": tr("Direct subscription")}[key]
            self.cards[key].subtitle.setText(" · ".join(part for part in (base, plans.get(key, "")) if part))
            self.cards[key].present(replace(view, windows=view.windows[:2]), now=now)
        self.grid.match()
        for key, row in self.rows.items():
            row.setVisible(key in views)
        self.partner.setVisible(partner is not None and bool(partner.windows))
        if partner is not None and partner.windows:
            amount, countdown = headline(partner, now)
            second = partner.windows[1] if len(partner.windows) > 1 else None
            beside = (short_label(second) + " " + percent_text(second.remaining)
                      if second is not None and second.remaining is not None else "")
            # With nothing left, when it comes back matters more than the week.
            self.partner.present(amount, countdown if partner.windows[0].remaining == 0 else beside,
                                 detail=tr("Claude & GPT via Google") + (" · " + tr("Older reading") if partner.stale else ""))
        count = snapshot.quota.reset_credit_count if snapshot is not None else None
        self.resets.setVisible(bool(count))
        if count:
            upcoming = next_reported_reset(snapshot, now=now)
            self.resets.present(ui_locale().toString(count), detail=(
                tr("Next expires in {0}").format(_time_left(upcoming.expires_at - now)) if upcoming is not None else ""))
        self._fit()

    def _fit(self) -> None:
        wide = self.width() >= 1240
        self.strips.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit()


class ProviderDetails(QWidget):
    """One optional provider in full: every limit, its schedule, and what it is not."""

    details_requested = Signal(str)
    action_requested = Signal(str)

    def __init__(self, key: str, cards: list[UsageCard], row: ScheduleRow | None, neighbour: UsageStrip):
        super().__init__()
        self.key = key
        self.cards = cards
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.codex = UsageStrip("codex", tr("ChatGPT & Codex"), tr("Shared allowance"), "codex")
        self.codex.clicked.connect(lambda: self.details_requested.emit("codex"))
        layout.addWidget(self.codex)
        self.grid = CardGrid()
        self.grid.set_cards(cards)
        for card in cards:
            card.action_requested.connect(lambda: self.action_requested.emit(key))
        layout.addWidget(self.grid)
        if row is not None:
            panel = SchedulePanel(tr("Schedule"))
            panel.add(row)
            layout.addWidget(panel)
        self.neighbour = neighbour
        layout.addWidget(neighbour)
        self.about = named_label("usageDate", wrap=True)
        layout.addWidget(self.about)
        layout.addStretch(1)

    def present(self, views: list[ProviderView], codex: ProviderView, *, now: float) -> None:
        for card, view in zip(self.cards, views):
            card.present(view, now=now)
        self.grid.match()
        self.codex.present(*headline(codex, now))


class CodexRow:
    """Codex keeps its own engine. This gives it the same row and menu as the others."""

    def __init__(self, window):
        self.row = ScheduleRow("codex", "Codex", "codex")
        self.window = window
        self.row.edit_requested.connect(window.edit_codex_schedule)
        self.row.action_requested.connect(self._act)
        self.sync = self._add(tr("Check for a running window"), lambda: window.start_usage_sync("codex"),
                              tr("Reads your limits. Sends nothing and uses no allowance."))
        self.start = self._add(tr("Start a window now…"), lambda: window.start_bootstrap("codex"),
                               tr("Sends one short request from your included allowance."))
        self.row.menu.addSeparator()
        self.recent = self._add(tr("Start history"), lambda: window.show_start_history("codex"))
        self.recheck = self._add(tr("Recheck Codex compatibility"), window.recheck_compatibility)
        self.turn_off = self._add(tr("Turn off schedule"), lambda: window.automation_toggle.setChecked(False))

    def _add(self, text: str, slot, tip: str = "") -> QAction:
        action = self.row.menu.addAction(text)
        action.triggered.connect(lambda _checked=False: slot())
        if tip:
            action.setToolTip(tip)
        return action

    def _act(self) -> None:
        settings = self.window.controller.settings
        now = datetime.now().timestamp()
        if settings.pause_active(now) or settings.tomorrow_first_start(now) is not None:
            self.window.toggle_temporary_pause()
        else:
            self.window.automation_toggle.setChecked(False)

    def present(self, view: ScheduleView, *, can_start: bool, can_check: bool, recheck: bool, enabled: bool) -> None:
        self.start.setEnabled(can_start)
        self.sync.setEnabled(can_check)
        self.recheck.setVisible(recheck)
        self.recheck.setEnabled(can_check)
        self.turn_off.setVisible(enabled)
        self.row.present(view)
        self.row.action.setEnabled(can_check)

"""Scheduling shared by every optional provider.

One object per provider owns its schedule, its history and its one running
check. Providers differ only in the small set of hooks below, and never share a
reset clock. No scheduler work runs on the UI thread.
"""
from __future__ import annotations

import math
import os
import threading
import time

from PySide6.QtCore import QLocale, QObject, QThreadPool, QTime, Signal, Slot
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox,
    QGridLayout, QLabel, QMessageBox, QVBoxLayout,
)

from .agy_runtime import Outcome
from .agy_schedule import FIRST_START_GRACE, AgySchedule, Opportunity
from .agy_trigger import AgyBlocked as Blocked
from .i18n import tr, ui_locale
from .provider_view import ScheduleRow, ScheduleView
from .schedule import CONTINUOUS, DAILY, WEEKLY
from .schedule import refresh_timezone
from .ui_components import Choice, TimeEntry, ToggleSwitch, _schedule_time


#: How often a schedule that has nothing due looks again. Reading sends nothing.
WATCH_SECONDS = 3600


def note(text):
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class ScheduleDialog(QDialog):
    """One schedule editor for every provider. The wording comes from its controls."""

    def __init__(self, plan, parent, *, title, explanation, toggle):
        super().__init__(parent)
        self.setObjectName("appRoot")
        self.setWindowTitle(title)
        self.setMinimumWidth(652)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(10)
        heading = note(title)
        heading.setObjectName("schedulePanelTitle")
        layout.addWidget(heading)
        copy = note(explanation)
        copy.setObjectName("scheduleRowText")
        layout.addWidget(copy)
        self.pause_until = plan.paused_until
        self.enabled = ToggleSwitch(toggle)
        self.enabled.setChecked(plan.enabled)
        layout.addWidget(self.enabled)
        self.mode = Choice()
        self.mode.addItem(tr("After every reset"), CONTINUOUS)
        self.mode.addItem(tr("Once each day"), DAILY)
        self.mode.addItem(tr("Weekly routine"), WEEKLY)
        self.mode.setCurrentIndex(self.mode.findData(plan.mode))
        self.mode.setAccessibleName(tr("Schedule"))
        layout.addWidget(self.mode)
        self.hint = note("")
        self.hint.setObjectName("usageDate")
        layout.addWidget(self.hint)
        form = QGridLayout()
        layout.addLayout(form)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        self.labels = []
        self.times = []
        for label, stamp in zip(
            (tr("Start time"), tr("Monday"), tr("Tuesday"), tr("Wednesday"), tr("Thursday"),
             tr("Friday"), tr("Saturday"), tr("Sunday")), (plan.daily, *plan.weekly),
        ):
            field = TimeEntry(QTime(*stamp))
            field.setAccessibleName(label)
            field.setStyleSheet("QTimeEdit { min-width: 108px; }")
            caption = QLabel(label)
            caption.setBuddy(field)
            index = len(self.times)
            if index == 0:
                form.addWidget(caption, 0, 0)
                form.addWidget(field, 0, 1, 1, 3)
            else:
                row, column = divmod(index - 1, 2)
                form.addWidget(caption, row + 1, column * 2)
                form.addWidget(field, row + 1, column * 2 + 1)
            self.labels.append(caption)
            self.times.append(field)
        # Long day names or a wide fallback font can steal the space
        # required by the native spin buttons. Keep full accessible names.
        if any(c.fontMetrics().horizontalAdvance(c.text()) > 94 for c in self.labels[1:]):
            for day, caption in enumerate(self.labels[1:], 1):
                caption.setToolTip(caption.text())
                caption.setText(ui_locale().dayName(day, QLocale.FormatType.ShortFormat))
        self.mode.currentIndexChanged.connect(self._show_fields)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText(tr("Save schedule"))
        save.setObjectName("primaryButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._show_fields()

    def _show_fields(self):
        mode = self.mode.currentData()
        self.hint.setText({
            CONTINUOUS: tr("Starts the next window right after each reset. It follows a window you opened, so start the first one yourself."),
            DAILY: tr("Starts one window a day at your chosen time, for example 8 AM. Nothing else is sent that day."),
            WEEKLY: tr("Pick a first start for each day. It continues after each reset, then rests overnight."),
        }[mode])
        for i in range(len(self.times)):
            visible = mode == (DAILY if i == 0 else WEEKLY)
            self.labels[i].setVisible(visible)
            self.times[i].setVisible(visible)
        self.adjustSize()

    def plan(self):
        stamps = tuple((t.time().hour(), t.time().minute()) for t in self.times)
        return AgySchedule(self.enabled.isChecked(), self.mode.currentData(), stamps[0], stamps[1:],
                           paused_until=self.pause_until if self.enabled.isChecked() else None)


def plan_text(plan: AgySchedule) -> str:
    if plan.mode == CONTINUOUS:
        return tr("Starts again after every reset")
    if plan.mode == WEEKLY:
        return tr("Weekly routine")
    return tr("Once each day at {0}").format(ui_locale().toString(QTime(*plan.daily), QLocale.FormatType.ShortFormat))


class ScheduleControls(QObject):
    """Evaluates one provider's schedule and drives its rows."""

    completed = Signal(object, object)
    sign_in_waiting = Signal(object)
    presented = Signal()

    # What a provider fills in.
    provider = icon = name = ""
    errors: tuple = ()
    #: The installed tool needs attention. Nothing was sent.
    runtime_problems: set = set()
    #: A different build could clear these, so they are checked again after one appears.
    build_problems: set = set()
    sign_in_problems = {"sign_in_required", "account_changed"}
    #: Stopped before anything could be sent. Anything past a possible send is never retried.
    transient = {"usage_unavailable", "runtime_changed", "preflight_failed", "stale_preflight", "not_eligible", "busy"}
    #: The provider said when its allowance comes back. Nothing earlier can work.
    exhausted = {"weekly_exhausted", "five_exhausted"}
    #: States that need no words once the next start is known.
    quiet = {"verified", "already_anchored", "unanchored", "signed_in", "cooldown", "already_recorded",
             "reset_buffer", "busy", "provider_continued", "clock_recovered"}
    #: An unclear start still holds back new ones, so these never hide it.
    held = {"", "cancelled", "needs_review", "other_account"} | quiet - {"busy"}
    sync_mode = "sync"
    #: Besides chosen times, what may start straight after a read finds no window.
    starts_after_sync = frozenset()

    offered = True  # False keeps a provider read only: no rows, no schedule, no sends.

    def __init__(self, window, history, *, supported=os.name == "nt"):
        super().__init__(window)
        self.window = window
        self.controller = window.controller
        self.history = history
        self.can_sign_in = supported
        self.supported = supported and self.offered
        self.active = None
        self.handled = None
        self.status = ""
        self.notice = ""
        self.reset = None
        self.needs_cli = False
        self.automatic = False
        self.opportunity = None
        self.retry_at = self.recheck_at = None
        self.retry_count = 0
        self.checked_cli = self.blocked_cli = None
        self.began = 0.0
        self.last = None
        self.waiting_on = None
        #: The next chosen time, when it was last looked at, and why it has not worked yet.
        self.expected = self.looked_at = None
        self.expected_tag = ""
        self.failure = ""
        self.told = ""
        self.rows: list[ScheduleRow] = []
        self.sync = self._action(tr("Check for a running window"), self._sync_or_cancel,
                                 tr("Reads your limits. Sends nothing and uses no allowance."))
        self.start = self._action(tr("Start a window now…"), self.manual,
                                  tr("Sends one short request from your included allowance."))
        self.login = self._action(self.sign_in_text(), self.sign_in, "")
        self.recent = self._action(tr("Start history"), self.show_history, "")
        self.turn_off = self._action(tr("Turn off schedule"), self.disable, "")
        self.completed.connect(self._finished)
        self.sign_in_waiting.connect(self._waiting_for_sign_in)
        QApplication.instance().aboutToQuit.connect(self.cancel)
        self.changed()
        self._resume()

    def _action(self, text, slot, tip):
        action = QAction(text, self)
        action.triggered.connect(lambda _checked=False: slot())
        if tip:
            action.setToolTip(tip)
        return action

    # ---- provider hooks -------------------------------------------------
    def plan(self) -> AgySchedule:
        raise NotImplementedError

    def save_plan(self, plan: AgySchedule) -> bool:
        raise NotImplementedError

    def tracking(self) -> bool:
        raise NotImplementedError

    def installed(self):
        raise NotImplementedError

    def message(self, status, version="", detail="") -> str:
        raise NotImplementedError

    def sign_in_text(self) -> str:
        raise NotImplementedError

    def checking_text(self) -> str:
        raise NotImplementedError

    def hold(self):
        """An earlier unclear start that still holds back the schedule, as a Hold."""
        return None

    def last_record(self):
        """The last start or skipped time, read from the history."""
        return None

    def last_text(self, now) -> str:
        return ""

    def running_until(self) -> float | None:
        """When the window known to be running ends, so the menu doesn't offer another."""
        return self.reset

    def idle_text(self) -> str:
        """What the row says before any schedule exists."""
        return tr("No automatic starts. UsageLoop only reads your usage.")

    def dialog(self, plan) -> ScheduleDialog:
        raise NotImplementedError

    def agreed(self) -> bool:
        """A last yes before a schedule goes from off to on. Most providers need none."""
        return True

    def confirm_text(self) -> str:
        raise NotImplementedError

    def perform(self, mode, opportunity, pending, plan, stop, due):
        """Runs on a worker thread. Returns an Outcome, or the plan to save."""
        raise NotImplementedError

    # ---- rows -----------------------------------------------------------
    def make_row(self) -> ScheduleRow:
        row = ScheduleRow(self.provider, self.name, self.icon)
        row.edit_requested.connect(self.configure)
        row.action_requested.connect(self.row_action)
        for action in (self.sync, self.start):
            row.menu.addAction(action)
        row.menu.addSeparator()
        for action in (self.recent, self.login, self.turn_off):
            row.menu.addAction(action)
        self.rows.append(row)
        self.render()
        return row

    def row_action(self):
        if self.active is not None:
            self._sync_or_cancel()
        elif self.status in self.sign_in_problems:
            self.sign_in()
        elif self.plan().enabled:
            self.toggle_pause()

    def sign_in(self):
        self.run("login")

    def disable(self):
        plan = self.plan()
        if plan.enabled:
            self._save(plan.paused())

    def _save(self, plan):
        if self.save_plan(plan):
            self.changed()
            self.evaluate()
        else:
            self.window._show_persistence_warning()

    def _sync_or_cancel(self):
        if self.active is None:
            self.run(self.sync_mode)
        else:
            self.cancel()
            self.render()

    def cancel(self):
        if self.active is not None:
            self.active.set()

    def toggle_pause(self):
        plan = self.plan()
        if plan.enabled:
            self._save(plan.toggle_pause(time.time()))

    def changed(self):
        """Read the saved schedule again and forget anything tied to the old one."""
        self.cancel()
        if self.expected:
            # A time chosen before this change is no longer owed an explanation.
            self._remember(lambda: self.history.expect(None, self.expected_tag))
        self.expected = self.opportunity = None
        self.failure = ""
        self.handled = self.reset = self.blocked_cli = None
        self.needs_cli = False
        self.history.account_tag = self.plan().account_tag
        self.retry_at = self.recheck_at = None
        self.retry_count = 0
        self.automatic = False
        self.status = self.notice = ""
        self.waiting_on = None
        if self.supported and self.tracking():
            self._restore()
        else:
            self.render()
        if self.waiting_on and self.waiting_on.until is not None:
            now = time.time()
            self.recheck_at = max(now, min(self.waiting_on.until, now + WATCH_SECONDS))

    def _restore(self):
        self.waiting_on = None
        try:
            self.reset = self.history.visible_reset(time.time()) if self.history.account_tag else None
            self.last = self.last_record() if self.plan().enabled else None
            self.waiting_on = self.hold() if self.plan().enabled else None
            if self.waiting_on and self.status in self.held:
                self.status, self.notice = self.waiting_on.status, self.message(self.waiting_on.status)
        except self.errors:
            self.reset = self.last = None
            self.status, self.notice = "history_unreadable", tr("Couldn’t read the saved start history. Nothing will be sent.")
        self.render()

    # ---- chosen times ----------------------------------------------------
    def _remember(self, write):
        """Explanations are worth keeping, but never worth stopping a schedule for."""
        try:
            write()
        except self.errors:
            pass

    def _resume(self):
        if self.supported and self.tracking() and self.plan().enabled:
            self.expected_tag = self.plan().account_tag
            self._remember(lambda: setattr(self, "expected", self.history.expected(self.expected_tag)))

    def _follow(self, opportunity, now):
        """Note the next chosen time, and say what happened to one that went by."""
        looked, self.looked_at = self.looked_at, now
        # A window known to run past the chosen time moves the next start on.
        covered = bool(self.expected and self.reset and self.reset > self.expected)
        if self.expected and now > self.expected + FIRST_START_GRACE:
            self._settle(self.failure or ("already_anchored" if covered else "not_running" if looked is None
                                          else "asleep" if looked < self.expected else "not_checked"))
        elif covered:
            return
        if opportunity.first and opportunity.target > now and opportunity.target != self.expected:
            self.expected, self.expected_tag, self.failure = opportunity.target, self.plan().account_tag, ""
            self._remember(lambda: self.history.expect(self.expected, self.expected_tag))

    def _settle(self, status, version=""):
        expected, self.expected, self.failure = self.expected, None, ""
        if expected:
            self._remember(lambda: self.history.record_result(
                expected, status, time.time(), self.expected_tag, reset=self.reset, version=version))
            self._restore()

    def view(self, now) -> ScheduleView:
        if not self.supported:
            return ScheduleView("off", tr("Starts work on Windows only. You can still check your limits here."))
        plan = self.plan()
        if self.active is not None:
            stopping = self.active.is_set()
            return ScheduleView("busy", self.notice, "", action_label="" if stopping else tr("Cancel"), action_icon="close")
        attention = bool(self.notice) and self.status not in self.quiet
        sign_in = self.status in self.sign_in_problems
        if not plan.enabled:
            return ScheduleView(
                "attention" if attention else "off", self.notice or self.idle_text(),
                edit_label=tr("Set up schedule"),
                action_label=tr("Sign in") if sign_in else "", action_icon="external")
        opportunity = plan.opportunity(now, self.reset)
        paused = bool(plan.paused_until and now < plan.paused_until)
        if paused:
            return ScheduleView("paused", plan_text(plan),
                                tr("Resumes: {0}").format(_schedule_time(plan.paused_until, now=now)), self.last_text(now),
                                action_label=tr("Resume"), action_icon="play")
        target = self.recheck_at or self.retry_at or opportunity.target
        if attention:
            if self.waiting_on and self.status == self.waiting_on.status:
                if self.waiting_on.until is None:
                    target = None  # No later check can settle this one.
                elif self.waiting_on.until > now:
                    target = self.waiting_on.until  # Looks before then can't lift the hold.
            later = tr("Checks again: {0}").format(_schedule_time(target, now=now)) if target and target > now else ""
            return ScheduleView("attention", self.notice, later or plan_text(plan), self.last_text(now),
                                action_label=tr("Sign in") if sign_in else tr("Pause"),
                                action_icon="external" if sign_in else "pause")
        if opportunity.target and opportunity.target > now:
            detail = tr("Next start: {0}").format(_schedule_time(opportunity.target, now=now))
        elif opportunity.mode == "sync":
            detail = tr("Waiting for a window. Open one yourself, or start one from the menu.")
        else:
            detail = ""
        return ScheduleView("on", plan_text(plan), detail, self.last_text(now), action_label=tr("Pause"), action_icon="pause")

    def render(self):
        now = time.time()
        idle = self.active is None
        running = (self.running_until() or 0) > now
        self.sync.setEnabled(self.supported and idle)
        self.start.setEnabled(self.supported and idle and not running)
        self.start.setText(tr("A window is already running") if running else tr("Start a window now…"))
        self.login.setEnabled(self.supported and idle)
        self.turn_off.setVisible(self.plan().enabled)
        view = self.view(now)
        for row in self.rows:
            row.set_supported(self.supported)
            row.present(view)
        self.presented.emit()

    # ---- editing and manual starts --------------------------------------
    def configure(self):
        dialog = self.dialog(self.plan())
        if dialog.exec() and self.tracking():
            plan = dialog.plan()
            if not plan.enabled:
                self._save(plan)
            elif self.active is None:
                if self.plan().enabled or self.agreed():
                    self.run("authorize", pending=plan)
            else:
                QMessageBox.information(self.window, dialog.windowTitle(), self.checking_text())
        dialog.deleteLater()

    def manual(self):
        if QMessageBox.question(
            self.window, tr("Start a window now…").rstrip("…"), self.confirm_text(),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.run("bootstrap")

    def show_history(self):
        show = getattr(self.window, "show_start_history", None)
        if show is not None:
            show(self.provider)

    # ---- automation -----------------------------------------------------
    def evaluate(self):
        if not self.supported or not self.tracking() or self.active is not None:
            return
        refresh_timezone()
        self.render()
        now = time.time()
        plan = self.plan()
        if not plan.enabled:
            return
        opportunity = plan.opportunity(now, self.reset)
        self._follow(opportunity, now)
        if opportunity.mode == "pause":
            return
        if self.blocked_cli is not None and self.blocked_cli != self.installed():
            # An update or reinstall replaced the build that was turned down.
            # Nothing was sent, so check the new one now.
            self.blocked_cli = self.handled = None
        # A routine look again never holds up a time the person picked.
        chosen = opportunity.first and self.status not in self.exhausted
        cleared = opportunity.mode in self.starts_after_sync and self.status == "unanchored"
        if self.recheck_at and not (opportunity.due(now) and (chosen or cleared)):
            if now < self.recheck_at:
                return
            self.recheck_at = None
            self.handled = ("sync", None)
            self.run("sync", Opportunity("sync", None))
            return
        if self.retry_at:
            if now < self.retry_at:
                return
            self.retry_at = None
            if self.handled == ("sync", None):
                self.run("sync", Opportunity("sync", None))
                return
            self.handled = None
        if (plan.mode == WEEKLY and (self.reset is None or self.reset < now) and self.handled is None
                and not opportunity.due(now)):
            # A user might already be working. Check once on activation so
            # an active clock can continue before the next morning start.
            self.handled = ("sync", None)
            self.run("sync", Opportunity("sync", None))
            return
        key = (opportunity.mode, opportunity.boundary or opportunity.target)
        if key == self.handled or (opportunity.mode != "sync" and not opportunity.due(now)):
            return
        self.handled = key
        self.run(opportunity.mode, opportunity)

    def run(self, mode, opportunity=None, pending=None):
        if not self.supported or self.active is not None or not self.tracking():
            return
        self.automatic = opportunity is not None
        self.opportunity = opportunity
        self.checked_cli = self.installed()
        self.began = time.time()
        stop = self.active = threading.Event()
        self.notice = self.checking_text()
        self.render()
        plan = self.plan()

        def due():
            now = time.time()
            current = plan.opportunity(now, opportunity.boundary)
            return (current.mode == opportunity.mode and current.due(now) and opportunity.due(now)
                    and current.boundary == opportunity.boundary)

        def work():
            outcome = Outcome("preflight_failed")
            try:
                if stop.is_set():
                    return
                if opportunity and not plan.account_tag:
                    raise Blocked("sign_in_required")
                outcome = self.perform(mode, opportunity, pending, plan, stop, due if opportunity else None)
            except Blocked as exc:
                outcome = Outcome.blocked(exc)
            except self.errors:
                pass
            finally:
                self.completed.emit(stop, outcome)

        QThreadPool.globalInstance().start(work)

    @Slot(object)
    def _waiting_for_sign_in(self, stop):
        if self.active is stop and not stop.is_set():
            self.notice = tr("Finish signing in to Google in your browser. This waits up to five minutes.")
            self.render()

    def _after(self, outcome):
        """Provider follow-up once an outcome has been taken in."""

    @Slot(object, object)
    def _finished(self, stop, outcome):
        self.active = None
        if not self.tracking():
            self.render()
            return
        if isinstance(outcome, AgySchedule) and not stop.is_set():
            self._save(outcome)
            return
        if stop.is_set() and getattr(outcome, "status", "") != "verified":
            sent = getattr(outcome, "sent", False)
            if sent:
                self.expected = None
            elif self.expected and time.time() >= self.expected:
                self.failure = "cancelled"
            self.status = "needs_review" if sent else "cancelled"
            self.notice = self.message("needs_review") if sent else tr("Stopped. Nothing was sent.")
        else:
            self.status = outcome.status
            self.notice = self.message(outcome.status, outcome.version, outcome.detail)
            self.needs_cli = outcome.status in self.runtime_problems
            self.blocked_cli = self.checked_cli if outcome.status in self.build_problems else None
            if outcome.status in self.sign_in_problems:
                self.history.account_tag = ""
            elif outcome.account_tag:
                self.history.account_tag = outcome.account_tag
            # Only retry a failed read before any reservation. A possible
            # send, authentication error or schema change is never retried.
            transient = outcome.status in self.transient and not outcome.sent
            if self.automatic and transient and self.retry_count < 2:
                self.retry_at = time.time() + (90, 300)[self.retry_count]
                self.retry_count += 1
            elif self.automatic or not transient:
                # Settled, or out of tries. The next chosen time gets its own.
                self.retry_at = None
                self.retry_count = 0
            if outcome.recheck_at or outcome.status in {"already_anchored", "provider_continued",
                                                        "clock_recovered", "unanchored", "verified"}:
                self.recheck_at = outcome.recheck_at
            if outcome.status == "signed_in":
                self.handled = None
            if outcome.status not in self.transient:
                self._tell(outcome.status)
            self._after(outcome)
        self._restore()
        if not self.recheck_at and not self.retry_at and self.blocked_cli is None:
            self._watch_hold()
        if not stop.is_set():
            self._look_again(outcome)

    def _tell(self, status):
        """One desktop alert when a schedule can't go on until the person does something."""
        stuck = status in self.sign_in_problems | self.build_problems
        alert = getattr(self.window, "notification_requested", None)
        if stuck and self.automatic and status != self.told and alert is not None:
            alert.emit(tr("{0} schedule needs attention").format(self.name), self.notice)
            self.told = status
        elif not stuck:
            self.told = ""

    def _look_again(self, outcome):
        """Explain a chosen time that sent nothing, and keep an unfinished schedule looking."""
        now, plan = time.time(), self.plan()
        if self.automatic and self.opportunity and self.opportunity.first and self.expected == self.opportunity.target:
            if outcome.sent:
                self.expected, self.failure = None, ""
            elif self.retry_at and self.retry_at <= self.expected + FIRST_START_GRACE:
                self.failure = outcome.status
            else:
                self._settle(outcome.status, outcome.version)
        if not plan.enabled or self.recheck_at or self.retry_at or self.blocked_cli is not None:
            return
        # Without this, a few failed reads or a window opened later would leave
        # a schedule that follows resets waiting until the app restarts.
        # The same goes for a five-hour limit the provider takes away for a while.
        waiting = (plan.opportunity(now, self.reset).mode == "sync"
                   and self.status in self.transient | {"unanchored", "sign_in_required", "weekly_only"})
        failed = self.automatic and plan.mode != DAILY and self.status in self.transient | {"weekly_only"}
        if waiting or failed:
            self.recheck_at = now + WATCH_SECONDS
            self.render()

    def _watch_hold(self):
        """Keep looking while an unclear start holds things up, and right when it must be over."""
        if self.waiting_on and self.waiting_on.until is not None:
            now, ends = time.time(), self.waiting_on.until
            # Readings from before that moment don't count, so a look that ran across it goes again.
            self.recheck_at = min(now + WATCH_SECONDS, max(now, ends) if ends > self.began else math.inf)
            self.render()

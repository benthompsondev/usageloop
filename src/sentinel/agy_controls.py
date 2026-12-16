"""Independent Gemini scheduling controls. No scheduler work runs on the UI thread."""
from __future__ import annotations

from dataclasses import replace
import os
import threading
import time

from PySide6.QtCore import QLocale, QObject, QThreadPool, QTime, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QGridLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout,
)

from .activity import activity_time
from .agy import agy_executables, version_text
from .agy_runtime import AgyHistory, AgyOperationRunner, ERRORS, Outcome
from .agy_schedule import AgySchedule, Opportunity
from .agy_trigger import MINIMUM_START_VERSION, AgyBlocked, AgyHeadlessRunner
from .i18n import tr, ui_locale
from .providers import file_runtime_identity
from .schedule import CONTINUOUS, DAILY, WEEKLY
from .ui_components import TimeEntry
from .usage_snapshot import _time_left


#: The installed CLI needs attention. Nothing was sent.
RUNTIME_PROBLEMS = {"runtime_missing", "runtime_outdated", "runtime_untrusted", "runtime_unreadable"}
#: A different CLI build could clear these, so they are checked again after one appears.
BUILD_PROBLEMS = RUNTIME_PROBLEMS | {"protection_unconfirmed", "usage_unrecognized", "model_unavailable",
                                     "sign_in_unconfirmed"}


def _installed_cli():
    """Which CLI files are present. Cheap enough to compare between checks."""
    return tuple((str(path), file_runtime_identity(path)) for path in agy_executables())


def _message(status, version="", detail=""):
    version = version or "?"
    if status == "account_changed":
        return tr("Google account changed. Check your sign-in and save the schedule again.")
    if status == "runtime_missing":
        return tr("Antigravity CLI not found. Install it from Google, then try again.")
    if status == "runtime_outdated":
        return tr("Antigravity CLI {0} is too old. Run “agy update” to get {1} or later, then try again.").format(
            version, version_text(MINIMUM_START_VERSION))
    if status == "runtime_untrusted":
        return tr("Windows couldn’t confirm that Google signed this Antigravity CLI. Reinstall it from Google, then try again.")
    if status == "runtime_unreadable":
        return tr("Couldn’t read the Antigravity CLI version. Run “agy update”, then try again.")
    if status == "runtime_changed":
        return tr("Antigravity CLI changed during the check. Nothing was sent. Try again.")
    if status == "protection_unconfirmed":
        return tr("Antigravity CLI {0} no longer confirms a setting that protects your credits and files ({1}). Gemini starts are off. Check for a UsageLoop update.").format(version, detail)
    if status == "usage_unrecognized":
        return tr("Antigravity CLI {0} reports limits in a new format. Gemini starts are on hold. Check for a UsageLoop update.").format(version)
    if status == "model_unavailable":
        return tr("Your account doesn’t list the lighter Gemini model UsageLoop uses. Gemini starts are on hold. Check for a UsageLoop update.")
    if status == "sign_in_unconfirmed":
        return tr("Couldn’t confirm a Google account sign-in in Antigravity CLI {0}. API keys and cloud projects aren’t used for starts.").format(version)
    if status == "sign_in_timeout":
        return tr("Google sign-in wasn’t finished. Try again when you’re ready.")
    if status == "profile_unsafe" and detail:
        return tr("The separate Gemini profile contains “{0}”. Remove it from the AntigravityProfile folder, then try again.").format(detail)
    if status == "profile_unsafe":
        return tr("Check the scheduling profile. Hooks, plugins and MCP must be off.")
    if status == "workspace_unsafe":
        return tr("Your temporary folder is inside a project ({0}), so Antigravity could load its tools. Gemini starts are off.").format(detail)
    if status in {"needs_review", "reserved", "launch_attempted", "request_possibly_sent", "failed_guarded"}:
        return tr("Start outcome unclear · No retry")
    if status in {"cooldown", "already_recorded", "reset_buffer"}:
        return tr("Start already handled safely")
    return {
        "verified": tr("Confirmed"),
        "provider_continued": tr("Google renewed the window. No request needed."),
        "already_anchored": tr("Confirmed"),
        "weekly_exhausted": tr("Weekly allowance too low. Starts are on hold."),
        "five_exhausted": tr("Five-hour allowance used up. Waiting for the reset."),
        "weekly_only": tr("Only a weekly limit is available. Five-hour starts are unavailable."),
        "usage_unavailable": tr("Couldn’t read Antigravity limits. Check your CLI version and sign-in."),
        "clock_recovered": tr("Reset clock recovered. No request sent."),
        "not_eligible": tr("No confirmed window. Check again after using Gemini."),
        "unanchored": tr("No active Gemini window"),
        "sign_in_required": tr("Sign in to start Gemini windows"),
        "signed_in": tr("Ready to schedule Gemini"),
        "failed_recoverable": tr("Not sent"),
        "busy": tr("Waiting"),
        "cancelled": tr("Not sent"),
    }.get(status, tr("Schedule needs attention"))


def _note(text):
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class ScheduleDialog(QDialog):
    def __init__(self, plan, parent):
        super().__init__(parent)
        self.setObjectName("appRoot")
        self.setWindowTitle(tr("Gemini schedule"))
        self.setMinimumWidth(592)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        title = _note(tr("Gemini schedule"))
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        layout.addWidget(_note(tr("Google sets reset times. If it renews a window, no prompt is sent. Otherwise a short request uses your included quota to start it.")))
        self.pause_until = plan.paused_until
        self.enabled = QCheckBox(tr("Schedule Gemini windows"))
        self.enabled.setChecked(plan.enabled)
        layout.addWidget(self.enabled)
        self.mode = QComboBox()
        self.mode.addItem(tr("Continuous"), CONTINUOUS)
        self.mode.addItem(tr("Once each day"), DAILY)
        self.mode.addItem(tr("Weekly routine"), WEEKLY)
        self.mode.setCurrentIndex(self.mode.findData(plan.mode))
        self.mode.setAccessibleName(tr("Schedule"))
        layout.addWidget(self.mode)
        self.hint = _note("")
        layout.addWidget(self.hint)
        form = QGridLayout()
        layout.addLayout(form)
        form.setHorizontalSpacing(14)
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
            CONTINUOUS: tr("Follow an existing window after each reset. Start the first one manually."),
            DAILY: tr("Check once a day at your chosen time, for example 8 AM. No further starts that day."),
            WEEKLY: tr("Pick a first check for each day. Continue after resets, then pause overnight."),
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


class AgyControls(QObject):
    completed = Signal(object, object)
    sign_in_waiting = Signal(object)

    def __init__(self, window, card):
        super().__init__(window)
        self.window = window
        self.controller = window.controller
        self.root = self.controller.store.path.parent
        self.history = AgyHistory(self.root / "agy-gemini.jsonl")
        self.active = None
        self.handled = None
        self.notice = ""
        self.reset = None
        self.needs_cli = False
        self.checked_cli = self.blocked_cli = None
        self.supported = os.name == "nt"
        if not self.supported:
            card.card.layout().addWidget(_note(tr("Gemini starts work on Windows only. You can still check your limits here.")))
            return
        self.completed.connect(self._finished)
        self.sign_in_waiting.connect(self._waiting_for_sign_in)
        QApplication.instance().aboutToQuit.connect(self.cancel)
        layout = card.card.layout()
        self.settings_status = _note("")
        self.settings_login = QPushButton(tr("Sign in to start Gemini windows"))
        self.settings_login.clicked.connect(lambda: self.run("login"))
        self.status = _note("")
        heading = QGridLayout()
        layout.addLayout(heading)
        heading.setColumnStretch(0, 1)
        heading.addWidget(self.status, 0, 0)
        buttons = QGridLayout()
        layout.addLayout(buttons)
        self.start = QPushButton(tr("Start one Gemini window"))
        self.start.clicked.connect(self.manual)
        self.manage = QPushButton(tr("Gemini schedule"))
        self.manage.clicked.connect(self.configure)
        self.login = QPushButton(tr("Sign in to start Gemini windows"))
        self.login.clicked.connect(lambda: self.run("login"))
        self.sync = QPushButton(tr("Sync schedule"))
        self.sync.clicked.connect(self._sync_or_cancel)
        self.recent = QPushButton(tr("Gemini history"))
        self.pause = QPushButton(tr("Pause until tomorrow"))
        self.pause.clicked.connect(self.toggle_pause)
        heading.addWidget(self.pause, 0, 2)
        self.recent.clicked.connect(self.show_history)
        buttons.addWidget(self.login, 0, 0)
        buttons.addWidget(self.start, 0, 1)
        buttons.addWidget(self.sync, 1, 0)
        buttons.addWidget(self.manage, 1, 1)
        heading.addWidget(self.recent, 0, 1)
        self.changed()

    def _sync_or_cancel(self):
        if self.active is None:
            self.run("review")
        else:
            self.cancel()
            self.sync.setEnabled(False)

    def cancel(self):
        if self.active is not None:
            self.active.set()

    def toggle_pause(self):
        plan = self.controller.settings.agy_schedule
        if plan.enabled and self.controller.set_agy_schedule(plan.toggle_pause(time.time())):
            self.changed()
            self.evaluate()
        else:
            self.window._show_persistence_warning()

    def changed(self):
        self.cancel()
        self.handled = self.reset = self.blocked_cli = None
        self.needs_cli = False
        self.history.account_tag = self.controller.settings.agy_schedule.account_tag
        self.retry_at = self.recheck_at = None
        self.retry_count = 0
        self.automatic = False
        self.notice = ("" if self.controller.settings.agy_schedule.enabled
                       else tr("Scheduling needs a separate Google sign-in."))
        if self.supported and self.controller.settings.antigravity_enabled:
            self._restore()

    def _restore(self):
        try:
            self.reset = self.history.visible_reset(time.time()) if self.history.account_tag else None
        except ERRORS:
            self.reset = None
            self.notice = tr("Schedule needs attention")
        self.render()

    def render(self):
        plan = self.controller.settings.agy_schedule
        now = time.time()
        opportunity = plan.opportunity(now, self.reset)
        paused = bool(plan.paused_until and now < plan.paused_until)
        self.pause.setVisible(plan.enabled and (paused or plan.mode != CONTINUOUS))
        self.pause.setText(tr("Resume automation") if paused else tr("Pause until tomorrow"))
        parts = [tr("Gemini schedule")]
        if opportunity.mode == "pause":
            parts.append(tr("UsageLoop paused. Google’s reset clock can keep running."))
        else:
            parts.append(tr("Automation is on") if plan.enabled else tr("Automation is off"))
        if self.reset and self.reset > now:
            parts.append(tr("Verified reset in {0}").format(_time_left(self.reset - now)))
        target = self.recheck_at or self.retry_at or opportunity.target
        if plan.enabled and target and target > now and (opportunity.mode != "pause" or target == opportunity.target):
            parts.append(tr("Next check around {0}").format(activity_time(target)))
        if self.notice and not (self.reset and self.reset > now and self.notice == tr("Confirmed")):
            parts.append(self.notice)
        self.status.setText(" · ".join(parts))
        # The sign-in explanation already sits underneath this heading.
        initial = self.notice == tr("Scheduling needs a separate Google sign-in.")
        self.settings_status.setText(" · ".join(parts[:-1]) if initial else self.status.text())
        # Keep profile setup in Settings once the user has a working clock.
        active_clock = bool(self.reset and self.reset > now)
        setup = not active_clock or self.notice == tr("Sign in to start Gemini windows")
        self.login.setVisible(setup and not self.history.account_tag)
        self.start.setVisible(setup)
        self.sync.setText(tr("Cancel") if self.active is not None else tr("Check the clock"))
        self.sync.setEnabled(self.active is None or not self.active.is_set())
        for button in (self.login, self.start, self.settings_login):
            button.setEnabled(self.active is None)
        self.start.setEnabled(self.active is None and not active_clock)

    def configure(self):
        dialog = ScheduleDialog(self.controller.settings.agy_schedule, self.window)
        if dialog.exec() and self.controller.settings.antigravity_enabled:
            plan = dialog.plan()
            if plan.enabled:
                if self.active is None:
                    self.run("authorize", pending=plan)
                else:
                    QMessageBox.information(self.window, tr("Gemini schedule"), tr("Checking Antigravity…"))
            elif self.controller.set_agy_schedule(plan):
                self.changed()
                self.evaluate()
            else:
                self.window._show_persistence_warning()
        dialog.deleteLater()

    def manual(self):
        if QMessageBox.question(
            self.window, tr("Start one Gemini window"),
            tr("Use the same Google account in both profiles. Each start sends one short Gemini request using your allowance."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.run("bootstrap")

    def show_history(self):
        labels = {
            "manual": tr("Manual start · UsageLoop"),
            "scheduled": tr("Scheduled start · UsageLoop"),
            "rollover": tr("Continuation · UsageLoop"),
            "agy_provider_continued": tr("Google renewed the window. No request needed."),
            "agy_clock_recovered": tr("Reset clock recovered. No request sent."),
            "agy_observed_activity": tr("Gemini activity detected. Source unknown."),
        }
        if not self.history.account_tag:
            QMessageBox.information(self.window, tr("Gemini history"), tr("Sign in to start Gemini windows"))
            return
        try:
            rows = [activity_time(stamp) + " · " + labels.get(origin, "UsageLoop")
                    + (" · " + _message(state) if state else "")
                    for stamp, origin, state in self.history.recent_events()]
        except ERRORS:
            rows = [tr("Schedule needs attention")]
        QMessageBox.information(self.window, tr("Gemini history"), "\n".join(rows)
                                or tr("No Gemini activity recorded yet."))

    def evaluate(self):
        settings = self.controller.settings
        if not self.supported or not settings.antigravity_enabled or self.active is not None:
            return
        self.render()
        now = time.time()
        plan = settings.agy_schedule
        if not plan.enabled:
            return
        opportunity = plan.opportunity(now, self.reset)
        if opportunity.mode == "pause":
            return
        if self.blocked_cli is not None and self.blocked_cli != _installed_cli():
            # An update or reinstall replaced the CLI that was turned down.
            # Nothing was sent, so check the new one now.
            self.blocked_cli = self.handled = None
        if self.recheck_at:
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
        if not self.supported or self.active is not None or not self.controller.settings.antigravity_enabled:
            return
        self.automatic = opportunity is not None
        self.checked_cli = _installed_cli()
        stop = self.active = threading.Event()
        self.notice = tr("Checking Antigravity…")
        self.render()
        root, history = self.root, AgyHistory(self.history.path)
        plan = self.controller.settings.agy_schedule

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
                    raise AgyBlocked("sign_in_required")
                cli = AgyHeadlessRunner(root / "AntigravityProfile",
                                        account_tag=plan.account_tag if mode not in {"authorize", "login"} else "")
                if mode == "authorize":
                    cli.preflight()
                    outcome = replace(pending, account_tag=cli.account_tag)
                elif mode == "login":
                    cli.login(waiting=lambda: self.sign_in_waiting.emit(stop), cancelled=stop.is_set)
                    cli.preflight()
                    outcome = Outcome("signed_in", account_tag=cli.account_tag, version=cli.version)
                else:
                    outcome = AgyOperationRunner(cli, history, sleep=stop.wait, cancelled=stop.is_set).run(
                        mode, boundary=opportunity.boundary if opportunity else None, due=due if opportunity else None,
                    )
                    outcome = replace(outcome, account_tag=cli.account_tag)
            except AgyBlocked as exc:
                outcome = Outcome.blocked(exc)
            except ERRORS:
                pass
            finally:
                self.completed.emit(stop, outcome)

        QThreadPool.globalInstance().start(work)

    @Slot(object)
    def _waiting_for_sign_in(self, stop):
        if self.active is stop and not stop.is_set():
            self.notice = tr("Finish signing in to Google in your browser. This waits up to five minutes.")
            self.render()

    @Slot(object, object)
    def _finished(self, stop, outcome):
        self.active = None
        if self.controller.settings.antigravity_enabled:
            if isinstance(outcome, AgySchedule) and not stop.is_set():
                if self.controller.set_agy_schedule(outcome):
                    self.changed()
                    self.evaluate()
                else:
                    self.window._show_persistence_warning()
                return
            if stop.is_set():
                self.notice = (_message("needs_review") if getattr(outcome, "sent", False)
                               else tr("Stopped before sending"))
            else:
                self.notice = _message(outcome.status, outcome.version, outcome.detail)
                if outcome.status == "signed_in":
                    self.notice += f" · Antigravity CLI {outcome.version}"
                self.needs_cli = outcome.status in RUNTIME_PROBLEMS
                self.blocked_cli = self.checked_cli if outcome.status in BUILD_PROBLEMS else None
                if outcome.status in {"sign_in_required", "account_changed"}:
                    self.history.account_tag = ""
                elif outcome.account_tag:
                    self.history.account_tag = outcome.account_tag
                # Only retry a failed read before any reservation. A possible
                # send, authentication error or schema change is never retried.
                transient = outcome.status in {"usage_unavailable", "runtime_changed"}
                if self.automatic and transient and not outcome.sent and self.retry_count < 2:
                    self.retry_at = time.time() + (90, 300)[self.retry_count]
                    self.retry_count += 1
                elif not transient:
                    self.retry_at = None
                    self.retry_count = 0
                if outcome.recheck_at or outcome.status in {"already_anchored", "provider_continued",
                                                            "clock_recovered", "unanchored", "verified"}:
                    self.recheck_at = outcome.recheck_at
                if outcome.status == "signed_in":
                    self.handled = None
            self._restore()

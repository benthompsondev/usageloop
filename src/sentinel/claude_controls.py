"""Schedules Claude windows through the person's own Claude Code. Windows only for now."""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import QMessageBox

from .agy_schedule import AgySchedule
from .claude_cli import ClaudeCli
from .claude_runtime import ClaudeHistory, ClaudeOperationRunner, ERRORS
from .claude_usage import installed_builds, open_sign_in, problem_for
from .i18n import tr
from .schedule_controls import ScheduleControls, ScheduleDialog


class ClaudeControls(ScheduleControls):
    provider, icon, name = "claude", "claude", "Claude"
    errors = ERRORS
    runtime_problems = {"runtime_missing", "runtime_outdated", "runtime_unreadable", "runtime_untrusted"}
    # Built and tested, but not released. Nobody has watched one work unattended,
    # and docs/claude-integration.md has an open question about Anthropic's terms.
    offered = False
    # One read is proof enough here, so a routine picks up again after a hold.
    starts_after_sync = {"bootstrap", "rollover"}
    build_problems = runtime_problems | {"usage_unrecognized", "sign_in_unconfirmed"}
    sign_in_problems = {"sign_in_required", "account_changed", "api_account"}
    # Nothing was sent, and the cause usually clears by itself.
    transient = {"usage_unavailable", "timed_out", "busy", "stale_preflight", "preflight_failed",
                 "switch_unreachable"}
    # A good read from the same account proves these are over.
    cleared_by_reading = sign_in_problems | transient | {"clock_mismatch", "sign_in_open"}
    read_back = Signal(object)

    def __init__(self, window, reader, **options):
        self.reader = reader
        super().__init__(window, ClaudeHistory(window.controller.store.path.with_name("claude-starts.jsonl")), **options)
        self.read_back.connect(reader.deliver)
        reader.reading_arrived.connect(self.observe)

    def plan(self) -> AgySchedule:
        return self.controller.settings.claude_schedule

    def save_plan(self, plan) -> bool:
        return self.controller.set_claude_schedule(plan)

    def tracking(self) -> bool:
        return self.controller.settings.claude_enabled

    def installed(self):
        return installed_builds()

    def sign_in_text(self) -> str:
        return tr("Sign in to Claude…")

    def checking_text(self) -> str:
        return tr("Checking Claude…")

    def confirm_text(self) -> str:
        return tr("UsageLoop first checks that no Claude window is running. If none is, Claude Code sends one short Haiku message from your plan’s allowance. Start now?")

    def dialog(self, plan) -> ScheduleDialog:
        return ScheduleDialog(
            plan, self.window, title=tr("Claude schedule"), toggle=tr("Start Claude windows for me"),
            explanation=tr("At the time you pick, UsageLoop checks for a running window. If there isn’t one, it sends one short Haiku message through your own Claude Code. That uses a little of your plan’s allowance, never more than once every five hours.")
            + " " + tr("Keep UsageLoop open and this computer awake."))

    def agreed(self) -> bool:
        """Turning starts on is a choice about the person's own account, so say what's unknown first."""
        text = "\n\n".join((
            tr("Anthropic hasn’t said whether apps may start windows this way. Turn this on only if you’re comfortable with that for your account."),
            tr("Before each start, UsageLoop checks a switch in its GitHub project, so starts can be stopped for everyone if Claude changes how they count."),
            tr("Starts should only use your plan’s allowance. UsageLoop holds them whenever Claude reports usage credits on, but it can’t always tell, so keep credits off while starts are on."),
            tr("Turn on Claude starts?")))
        return QMessageBox.question(self.window, tr("Claude schedule"), text,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def message(self, status, version="", detail="") -> str:
        if status in {"runtime_missing", "runtime_outdated", "runtime_unreadable", "sign_in_required",
                      "api_account", "sign_in_unconfirmed", "usage_unrecognized", "usage_unavailable"}:
            return problem_for(status, version, detail).detail
        return {
            "account_changed": tr("Claude Code is signed in to a different account. Save the schedule again to use this one."),
            "runtime_untrusted": tr("Windows couldn’t confirm that Anthropic signed this Claude Code. Reinstall it, then try again."),
            "needs_review": tr("Claude may have received the last start, but no new window showed up. UsageLoop won’t send another for five hours."),
            "extra_usage": tr("Claude billed the last message as paid extra usage. The schedule is off so it can’t happen again."),
            "weekly_only": tr("Your plan has no five-hour limit, so there is no window to start."),
            "weekly_exhausted": tr("Your weekly allowance is almost used up. Starts wait for the weekly reset."),
            "credits_on": tr("Starts are on hold because paid usage credits may be on for your Claude account. Turn them off in Claude’s usage settings, then check again."),
            "credits_seen": tr("Claude says usage credits are on for this account. Starts are paused so no message can be billed to them. Turn them off in Claude’s usage settings, then resume."),
            "model_changed": tr("A different Claude model answered the last start. The schedule is off so it can’t use more than expected."),
            "start_refused": tr("Claude turned down the last start. No window was opened. UsageLoop will try again later."),
            "clock_mismatch": tr("Your computer’s clock doesn’t match Claude’s reset time. Check the date and time, then check again."),
            "not_eligible": tr("Claude didn’t give a reset time. UsageLoop will check again."),
            "unanchored": tr("No Claude window is running. Your next message starts one."),
            "already_anchored": tr("A Claude window is already running."),
            "verified": tr("Window started and confirmed."),
            "cancelled": tr("Stopped. Nothing was sent."),
            "timed_out": tr("Claude Code took too long to answer. Nothing was sent."),
            "busy": tr("Another UsageLoop check is running."),
            "cooldown": tr("A window was already started in the last five hours."),
            "already_recorded": tr("This reset was already handled."),
            "starts_stopped": tr("Claude starts are stopped for everyone while UsageLoop checks a change on Claude’s side. Nothing was sent. Tracking still works."),
            "switch_unreachable": tr("UsageLoop couldn’t check that Claude starts are still allowed, so nothing was sent. It will try again."),
        }.get(status, tr("That didn’t finish. Nothing was sent."))

    def sign_in(self):
        """Claude Code runs its own sign-in. UsageLoop only opens the window."""
        if self.active is None and self.tracking():
            if open_sign_in():
                self.status, self.notice = "sign_in_open", tr("Finish the sign-in in the Claude Code window, then refresh.")
            else:
                self.status, self.notice = "runtime_missing", self.message("runtime_missing")
            self.render()

    def perform(self, mode, opportunity, pending, plan, stop, due):
        cli = ClaudeCli(account_tag="" if mode == "authorize" else plan.account_tag, cancelled=stop.is_set)
        try:
            if mode == "authorize":
                # A free read proves the sign-in and the report before anything is scheduled.
                cli.check_publisher()
                if cli.read().window("5h") is None:
                    from .agy_trigger import AgyBlocked as Blocked
                    raise Blocked("weekly_only")
                return replace(pending, account_tag=cli.account_tag)
            history = ClaudeHistory(self.history.path)
            outcome = ClaudeOperationRunner(cli, history, sleep=stop.wait, cancelled=stop.is_set).run(
                mode, boundary=opportunity.boundary if opportunity else None, due=due)
            return replace(outcome, account_tag=cli.account_tag, version=outcome.version or cli.version)
        finally:
            if cli.last_reading is not None and not stop.is_set():
                self.read_back.emit(cli.last_reading)

    def _after(self, outcome):
        if outcome.status in {"extra_usage", "model_changed", "credits_seen"}:
            notice = self.notice
            self.controller.set_claude_schedule(self.plan().paused())
            self.status, self.notice = outcome.status, notice

    @Slot(object)
    def observe(self, reading) -> None:
        """Keep the schedule's clock current from ordinary dashboard checks."""
        plan = self.plan()
        if self.active is not None or not plan.enabled:
            return
        if reading.account_tag != plan.account_tag:
            if self.status == "sign_in_required":
                self.status, self.notice = "account_changed", self.message("account_changed")
                self.render()
            return
        self.history.account_tag = plan.account_tag
        try:
            reset = self.history.observe(reading)
        except self.errors:
            return
        if self.status in self.cleared_by_reading:
            # Offline or signed out, nothing was sent. Carry on where the schedule left off.
            self.status = self.notice = ""
            self.handled = self.retry_at = self.recheck_at = None
            self.retry_count = 0
            self.reset = self.reset or self.history.latest_reset()
        if reset != self.reset:
            self.reset = reset or self.reset
            if reset:
                self.recheck_at = None
                if self.status in {"unanchored", "needs_review"}:
                    self.status = self.notice = ""
        self.render()

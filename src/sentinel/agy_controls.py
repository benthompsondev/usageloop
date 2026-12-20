"""Schedules Gemini windows through Antigravity. Windows only."""
from __future__ import annotations

from dataclasses import replace
import time

from .agy import agy_executables, version_text
from .agy_clock import follows, same_reset
from .agy_runtime import AgyHistory, AgyOperationRunner, ERRORS, Outcome
from .agy_trigger import MINIMUM_START_VERSION, AgyHeadlessRunner
from .i18n import tr
from .provider_view import ProviderView, checked_time, window_state
from .providers import file_runtime_identity
from .schedule_controls import ScheduleControls, ScheduleDialog
from .ui_components import _schedule_time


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
        return tr("Google may have received the last start, but the result is unclear. UsageLoop won’t send another until that window would be over.")
    if status == "other_account":
        return tr("The last unclear start used a different Google account, so UsageLoop can’t tell whether its window is over. Sign in with that account to clear this.")
    if status in {"cooldown", "already_recorded", "reset_buffer"}:
        return tr("A window was already started in the last five hours.")
    return {
        "verified": tr("Window started and confirmed."),
        "provider_continued": tr("A Gemini window is already running."),
        "already_anchored": tr("A Gemini window is already running."),
        "unused_window": tr("A Gemini window is already running."),
        "weekly_exhausted": tr("Weekly allowance too low. Starts are on hold."),
        "five_exhausted": tr("Five-hour allowance used up. Waiting for the reset."),
        "weekly_only": tr("Only a weekly limit is available. Five-hour starts are unavailable."),
        "usage_unavailable": tr("Couldn’t read Antigravity limits. Check your CLI version and sign-in."),
        "clock_recovered": tr("Reset clock recovered. No request sent."),
        "not_eligible": tr("Google’s reset time isn’t settled yet. Use Gemini once, then check again."),
        "unanchored": tr("No Gemini window is running."),
        "sign_in_required": tr("Starts use a separate Google sign-in, so your own Antigravity setup stays untouched. Sign in once to turn them on."),
        "signed_in": tr("Signed in. Set up a schedule, or start a window from the menu."),
        "failed_recoverable": tr("Stopped. Nothing was sent."),
        "busy": tr("Another UsageLoop check is running."),
        "clock_off": tr("This PC’s clock doesn’t match Google’s, so a start couldn’t be confirmed. Turn on automatic time in Windows settings."),
        "cancelled": tr("Stopped. Nothing was sent."),
    }.get(status, tr("That didn’t finish. Nothing was sent."))


def skipped_text(status, version="") -> str:
    """Why a chosen time sent nothing, in the past tense where it matters."""
    if status in {"protection_unconfirmed", "profile_unsafe", "workspace_unsafe"}:
        status = ""  # Their details, such as a folder, are only shown while current.
    return {
        "already_anchored": tr("A window was already running, so nothing was sent."),
        "unused_window": tr("A window was already running, so nothing was sent."),
        "provider_continued": tr("Google had already renewed the window, so nothing was sent."),
        "clock_recovered": tr("Google had already renewed the window, so nothing was sent."),
        "asleep": tr("This PC was asleep, so nothing was sent."),
        "not_running": tr("UsageLoop wasn’t running, so nothing was sent."),
        "not_checked": tr("UsageLoop couldn’t check in time, so nothing was sent."),
        "needs_review": tr("The last start was still unclear, so nothing was sent."),
    }.get(status) or _message(status, version)


class AgyControls(ScheduleControls):
    provider, icon, name = "agy", "gemini", "Gemini"
    errors = ERRORS
    runtime_problems = RUNTIME_PROBLEMS
    build_problems = BUILD_PROBLEMS
    # Fixed by four readings, but on no clock this schedule knows. Looked at
    # again like any unsettled check, without calling it a problem.
    transient = ScheduleControls.transient | {"unused_window"}
    quiet = ScheduleControls.quiet | {"unused_window"}
    held = ScheduleControls.held | {"unused_window"}
    sync_mode = "review"

    def __init__(self, window, **options):
        self.root = window.controller.store.path.parent
        self.confirmed_at = 0.0
        self.renewed = False
        history = AgyHistory(self.root / "agy-gemini.jsonl")
        try:
            history.repair()
        except OSError:
            pass  # Starts stay blocked, and the next launch tries again.
        super().__init__(window, history, **options)

    def plan(self):
        return self.controller.settings.agy_schedule

    def hold(self):
        return self.history.hold(self.plan().account_tag, time.time())

    def last_record(self):
        self.confirmed_at = self.history.confirmed_at(self.reset) if self.reset else 0.0
        records = self.history.records()
        renewals = {"agy_provider_continued", "agy_clock_recovered", "provider_continued", "clock_recovered"}
        self.renewed = any(record.reset_at == self.reset and {record.kind, record.status} & renewals
                           for record in records if self.reset)
        return next((record for record in reversed(records) if not record.kind.startswith("agy_")), None)

    def last_text(self, now) -> str:
        record = self.last
        if record is None:
            return ""
        when = _schedule_time(record.at, now=now)
        if record.kind == "skipped":
            return tr("Skipped: {0}").format(when) + " · " + skipped_text(record.status, record.version)
        if record.status == "verified" and record.reset_at:
            result = tr("Window confirmed until {0}").format(checked_time(record.reset_at, record.at))
        else:
            result = tr("Not sent") if record.status == "failed_recoverable" else tr("Not confirmed")
        return tr("Last start: {0}").format(when) + " · " + result

    def _after(self, outcome):
        # The card keeps its own reading. Once the clock is known, read it again
        # so it can't go on saying that no window is running.
        if outcome.status in {"verified", "already_anchored", "provider_continued", "clock_recovered"}:
            self.window.antigravity.check(automatic=True)

    def explain(self, view: ProviderView, now: float) -> ProviderView:
        """Fit the dashboard's reading together with what the schedule knows."""
        window = view.windows[0] if view.windows else None
        if window is None or window.name != "five_hour":
            return view
        clock = self.window.antigravity.clock("Gemini", self.reset)
        if self.reset and self.reset > now and (view.checked_at or 0) < self.confirmed_at:
            if window_state(window, now) != "running":
                # Read before this window began. Keep its clock, not the old amount.
                window = replace(window, remaining=None, reset_at=self.reset, unclear=False)
        elif clock.state == "running" and window.reset_at is None:
            # Full, but the schedule already knows this clock or the one before it.
            window = replace(window, reset_at=clock.reset_at, unclear=False)
        state, note = window_state(window, now), ""
        if state == "running" and window.remaining == 100 and (
                clock.renewed or self.renewed and same_reset(window.reset_at, self.reset)):
            note = tr("Google opened this window by itself. It goes away within the hour unless Gemini is used.")
        elif (self.reset and self.reset > now and state != "passed"
              and not same_reset(window.reset_at, self.reset)):
            note = tr(
                "UsageLoop confirmed a Gemini window until {0}, but this reading doesn’t show it. Check that the Antigravity CLI and your Gemini schedule use the same Google account.").format(
                    checked_time(self.reset, now))
        elif state == "idle" and self.plan().enabled:
            target = self.plan().opportunity(now, self.reset).target
            if target and target > now:
                window = replace(window, idle_hint=tr("Next start: {0}").format(_schedule_time(target, now=now)))
        return replace(view, windows=(window, *view.windows[1:]), note=view.note or note)

    def running_until(self) -> float | None:
        clock = self.window.antigravity.clock("Gemini", self.reset)
        return clock.reset_at if clock.state == "running" and follows(self.reset, clock.reset_at) else self.reset

    def save_plan(self, plan) -> bool:
        return self.controller.set_agy_schedule(plan)

    def tracking(self) -> bool:
        return self.controller.settings.antigravity_enabled

    def installed(self):
        return _installed_cli()

    def message(self, status, version="", detail="") -> str:
        return _message(status, version, detail)

    def sign_in_text(self) -> str:
        return tr("Sign in with Google…")

    def checking_text(self) -> str:
        return tr("Checking Antigravity…")

    def confirm_text(self) -> str:
        return tr("UsageLoop first checks that no Gemini window is in use. If none is, it sends one short Gemini request from your included allowance. Use the same Google account in both sign-ins. Start now?")

    def dialog(self, plan) -> ScheduleDialog:
        return ScheduleDialog(
            plan, self.window, title=tr("Gemini schedule"), toggle=tr("Start Gemini windows for me"),
            explanation=tr("At the time you pick, UsageLoop checks Google’s reset clock. If a window is already in use, nothing is sent. Otherwise one short request from your included allowance starts it. Your browser opens if you still need to sign in."))

    def perform(self, mode, opportunity, pending, plan, stop, due):
        cli = AgyHeadlessRunner(self.root / "AntigravityProfile",
                                account_tag=plan.account_tag if mode not in {"authorize", "login"} else "")
        if mode in {"authorize", "login"}:
            # Both follow a click. The browser opens only when sign-in is missing.
            cli.login(waiting=lambda: self.sign_in_waiting.emit(stop), cancelled=stop.is_set)
            cli.preflight()
            if mode == "authorize":
                return replace(pending, account_tag=cli.account_tag)
            return Outcome("signed_in", account_tag=cli.account_tag, version=cli.version)
        outcome = AgyOperationRunner(cli, AgyHistory(self.history.path), sleep=stop.wait,
                                     cancelled=stop.is_set).run(
            mode, boundary=opportunity.boundary if opportunity else None, due=due,
            first=bool(opportunity and opportunity.first))
        return replace(outcome, account_tag=cli.account_tag)

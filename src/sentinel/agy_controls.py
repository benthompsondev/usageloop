"""Schedules Gemini windows through Antigravity. Windows only."""
from __future__ import annotations

from dataclasses import replace

from .agy import agy_executables, version_text
from .agy_runtime import AgyHistory, AgyOperationRunner, ERRORS, Outcome
from .agy_trigger import MINIMUM_START_VERSION, AgyHeadlessRunner
from .i18n import tr
from .providers import file_runtime_identity
from .schedule_controls import ScheduleControls, ScheduleDialog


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
        return tr("Google may have received the last start, but the result is unclear. UsageLoop won’t send another until a new window shows up.")
    if status in {"cooldown", "already_recorded", "reset_buffer"}:
        return tr("A window was already started in the last five hours.")
    return {
        "verified": tr("Window started and confirmed."),
        "provider_continued": tr("Google renewed the window. No request needed."),
        "already_anchored": tr("A Gemini window is already running."),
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
        "cancelled": tr("Stopped. Nothing was sent."),
    }.get(status, tr("That didn’t finish. Nothing was sent."))


class AgyControls(ScheduleControls):
    provider, icon, name = "agy", "gemini", "Gemini"
    errors = ERRORS
    runtime_problems = RUNTIME_PROBLEMS
    build_problems = BUILD_PROBLEMS
    sync_mode = "review"

    def __init__(self, window, **options):
        self.root = window.controller.store.path.parent
        super().__init__(window, AgyHistory(self.root / "agy-gemini.jsonl"), **options)

    def plan(self):
        return self.controller.settings.agy_schedule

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
        return tr("UsageLoop first checks that no Gemini window is running. If none is, it sends one short Gemini request from your included allowance. Use the same Google account in both sign-ins. Start now?")

    def dialog(self, plan) -> ScheduleDialog:
        return ScheduleDialog(
            plan, self.window, title=tr("Gemini schedule"), toggle=tr("Start Gemini windows for me"),
            explanation=tr("At the time you pick, UsageLoop checks Google’s reset clock. If Google already renewed the window, nothing is sent. Otherwise one short request from your included allowance starts it. Your browser opens if you still need to sign in."))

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
            mode, boundary=opportunity.boundary if opportunity else None, due=due)
        return replace(outcome, account_tag=cli.account_tag)

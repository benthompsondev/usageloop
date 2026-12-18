"""Reads a Claude plan's limits through the installed Claude Code. Sends nothing."""

from __future__ import annotations

import os
import threading
import time

from PySide6.QtCore import QThreadPool, Signal, Slot

from .agy_trigger import AgyBlocked as Blocked
from .claude_cli import ClaudeCli, ClaudeReading, claude_executables, version_text, MINIMUM_VERSION
from .i18n import tr
from .provider_view import ProviderView, WindowView
from .providers import file_runtime_identity
from .usage_reader import Problem, UsageReader


INSTALL_URL = "https://code.claude.com/docs/en/setup"
PLAN_NAMES = {"pro": "Pro", "max": "Max", "team": "Team", "enterprise": "Enterprise", "ultra": "Ultra"}


def installed_builds() -> tuple:
    """Which Claude Code files are present. Cheap enough to compare between checks."""
    return tuple((str(path), file_runtime_identity(path)) for path in claude_executables())


def problem_for(status: str, version: str = "", detail: str = "") -> Problem:
    """Plain words for anything that stops a read."""
    if status == "runtime_missing":
        return Problem(tr("Install Claude Code"),
                       tr("UsageLoop reads your limits through Claude Code. The Claude desktop app alone isn’t enough. Install Claude Code, sign in, then check again."),
                       tr("Get Claude Code"), "install")
    if status in {"runtime_outdated", "runtime_unreadable"}:
        return Problem(tr("Update Claude Code"),
                       tr("UsageLoop needs Claude Code {0} or later to read your limits. Run “claude update”, then check again.").format(
                           version_text(MINIMUM_VERSION)), tr("Check again"), "update")
    if status == "sign_in_required":
        return Problem(tr("Sign in to Claude Code"),
                       tr("Claude Code has its own sign-in, separate from the desktop app. UsageLoop never sees your password."),
                       tr("Sign in to Claude"), "sign_in")
    if status in {"api_account", "sign_in_unconfirmed"}:
        return Problem(tr("No Claude plan found"),
                       tr("Claude Code isn’t signed in with a Claude plan. API keys and cloud accounts don’t have these limits."),
                       tr("Sign in to Claude"), "sign_in")
    if status == "usage_unrecognized":
        return Problem(tr("Claude Code changed its usage report"),
                       tr("UsageLoop stopped checking so it can’t use your allowance by mistake. Check for a UsageLoop update."),
                       tr("Check again"), "blocked")
    if status == "usage_unavailable" and detail == "stale":
        # Claude Code showed saved numbers. Keeping the last reading keeps its own time.
        return Problem(tr("Couldn’t get fresh numbers"),
                       tr("Claude Code couldn’t get fresh numbers right now. UsageLoop will try again."))
    return Problem(tr("Couldn’t read your limits"),
                   tr("Claude Code didn’t return your plan limits. Check your connection and try again."))


class ClaudeReader(UsageReader):
    key = "claude"
    #: A reading that came back with its account, for the schedule's clock.
    reading_arrived = Signal(object)
    _done = Signal(object, object, object)

    def __init__(self, enabled: bool, background: bool = False, **options):
        self.stop: threading.Event | None = None
        self.reading: ClaudeReading | None = None
        self.blocked_build = None
        super().__init__(enabled, background, **options)
        self._done.connect(self._finished)

    @property
    def plan_name(self) -> str:
        plan = self.reading.plan if self.reading is not None else ""
        return PLAN_NAMES.get(plan.lower(), plan.title())

    def set_enabled(self, enabled: bool, background: bool = False) -> None:
        self.reading = None
        self.blocked_build = None
        super().set_enabled(enabled, background)

    def _stop(self) -> None:
        if self.stop is not None:
            self.stop.set()
            self.stop = None

    def check(self, *, automatic: bool = False) -> None:
        # A build that no longer treats /usage as a report would turn every
        # check into a message. Wait for a different build, or an explicit click.
        if automatic and self.blocked_build is not None and self.blocked_build == installed_builds():
            self.next_read = time.monotonic() + 600
            return
        super().check(automatic=automatic)

    def _begin(self) -> None:
        stop = self.stop = threading.Event()

        def work():
            cli = ClaudeCli(cancelled=stop.is_set)
            try:
                outcome = cli.read()
            except Blocked as exc:
                outcome = exc
            except (OSError, ValueError, RuntimeError, TypeError, RecursionError, OverflowError):
                outcome = Blocked("usage_unavailable")
            self._done.emit(stop, outcome, cli.version)

        QThreadPool.globalInstance().start(work)

    @Slot(object, object, object)
    def _finished(self, stop, outcome, version) -> None:
        if self.stop is not stop:
            return
        if isinstance(outcome, ClaudeReading):
            self.deliver(outcome)
            return
        status = str(outcome)
        self.blocked_build = installed_builds() if status == "usage_unrecognized" else None
        # Numbers from an earlier sign-in may not be this person's any more.
        self.fail(problem_for(status, outcome.version or version, outcome.detail),
                  forget=status in {"sign_in_required", "api_account"})

    def deliver(self, reading: ClaudeReading) -> None:
        """Show a reading, whoever asked for it. The scheduler's own checks land here too."""
        if not self.enabled:
            return
        self.reading, self.blocked_build = reading, None
        self.present(reading.buckets, reading.observed_at)
        self.reading_arrived.emit(reading)

    def view(self, now: float) -> ProviderView:
        windows = []
        for bucket in self.buckets:
            windows.append(WindowView(
                "five_hour" if bucket.window == "5h" else "weekly", bucket.remaining, bucket.reset_at,
                label="" if bucket.group == "Claude" else tr("{0} weekly").format(bucket.group),
                idle_hint=tr("Starts with your next message")))
        return self._view(
            tuple(windows), now, checking=tr("Checking Claude…"),
            ready=(tr("Ready to check"),
                   tr("UsageLoop reads your limits through Claude Code. Checking sends no message and uses none of your allowance.")))


def sign_in_command() -> list[str] | None:
    """Claude Code's own sign-in, opened in a window the person can see and close."""
    executable = next(claude_executables(), None)
    return [str(executable), "auth", "login"] if executable is not None else None


def open_sign_in() -> bool:
    """Only ever called from a click. Claude Code opens the browser and keeps the result."""
    import subprocess
    command = sign_in_command()
    if command is None or os.name != "nt":
        return False
    from .claude_cli import launch_environment
    try:
        subprocess.Popen(command, env=launch_environment(), cwd=os.path.expanduser("~"),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    except OSError:
        return False
    return True

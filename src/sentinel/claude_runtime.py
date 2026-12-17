"""Decides whether a Claude window may be started, and proves what happened.

Claude reports a real reset time, so one read answers what Gemini needs four
for. The hard rule is the same: at most one request per five hours, whatever
the first one returned, and no request while a window is already running.
"""

from __future__ import annotations

from typing import Callable
import subprocess
import time

from .agy_runtime import AgyHistory, Outcome
from .agy_schedule import RECOVERY_LIMIT
from .agy_trigger import AgyBlocked as Blocked
from .claude_cli import ClaudeCli, ClaudeReading, EFFORT, MODEL
from .history import HistoryStateError
from .schedule import FIVE_HOUR_WINDOW_SECONDS, RESET_BUFFER_SECONDS
from .single_instance import SingleInstanceGuard


ERRORS = (Blocked, HistoryStateError, OSError, ValueError, RuntimeError, subprocess.SubprocessError,
          RecursionError, TypeError, OverflowError)
#: Claude rounds a window's start down to ten minutes, so it can end that much early.
ROUNDING = 600
#: With no window running, look again this often. Reading is free.
RECHECK_SECONDS = 900
CLOCK_EVENTS = {"claude_window", "claude_window_closed"}


class ClaudeHistory(AgyHistory):
    """Claude's own start record. Attempts follow the same durable guard rules."""

    def _clock_rows(self):
        return [row for row in self._read_rows(strict=True) if row.get("event") in CLOCK_EVENTS
                and (not self.account_tag or row.get("account_tag") == self.account_tag)]

    def latest_reset(self) -> int | None:
        rows = self._clock_rows()
        if not rows or rows[-1]["event"] == "claude_window_closed":
            return None
        row = rows[-1]
        reset, observed = row.get("reset_at"), row.get("observed_at")
        if (type(reset) is not int or type(observed) not in (int, float)
                or not observed < reset <= observed + FIVE_HOUR_WINDOW_SECONDS + 120):
            return None
        return reset

    def visible_reset(self, now):
        return self.latest_reset()

    def observe(self, reading: ClaudeReading, *, started: bool = False) -> int | None:
        """Remember the running window. Returns its reset, or None when none is running."""
        five = reading.window("5h")
        previous = self.latest_reset()
        if five is None or five.reset_at is None or five.reset_at <= reading.observed_at:
            if previous and previous > reading.observed_at + 60:
                # Claude ended a window early. Don't keep counting down to it.
                self._append({"event": "claude_window_closed", "account_tag": self.account_tag,
                              "observed_at": reading.observed_at})
            return None
        reset = int(five.reset_at)
        if previous is None or abs(previous - reset) > 60:
            self._append({"event": "claude_window", "account_tag": self.account_tag, "reset_at": reset,
                          "observed_at": reading.observed_at, "source": "usageloop" if started else "observed"})
            return reset
        return previous

    def recent_events(self, limit=10):
        attempts = {a.attempt_id: a for a in self.trigger_attempts()}
        events = []
        for row in self._read_rows(strict=True):
            if self.account_tag and row.get("account_tag") != self.account_tag:
                continue
            if row.get("event") == "trigger_state" and row.get("state") == "reserved":
                attempt = attempts.get(row.get("attempt_id"))
                if attempt:
                    events.append((attempt.created_at, row.get("origin", attempt.mode), attempt.state))
            elif (row.get("event") == "claude_window" and row.get("source") == "observed"
                  and type(row.get("observed_at")) in (float, int)):
                events.append((row["observed_at"], "observed", None))
        return list(reversed(events[-limit:]))


class ClaudeOperationRunner:
    def __init__(self, cli: ClaudeCli, history: ClaudeHistory, *, clock=time.time, sleep=time.sleep,
                 cancelled: Callable[[], bool] = lambda: False):
        self.cli, self.history = cli, history
        self._clock, self._sleep, self.cancelled = clock, sleep, cancelled

    def _check_cancelled(self):
        if self.cancelled():
            raise Blocked("cancelled")

    def run(self, mode: str, *, boundary: int | None = None, due: Callable[[], bool] | None = None) -> Outcome:
        if mode not in {"bootstrap", "rollover", "sync"}:
            raise ValueError("Unsupported Claude action")
        lease = SingleInstanceGuard("UsageLoop-Claude")
        if not lease.acquire():
            return Outcome("busy")
        try:
            return self._run(mode, boundary, due)
        except Blocked as exc:
            return Outcome.blocked(exc)
        except ERRORS:
            return Outcome("preflight_failed")
        finally:
            lease.close()

    def _blocking_attempt(self, mode, boundary, now) -> str | None:
        for attempt in self.history.trigger_attempts():
            if attempt.state == "failed_recoverable":
                continue
            if mode == "rollover" and attempt.boundary_reset_at == boundary:
                return "already_recorded"
            confirmed = attempt.state == "verified"
            # An unclear send may have opened a window we can't see. Wait out
            # the longest one it could have opened before any new request.
            wait = FIVE_HOUR_WINDOW_SECONDS - (ROUNDING if confirmed else 0)
            if now < attempt.created_at + wait:
                return "cooldown" if confirmed else "needs_review"
        return None

    def _run(self, mode, boundary, due) -> Outcome:
        self._check_cancelled()
        self.history.account_tag = self.cli.account_tag
        if mode != "sync":
            blocked = self._blocking_attempt(mode, boundary, self._clock())
            if blocked:
                return Outcome(blocked)
            if mode == "rollover" and (not boundary or boundary != self.history.latest_reset()):
                return Outcome("unknown_boundary")
        reading = self.cli.read()
        self._check_cancelled()
        self.history.account_tag = self.cli.account_tag
        five, weekly = reading.window("5h"), reading.window("weekly")
        if five is None:
            return Outcome("weekly_only")
        reset = self.history.observe(reading)
        if reset is not None:
            return Outcome("already_anchored", reset)
        if five.remaining < 100:
            # Partly used, but Claude gave no reset time. Don't guess.
            return Outcome("not_eligible", recheck_at=int(self._clock()) + RECHECK_SECONDS)
        if weekly is not None and weekly.remaining < 1:
            later = weekly.reset_at or self._clock() + 4 * RECHECK_SECONDS
            return Outcome("weekly_exhausted", recheck_at=int(later) + RESET_BUFFER_SECONDS)
        if mode == "sync":
            return Outcome("unanchored", recheck_at=int(self._clock()) + RECHECK_SECONDS)
        now = self._clock()
        if mode == "rollover" and not RESET_BUFFER_SECONDS <= now - boundary < RECOVERY_LIMIT:
            return Outcome("reset_buffer" if now < boundary + RESET_BUFFER_SECONDS else "unknown_boundary")
        self.cli.check_publisher()
        return self._start(mode, boundary, due, reading)

    def _start(self, mode, boundary, due, reading) -> Outcome:
        now = self._clock()
        self.history.origin = "rollover" if mode == "rollover" else "scheduled" if due else "manual"
        boundary = boundary if mode == "rollover" else None
        with self.history.trigger_reservation_guard():
            blocked = self._blocking_attempt(mode, boundary, now)
            if blocked:
                return Outcome(blocked)
            self._check_cancelled()
            attempt = self.history.reserve_trigger(
                mode=mode, idempotency_key=f"claude:{mode}:{boundary or int(now)}", boundary_reset_at=boundary,
                model=MODEL, reasoning_effort=EFFORT, now=now)
        launched = False

        def mark_starting():
            nonlocal launched
            self._check_cancelled()
            if not 0 <= self._clock() - reading.observed_at <= 30 or (due is not None and not due()):
                raise Blocked("stale_preflight")
            self.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=self._clock())
            launched = True

        try:
            result = self.cli.start(mark_starting)
            self.history.transition_trigger(attempt.attempt_id, "request_possibly_sent",
                                            outcome="reply_received" if result.ok else "reply_unclear",
                                            now=self._clock())
            reset = self._confirm(result) if result.ok else None
            self.history.transition_trigger(
                attempt.attempt_id, "verified" if reset else "failed_guarded",
                outcome="anchor_verified" if reset else "anchor_not_verified", now=self._clock())
            if result.paid:
                return Outcome("extra_usage", reset, True)
            return Outcome("verified" if reset else "needs_review", reset, True)
        except ERRORS as exc:
            if launched:
                # The saved launch row keeps blocking, whatever failed after it.
                return Outcome("needs_review", sent=True)
            self.history.transition_trigger(attempt.attempt_id, "failed_recoverable", outcome="not_sent",
                                            now=self._clock())
            return Outcome.blocked(exc) if isinstance(exc, Blocked) else Outcome("preflight_failed")

    def _confirm(self, result) -> int | None:
        """A fresh read must show a window that this message could have opened."""
        earliest = result.submitted_at + FIVE_HOUR_WINDOW_SECONDS - ROUNDING - 60
        latest = result.submitted_at + FIVE_HOUR_WINDOW_SECONDS + 120
        for delay in (4, 15, 30):
            self._sleep(delay)
            self._check_cancelled()
            try:
                reading = self.cli.read()
            except ERRORS:
                continue
            five = reading.window("5h")
            if five is not None and five.reset_at is not None and earliest <= five.reset_at <= latest:
                return self.history.observe(reading, started=True)
        return None

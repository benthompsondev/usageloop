"""Decides whether a Claude window may be started, and proves what happened.

Claude reports a real reset time, so one read answers what Gemini needs four
for. The hard rule is the same: at most one request per window, whatever the
first one returned, and no request while a window is already running.

Claude's timestamps decide everything. The reply to a message names its window
straight away. The free report can trail it by a minute, so an empty report never
overrules a window that was just confirmed. See tests/data/claude-window-observed.json.
"""

from __future__ import annotations

from dataclasses import replace
from http.client import HTTPException
from typing import Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import json
import subprocess
import time

from .agy_runtime import AgyHistory, Outcome
from .agy_schedule import RECOVERY_LIMIT
from .agy_trigger import AgyBlocked as Blocked
from .claude_cli import ClaudeCli, ClaudeReading, EFFORT, MODEL, NotStarted
from .history import HistoryStateError
from .product import PRODUCT
from .schedule import FIVE_HOUR_WINDOW_SECONDS, RESET_BUFFER_SECONDS
from .single_instance import SingleInstanceGuard


ERRORS = (Blocked, HistoryStateError, OSError, ValueError, RuntimeError, subprocess.SubprocessError,
          RecursionError, TypeError, OverflowError)
#: How far this computer's clock and Claude's may disagree before nothing is sent.
CLOCK_SLACK = 900
#: An empty report can't cancel a window seen this recently. The longest lag measured was about a minute.
REPORT_LAG = 600
#: Waits between the reads that follow a start, about three minutes in all.
CONFIRM_DELAYS = (4, 15, 30, 60, 60)
#: With no window running, look again this often. Reading is free.
RECHECK_SECONDS = 900
#: Less weekly allowance than this and a start isn't worth the risk of running past it.
WEEKLY_MARGIN = 5
#: Messages Claude turned away inside one window's length before giving up until later.
REFUSAL_LIMIT = 3
CLOCK_EVENTS = {"claude_window", "claude_window_closed"}
#: A file in the project that can stop Claude starts in every copy without a new release, if
#: Claude changes how these messages count or Anthropic says they aren't allowed.
SWITCH_URL = (f"https://raw.githubusercontent.com/{PRODUCT.github_owner}/{PRODUCT.github_repo}"
              "/main/switches.json")


def starts_switch(timeout: float = 10) -> bool:
    """Whether the project still allows Claude starts. Only a clear yes counts.

    A missing or broken file means no. Raises OSError when GitHub didn't answer: it's down,
    it can't be reached, or a proxy or rate limit got in the way.
    """
    request = Request(SWITCH_URL, headers={"User-Agent": f"{PRODUCT.github_repo}/{PRODUCT.version}"})
    try:
        with urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read(4096))
    except HTTPError as error:
        if error.code not in (404, 410):
            raise
        return False
    except HTTPException as error:
        raise OSError("GitHub's reply could not be read") from error
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("claude_starts") is True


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
                or not observed < reset <= observed + FIVE_HOUR_WINDOW_SECONDS + CLOCK_SLACK):
            return None
        return reset

    def window_opened(self, reset: float, now: float) -> int:
        """Save the window Claude's reply named. Nothing else can know it this early."""
        self._append({"event": "claude_window", "account_tag": self.account_tag, "reset_at": int(reset),
                      "observed_at": now, "source": "usageloop"})
        return int(reset)

    def held_until(self, attempt) -> float:
        """When a message that may have been accepted stops blocking the next one.

        Claude's own reset for the window it opened, once any read has shown it.
        Until then, the latest that window could end.
        """
        latest = attempt.created_at + FIVE_HOUR_WINDOW_SECONDS + CLOCK_SLACK
        resets = [row["reset_at"] for row in self._clock_rows()
                  if row["event"] == "claude_window" and type(row.get("reset_at")) is int
                  and type(row.get("observed_at")) in (int, float)
                  and attempt.created_at <= row["observed_at"] and attempt.created_at < row["reset_at"] <= latest]
        return max(resets) if resets else attempt.created_at + FIVE_HOUR_WINDOW_SECONDS

    def refusals_since(self, earliest: float) -> list[float]:
        """When Claude turned messages away. These used nothing and opened nothing."""
        return [row["occurred_at"] for row in self._read_rows(strict=True)
                if row.get("event") == "trigger_state" and row.get("outcome") == "refused"
                and row["occurred_at"] >= earliest]

    def visible_reset(self, now):
        return self.latest_reset()

    def observe(self, reading: ClaudeReading, *, started: bool = False) -> int | None:
        """Remember the running window. Returns its reset, or None when none is running."""
        five = reading.window("5h")
        previous = self.latest_reset()
        if five is None or five.reset_at is None or five.reset_at <= reading.observed_at:
            if previous and previous > reading.observed_at + 60:
                if 0 <= reading.observed_at - self._clock_rows()[-1]["observed_at"] < REPORT_LAG:
                    # The report hasn't caught up with a window that was just seen.
                    return previous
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
                 cancelled: Callable[[], bool] = lambda: False, switch: Callable[[], bool] | None = None):
        self.cli, self.history = cli, history
        self._clock, self._sleep, self.cancelled = clock, sleep, cancelled
        self._switch = switch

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
            if mode == "rollover" and attempt.boundary_reset_at == boundary and attempt.state == "verified":
                return "already_recorded"
            # An unclear send may have opened a window we can't see. Wait out
            # the longest one it could have opened before any new request.
            if now < self.history.held_until(attempt):
                return "cooldown" if attempt.state == "verified" else "needs_review"
        return None

    def _hold(self, status, now) -> Outcome:
        """Nothing may be sent yet. Say when that changes."""
        held = [self.history.held_until(a) for a in self.history.trigger_attempts() if a.state != "failed_recoverable"]
        return Outcome(status, recheck_at=int(max(held)) + RESET_BUFFER_SECONDS if status == "needs_review" and held else None)

    def _run(self, mode, boundary, due) -> Outcome:
        self._check_cancelled()
        self.history.account_tag = self.cli.account_tag
        if mode != "sync":
            blocked = self._blocking_attempt(mode, boundary, self._clock())
            if blocked:
                return self._hold(blocked, self._clock())
            if mode == "rollover" and (not boundary or boundary != self.history.latest_reset()):
                return Outcome("unknown_boundary")
        reading = self.cli.read()
        self._check_cancelled()
        self.history.account_tag = self.cli.account_tag
        five, weekly = reading.window("5h"), reading.window("weekly")
        if five is None:
            return Outcome("weekly_only")
        now = self._clock()
        if any(b.reset_at is not None and not -CLOCK_SLACK <= b.reset_at - now <= longest + CLOCK_SLACK
               for b, longest in ((five, FIVE_HOUR_WINDOW_SECONDS), (weekly, 7 * 86400)) if b is not None):
            # Claude drops a reset once it passes, so these can't both be right.
            return Outcome("clock_mismatch", recheck_at=int(now) + RECHECK_SECONDS)
        reset = self.history.observe(reading)
        if reset is not None:
            return Outcome("already_anchored", reset)
        if five.reset_at is not None or five.remaining < 100:
            # Claude still shows a window, or use without a reset time. Only an
            # empty meter means nothing is running.
            return Outcome("not_eligible", recheck_at=int(now) + (120 if five.reset_at else RECHECK_SECONDS))
        if weekly is not None and weekly.remaining < WEEKLY_MARGIN:
            later = weekly.reset_at or now + 4 * RECHECK_SECONDS
            return Outcome("weekly_exhausted", recheck_at=int(later) + RESET_BUFFER_SECONDS)
        if mode == "sync":
            return Outcome("unanchored", recheck_at=int(now) + RECHECK_SECONDS)
        if reading.extra_usage is not False:
            # Anthropic may bill a tool's messages to paid credits when they're on,
            # so the only promise that holds is not sending.
            return Outcome("credits_on", recheck_at=int(now) + 4 * RECHECK_SECONDS)
        refused = self.history.refusals_since(now - FIVE_HOUR_WINDOW_SECONDS)
        if len(refused) >= REFUSAL_LIMIT:
            return Outcome("start_refused", recheck_at=int(min(refused)) + FIVE_HOUR_WINDOW_SECONDS + 1)
        if mode == "rollover" and not RESET_BUFFER_SECONDS <= now - boundary < RECOVERY_LIMIT:
            return Outcome("reset_buffer" if now < boundary + RESET_BUFFER_SECONDS else "unknown_boundary")
        # Asked only now, when everything else says send, so GitHub hears from UsageLoop
        # no more often than a start could happen.
        try:
            allowed = (self._switch or starts_switch)()
        except OSError:
            return Outcome("switch_unreachable", recheck_at=int(now) + RECHECK_SECONDS)
        if not allowed:
            return Outcome("starts_stopped", recheck_at=int(now) + 4 * RECHECK_SECONDS)
        self._check_cancelled()
        self.cli.check_publisher()
        return self._start(mode, boundary, due, reading)

    def _start(self, mode, boundary, due, reading) -> Outcome:
        now = self._clock()
        self.history.origin = "rollover" if mode == "rollover" else "scheduled" if due else "manual"
        boundary = boundary if mode == "rollover" else None
        with self.history.trigger_reservation_guard():
            blocked = self._blocking_attempt(mode, boundary, now)
            if blocked:
                return self._hold(blocked, now)
            self._check_cancelled()
            attempt = self.history.reserve_trigger(
                mode=mode, idempotency_key=f"claude:{mode}:{boundary or 0}:{int(now)}", boundary_reset_at=boundary,
                model=MODEL, reasoning_effort=EFFORT, now=now)
        launched = False

        def mark_starting():
            nonlocal launched
            self._check_cancelled()
            if not 0 <= self._clock() - reading.observed_at <= 30 or (due is not None and not due()):
                raise Blocked("stale_preflight")
            self.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=self._clock())
            launched = True

        def record(state, outcome=None):
            self.history.transition_trigger(attempt.attempt_id, state, outcome=outcome, now=self._clock())

        try:
            result = self.cli.start(mark_starting)
            if result.refused:
                # Claude answered that it did no work, so there is no window to protect.
                record("failed_recoverable", "refused")
                return Outcome(result.refused, recheck_at=int(self._clock()) + RECHECK_SECONDS)
            record("request_possibly_sent", "reply_received" if result.ok else "reply_unclear")
            reset = self._named_window(result)
            if reset:
                record("verified", "anchor_verified")
            seen = self._confirm(result, reset)
            if not reset:
                record("verified" if seen else "failed_guarded", "anchor_verified" if seen else "anchor_not_verified")
            reset = seen or reset
            if result.paid or result.other_model or result.credits_on:
                status = "extra_usage" if result.paid else "model_changed" if result.other_model else "credits_seen"
                return Outcome(status, reset, True)
            return Outcome("verified", reset, True) if reset else replace(self._hold("needs_review", now), sent=True)
        except NotStarted:
            record("failed_recoverable", "not_sent")
            return Outcome("runtime_missing")
        except ERRORS as exc:
            if launched:
                # The saved launch row keeps blocking, whatever failed after it.
                return replace(self._hold("needs_review", now), sent=True)
            record("failed_recoverable", "not_sent")
            return Outcome.blocked(exc) if isinstance(exc, Blocked) else Outcome("preflight_failed")

    def _named_window(self, result) -> int | None:
        """The window Claude's own reply says this message counted against."""
        reset = result.reset_at
        if not result.ok or reset is None or not 0 < reset - result.submitted_at <= FIVE_HOUR_WINDOW_SECONDS + CLOCK_SLACK:
            return None
        return self.history.window_opened(reset, self._clock())

    def _confirm(self, result, named: int | None) -> int | None:
        """Read until the free report shows the window too.

        The shared lock stays held meanwhile, so a second copy of UsageLoop can't
        act on a report that hasn't caught up. Nothing here can send again.
        """
        for delay in CONFIRM_DELAYS:
            self._sleep(delay)
            if self.cancelled():
                return None
            try:
                reading = self.cli.read()
            except ERRORS:
                continue
            five = reading.window("5h")
            if (five is not None and five.reset_at is not None
                    and 0 < five.reset_at - result.submitted_at <= FIVE_HOUR_WINDOW_SECONDS + CLOCK_SLACK):
                return self.history.observe(reading, started=named is None)
        return None

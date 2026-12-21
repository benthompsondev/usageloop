"""Antigravity Gemini scheduler adapted from dongyue-19's PR #14.

All models in the group share one guard. Dashboard data never authorizes
a start. An interrupted, ambiguous or unqualified send holds back new ones
until its window must be over and a fresh check on the same account agrees.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from statistics import median
import subprocess
import time
from typing import Callable

from .agy import Bucket
from .agy_clock import SAME_RESET
from .agy_schedule import RECOVERY_LIMIT
from .agy_trigger import AgyBlocked, AgyHeadlessRunner
from .classifier import classify
from .history import SafeHistory, HistoryStateError, _snapshot_from_row
from .quota import QuotaSnapshot, QuotaWindow
from .schedule import FIVE_HOUR_WINDOW_SECONDS, RESET_BUFFER_SECONDS
from .single_instance import SingleInstanceGuard


GROUP = "agy-gemini"
# A start is confirmed by comparing Google's reset with this PC's clock. Small
# drift is measured and allowed for. Past this, nothing is sent.
CLOCK_LIMIT = 30
# How long an unclear start holds back new ones: the longest window it could have
# opened, plus room for a slow request, clock drift and Google's own rounding.
HOLD_SECONDS = FIVE_HOUR_WINDOW_SECONDS + 300
# Google can open the next window by itself when one ends. Nobody using it, that window
# was gone again 31 to 46 minutes later, so in its first hour it still needs a start.
UNUSED_LIFE = 3600
ERRORS = (AgyBlocked, HistoryStateError, OSError, ValueError, RuntimeError,
          subprocess.SubprocessError, RecursionError, TypeError, OverflowError)


@dataclass(frozen=True)
class Outcome:
    status: str
    reset_at: int | None = None
    sent: bool = False
    recheck_at: int | None = None
    account_tag: str = ""
    version: str = ""
    detail: str = ""

    @classmethod
    def blocked(cls, reason: AgyBlocked) -> Outcome:
        return cls(str(reason), version=reason.version, detail=reason.detail)


@dataclass(frozen=True)
class StartRecord:
    """What became of one start, or of one chosen time that passed without a request."""

    at: float
    kind: str
    status: str
    reset_at: int | None = None
    version: str = ""


@dataclass(frozen=True)
class Hold:
    """An unclear start that still blocks new ones. ``until`` is None if time alone can't clear it."""

    status: str
    until: float | None


def _held_until(attempt) -> float:
    if attempt.state in {"reserved", "launch_attempted"}:
        return math.inf  # Cut off. Nobody saw the request end, so there is nothing to count from yet.
    return max(attempt.created_at, attempt.updated_at) + HOLD_SECONDS


class AgyHistory(SafeHistory):
    # Keep a single conservative guard across sign-ins. Only restore a
    # continuation clock from the profile authorized for this schedule.
    account_tag = ""
    origin = "manual"
    cli_version = ""

    def _append(self, row):
        if row.get("event") == "observation":
            row.pop("codex_version", None)
            row.update(agy_version=self.cli_version, account_tag=self.account_tag)
        if row.get("event") == "trigger_state" and row.get("state") == "reserved":
            row.update(origin=self.origin, account_tag=self.account_tag)
        super()._append(row)

    def reviewed(self, attempt, boundary):
        # Only a new, independently observed window can supersede a guard.
        # The original failed or interrupted record is never changed.
        return any(
            row.get("event") == "agy_reviewed_boundary" and row.get("attempt_id") == attempt.attempt_id
            and type(row.get("reset_at")) is int
            and attempt.created_at + FIVE_HOUR_WINDOW_SECONDS - 10 <= row["reset_at"] <= boundary
            for row in self._read_rows(strict=True)
        )

    def review_boundary(self, reset: int, observed: float):
        if reset <= observed or reset != self.latest_reset():
            raise AgyBlocked("unknown_boundary")
        # A clock on a different Google account cannot resolve this send.
        owned = self.owned(self.account_tag)
        for attempt in self.trigger_attempts():
            if (attempt.attempt_id in owned and attempt.state not in {"verified", "failed_recoverable"}
                    and reset >= attempt.created_at + FIVE_HOUR_WINDOW_SECONDS - 10
                    and not self.reviewed(attempt, reset) and not self.released(attempt)):
                self._append({"event": "agy_reviewed_boundary", "attempt_id": attempt.attempt_id,
                              "reset_at": reset, "observed_at": observed})

    def owned(self, account_tag: str) -> set[str]:
        """Starts sent with this Google account."""
        return {row.get("attempt_id") for row in self._read_rows(strict=True)
                if row.get("event") == "trigger_state" and row.get("state") == "reserved"
                and account_tag and row.get("account_tag") == account_tag}

    def close_interrupted(self, now: float):
        """Settle starts that a crash or a shutdown cut off. Only call while holding the lease."""
        for attempt in self.trigger_attempts():
            if attempt.state == "reserved":
                # The launch is always saved first, so this one never went out.
                self.transition_trigger(attempt.attempt_id, "failed_recoverable", outcome="not_sent", now=now)
            elif attempt.state == "launch_attempted":
                # It can have gone out at any time before this, so count from here.
                self.transition_trigger(attempt.attempt_id, "failed_guarded", outcome="interrupted", now=now)

    def released(self, attempt) -> bool:
        return any(row.get("event") == "agy_hold_released" and row.get("attempt_id") == attempt.attempt_id
                   and type(row.get("observed_at")) in (float, int) and row["observed_at"] >= _held_until(attempt)
                   for row in self._read_rows(strict=True))

    def release_holds(self, observed: float):
        """Allow starts again after fresh readings that all came later than any window an unclear
        start could have opened. The start itself stays recorded as unclear."""
        owned = self.owned(self.account_tag)
        for attempt in self._unsettled():
            if attempt.attempt_id in owned and observed >= _held_until(attempt):
                self._append({"event": "agy_hold_released", "attempt_id": attempt.attempt_id,
                              "account_tag": self.account_tag, "observed_at": observed})

    def _unsettled(self):
        previous = self.latest_reset()
        return [attempt for attempt in self.trigger_attempts()
                if attempt.state not in {"verified", "failed_recoverable"} and not self.released(attempt)
                and not (previous and self.reviewed(attempt, previous))]

    def hold(self, account_tag: str, now: float = 0.0) -> Hold | None:
        repaired = self.repaired_at()
        if repaired is not None and now < repaired + HOLD_SECONDS:
            return Hold("needs_review", repaired + HOLD_SECONDS)  # A start may be among what was lost.
        waiting = self._unsettled()
        if not waiting:
            return None
        if not {attempt.attempt_id for attempt in waiting} <= self.owned(account_tag):
            return Hold("other_account", None)
        ends = max(_held_until(attempt) for attempt in waiting)
        return Hold("needs_review", ends if ends < math.inf else 0)

    def record_clock(self, kind, reset, observed, prior=None):
        self._append({"event": kind, "previous_reset": prior, "account_tag": self.account_tag,
                      "reset_at": reset, "observed_at": observed})

    # A sign-in problem clears this object's account, so a schedule's own notes name it.
    def expect(self, scheduled_at: float | None, account_tag: str):
        """Remember the next chosen time, so one that passes unseen is still explained."""
        self._append({"event": "schedule_next", "account_tag": account_tag, "scheduled_at": scheduled_at})

    def expected(self, account_tag: str) -> float | None:
        """The chosen time still owed an explanation, after a restart."""
        started = 0.0
        for row in reversed(self._read_rows(strict=True)):
            if row.get("account_tag") != account_tag:
                continue
            if row.get("event") == "schedule_next":
                stamp = row.get("scheduled_at")
                return stamp if type(stamp) in (float, int) and started < stamp else None
            if row.get("event") == "schedule_result":
                return None
            if row.get("state") == "reserved":
                started = max(started, row["occurred_at"])
        return None

    def record_result(self, scheduled_at: float, status: str, observed: float, account_tag: str,
                      *, reset: int | None = None, version: str = ""):
        """Why a chosen time sent nothing. A sent request has its own durable attempt."""
        self._append({"event": "schedule_result", "account_tag": account_tag, "scheduled_at": scheduled_at,
                      "status": status, "observed_at": observed, "reset_at": reset, "agy_version": version})

    def records(self) -> list[StartRecord]:
        """Oldest first. Only attribute a start to UsageLoop when there is a matching attempt."""
        attempts = {a.attempt_id: a for a in self.trigger_attempts()}
        found, confirmed = {}, {}
        reset = None
        for index, row in enumerate(self._read_rows(strict=True)):
            kind = row.get("event")
            if kind == "observation" and row.get("classification") == "ANCHORED":
                reset = _reported_reset(row)
            elif kind == "trigger_state" and row.get("state") == "verified":
                confirmed[row.get("attempt_id")] = reset
            if self.account_tag and row.get("account_tag") != self.account_tag:
                continue
            if kind == "trigger_state" and row.get("state") == "reserved":
                attempt = attempts.get(row.get("attempt_id"))
                if attempt:
                    found[index] = (row.get("attempt_id"), StartRecord(
                        attempt.created_at, row.get("origin", attempt.mode), attempt.state))
            elif kind in ("agy_provider_continued", "agy_clock_recovered", "agy_observed_activity",
                          "agy_hold_released"):
                if type(row.get("observed_at")) in (float, int):
                    found[index] = (None, StartRecord(row["observed_at"], kind, "", row.get("reset_at")))
            elif kind == "schedule_result" and type(row.get("scheduled_at")) in (float, int):
                status = str(row.get("status"))
                before = found.get(index - 1)
                if before is not None and before[1].kind == {
                        "already_anchored": "agy_observed_activity", "provider_continued": "agy_provider_continued",
                        "clock_recovered": "agy_clock_recovered"}.get(status):
                    del found[index - 1]  # the same check, explained better by this row
                found[index] = (None, StartRecord(row["scheduled_at"], "skipped", status, row.get("reset_at"),
                                                  str(row.get("agy_version") or "")))
        return [replace(record, reset_at=confirmed.get(attempt)) if attempt else record
                for attempt, record in found.values()]

    def recent_events(self, limit=10):
        return [(record.at, record.kind, record.status or None, record.reset_at, record.version)
                for record in reversed(self.records()[-limit:])]

    def confirmed_at(self, reset: int) -> float:
        """When the running window was last seen with a fixed reset."""
        for row in reversed(self._read_rows(strict=True)):
            if row.get("event") == "observation" and row.get("classification") == "ANCHORED":
                if abs((_reported_reset(row) or 0) - reset) <= SAME_RESET:
                    return float(row["observed_at"])
        return 0.0

    def visible_reset(self, now):
        # A later sliding deadline contradicts a cached active clock. Keep
        # the earlier guard on disk even while the UI suppresses the clock.
        reset = self.latest_reset()
        if reset and reset > now:
            for row in reversed(self._read_rows(strict=True)):
                if (row.get("event") == "observation"
                        and (not self.account_tag or row.get("account_tag") == self.account_tag)):
                    if row.get("classification") == "UNANCHORED":
                        return None
                    break
        return reset

    def latest_reset(self) -> int | None:
        rows = self._read_rows(strict=True)
        for index in range(len(rows) - 1, 2, -1):
            row = rows[index]
            if (row.get("classification") == "ANCHORED" and row.get("confidence") == "high"
                    and row.get("event") == "observation"):
                # A single saved row or interrupted write cannot attest to a
                # complete sample. Check the four observations again on restart.
                batch = rows[index - 3:index + 1]
                if any(item.get("event") != "observation" or item.get("classification") != "ANCHORED"
                       or item.get("confidence") != "high" or not item.get("valid_structure")
                       for item in batch):
                    continue
                if self.account_tag and any(item.get("account_tag") != self.account_tag for item in batch):
                    continue
                samples = [_snapshot_from_row(item) for item in batch]
                if any(sample is None or len(sample.windows) != 2 for sample in samples):
                    continue
                if not 30 <= samples[-1].observed_at - samples[0].observed_at <= 100:
                    continue
                if not 0 <= samples[-1].windows[0].used_percent <= 100:
                    continue
                if any(s.windows[0].limit_id != GROUP or s.windows[0].duration_minutes != 300
                       or type(s.windows[0].resets_at) is not int
                       or s.windows[0].resets_at > s.observed_at + FIVE_HOUR_WINDOW_SECONDS + 60
                       for s in samples):
                    continue
                classification = classify(samples, limit_id=GROUP)
                if classification.state == "ANCHORED" and classification.confidence == "high":
                    reset = max(s.windows[0].resets_at for s in samples)
                    if samples[-1].windows[0].used_percent:
                        return reset
                    # A full bucket is only useful when it extends a known
                    # boundary. It does not count as a start or clear a guard.
                    if index + 1 < len(rows):
                        marker = rows[index + 1]
                        previous = marker.get("previous_reset")
                        if (marker.get("event") in {"agy_provider_continued", "agy_clock_recovered"}
                                and marker.get("reset_at") == reset and type(previous) is int
                                and previous <= samples[0].observed_at < reset
                                and 0 < reset - previous <= RECOVERY_LIMIT
                                and (reset - previous) % FIVE_HOUR_WINDOW_SECONDS == 0
                                and all(s.windows[0].used_percent == 0 for s in samples)):
                            return reset
        return None


def _reported_reset(row) -> int | None:
    snapshot = _snapshot_from_row(row)
    return snapshot.windows[0].resets_at if snapshot and snapshot.windows else None


def group_to_snapshot(buckets: tuple[Bucket, ...], now: float) -> QuotaSnapshot:
    windows = []
    for name, slot, minutes in (("5h", "primary", 300), ("weekly", "secondary", 10080)):
        matches = [b for b in buckets if b.group == "Gemini" and b.window == name]
        if len(matches) != 1:
            raise AgyBlocked("invalid_group")
        bucket = matches[0]
        if not 0 <= bucket.remaining <= 100:
            raise AgyBlocked("invalid_group")
        if bucket.reset_at is None or not now < bucket.reset_at <= now + minutes * 60 + 60:
            ahead = (bucket.reset_at or 0) - now - minutes * 60
            if 60 < ahead <= 86400:
                raise AgyBlocked("clock_off")
            raise AgyBlocked("reset_unavailable")
        # Never round a partly used bucket back to zero usage.
        used = math.ceil(100 - bucket.remaining)
        if name == "5h" and bucket.remaining > 0:
            used = min(used, 99)
        windows.append(QuotaWindow(GROUP, slot, used, minutes, int(bucket.reset_at), None))
    return QuotaSnapshot(now, tuple(windows), valid_structure=True)


class AgyOperationRunner:
    def __init__(self, cli: AgyHeadlessRunner, history: AgyHistory, *,
                 clock=time.time, sleep=time.sleep, cancelled: Callable[[], bool] = lambda: False):
        self.cli, self.history = cli, history
        self._clock, self._sleep = clock, sleep
        self.cancelled = cancelled

    def _check_cancelled(self):
        if self.cancelled():
            raise AgyBlocked("cancelled")

    def collect(self):
        observations = []
        for index in range(4):
            if index:
                self._sleep(10)
            self._check_cancelled()
            buckets = self.cli.read_usage()
            self._check_cancelled()
            observations.append(group_to_snapshot(buckets, self._clock()))
        # Sign-in can change during a multi-read batch. Never associate a
        # clock or a review with an account that did not finish the check.
        self.cli.check_account()
        self._check_cancelled()
        classification = classify(observations, limit_id=GROUP)
        return observations, classification

    def _record(self, observations, classification):
        for item in observations:
            self.history.record_observation(item, classification, self.cli.version)

    @staticmethod
    def _verify_window(observations, submitted_at, classification, ahead=0.0, renewed=None):
        """``ahead`` is how far Google's clock read ahead of this PC just before the start.
        ``renewed`` is the reset of an unused window that the start was meant to keep."""
        if (submitted_at is None or classification.state != "ANCHORED"
                or classification.confidence != "high" or len(observations) != 4):
            return None
        resets = [item.windows[0].resets_at for item in observations]
        if (not all(resets) or max(resets) - min(resets) > 2
                or observations[-1].windows[0].used_percent == 0
                or not 30 <= observations[-1].observed_at - observations[0].observed_at <= 100
                or observations[0].observed_at < submitted_at
                or observations[-1].observed_at - submitted_at > 240):
            return None
        if renewed is not None and all(abs(reset - renewed) <= 2 for reset in resets):
            return max(resets)
        expected = submitted_at + ahead + FIVE_HOUR_WINDOW_SECONDS
        if not all(expected - 10 <= reset <= expected + 120 for reset in resets):
            return None
        return max(resets)

    def _blocking_attempt(self, mode, boundary, now, *, before_reading=False):
        tag = self.history.account_tag
        repaired = self.history.repaired_at()
        if repaired is not None and now < repaired + HOLD_SECONDS:
            return "needs_review"
        confirmed = self.history.latest_reset()
        for attempt in self.history.trigger_attempts():
            if attempt.state == "failed_recoverable":
                continue
            if (attempt.state == "verified" and confirmed
                    and attempt.created_at < confirmed <= now - RESET_BUFFER_SECONDS):
                continue  # Its window ended. One that kept a renewed window ran for less than five hours.
            if attempt.state != "verified":
                if self.history.released(attempt):
                    continue
                previous = self.history.latest_reset()
                if not previous or now < previous + RESET_BUFFER_SECONDS or not self.history.reviewed(attempt, previous):
                    if tag and attempt.attempt_id not in self.history.owned(tag):
                        return "other_account"
                    if before_reading and now >= _held_until(attempt):
                        continue  # This run's own readings can still release it.
                    return "needs_review"
            if mode == "rollover" and attempt.boundary_reset_at == boundary:
                return "already_recorded"
            if now < attempt.created_at + FIVE_HOUR_WINDOW_SECONDS:
                return "cooldown"
        return None

    def run(self, mode: str, *, boundary: int | None = None, due: Callable[[], bool] | None = None,
            first: bool = False):
        if mode not in {"bootstrap", "rollover", "sync", "review"}:
            raise ValueError("Unsupported Antigravity action")
        lease = SingleInstanceGuard("UsageLoop-Antigravity-Gemini")
        if not lease.acquire():
            return Outcome("busy")
        try:
            return self._run(mode, boundary, due, first)
        except AgyBlocked as exc:
            return Outcome.blocked(exc)
        except ERRORS:
            return Outcome("preflight_failed")
        finally:
            lease.close()

    def _run(self, mode, boundary, due, first):
        self._check_cancelled()
        self.history.account_tag = self.cli.account_tag
        self.history.close_interrupted(self._clock())
        if mode not in {"sync", "review"}:
            blocked = self._blocking_attempt(mode, boundary, self._clock(), before_reading=True)
            if blocked:
                return Outcome(blocked)
        if mode == "rollover" and (not boundary or boundary != self.history.latest_reset()):
            return Outcome("unknown_boundary")
        self.cli.preflight()
        self.history.account_tag = self.cli.account_tag
        self.history.cli_version = self.cli.version
        observations, classification = self.collect()
        latest = observations[-1]
        self._check_cancelled()
        if not 30 <= latest.observed_at - observations[0].observed_at <= 100:
            return Outcome("not_eligible")
        previous = self.history.latest_reset()
        weekly_low = any(item.windows[1].used_percent >= 99 for item in observations)
        weekly_deadline = latest.windows[1].resets_at
        if weekly_low:
            self._record(observations, classification)
            return Outcome("weekly_exhausted", recheck_at=weekly_deadline + RESET_BUFFER_SECONDS)
        if classification.state == "EXHAUSTED":
            self._record(observations, classification)
            return Outcome("five_exhausted", recheck_at=latest.windows[0].resets_at + RESET_BUFFER_SECONDS)
        if classification.state == "ANCHORED" and not latest.windows[0].used_percent:
            # On Pro a new, unused window can already have its own fixed
            # reset. First use did not shift that clock in live testing.
            # Never infer starts from missed periods. Accept a recovered
            # fixed clock only on this sign-in's established five-hour grid.
            prior = previous
            reset = latest.windows[0].resets_at
            if (classification.confidence != "high"
                    or any(item.windows[0].resets_at != reset or item.windows[0].used_percent
                           for item in observations)):
                self._record(observations, classification)
                return Outcome("not_eligible")
            if reset == prior:
                # The window the schedule already follows, so it can end a hold like any running one.
                self.history.release_holds(observations[0].observed_at)
                return Outcome("already_anchored", reset)
            gap = reset - prior if prior else 0
            contradicts = bool(prior) and observations[0].observed_at < prior
            fresh = reset > latest.observed_at + FIVE_HOUR_WINDOW_SECONDS - UNUSED_LIFE
            if mode in {"rollover", "bootstrap"} and not contradicts and fresh:
                self._record(observations, classification)
                self.history.release_holds(observations[0].observed_at)
                return self._start(mode, boundary, due, first, latest, renewed=reset)
            if (not 0 < gap <= RECOVERY_LIMIT or gap % FIVE_HOUR_WINDOW_SECONDS
                    or observations[0].observed_at < prior):
                self._record(observations, classification)
                # Four identical times are a running window all the same. With nothing
                # to tie it to, it stays out of the schedule's own clock.
                return Outcome("not_eligible" if contradicts else "unused_window")
            self._record(observations, classification)
            self.history.release_holds(observations[0].observed_at)
            if fresh:
                # Google takes a window like this back within the hour unless it is used. Taking
                # it as the schedule's clock now would move past the start still due in it.
                return Outcome("already_anchored", reset)
            status = "provider_continued" if gap == FIVE_HOUR_WINDOW_SECONDS else "clock_recovered"
            self.history.record_clock("agy_" + status, reset, latest.observed_at, prior)
            return Outcome(status, reset)
        self._record(observations, classification)
        if classification.state == "ANCHORED" and classification.confidence == "high":
            reset = max(item.windows[0].resets_at for item in observations)
            if reset != previous:
                self.history.record_clock("agy_observed_activity", reset, latest.observed_at)
            self.history.release_holds(observations[0].observed_at)
            if mode == "review":
                self.history.review_boundary(reset, latest.observed_at)
            return Outcome("already_anchored", reset)
        if (classification.state != "UNANCHORED" or classification.confidence != "high"
                or any(item.windows[0].used_percent != 0 for item in observations)):
            return Outcome("not_eligible")
        # An unused window always resets a full period from Google's own now,
        # so these reads also measure how far this PC's clock has drifted.
        drift = [item.windows[0].resets_at - item.observed_at - FIVE_HOUR_WINDOW_SECONDS for item in observations]
        ahead = median(drift)
        if any(abs(value) > CLOCK_LIMIT for value in drift):
            return Outcome("clock_off")
        self.history.release_holds(observations[0].observed_at)
        if mode in {"sync", "review"}:
            return Outcome("unanchored")
        return self._start(mode, boundary, due, first, latest, ahead=ahead)

    def _start(self, mode, boundary, due, first, latest, *, ahead=0.0, renewed=None):
        now = self._clock()
        previous = self.history.latest_reset()
        if previous is not None and now < previous + RESET_BUFFER_SECONDS:
            return Outcome("reset_buffer", previous)
        if mode == "rollover" and (not boundary or boundary != previous
                                   or now - boundary >= RECOVERY_LIMIT):
            return Outcome("unknown_boundary")
        self.history.origin = ("scheduled" if due and (first or mode == "bootstrap")
                               else "rollover" if mode == "rollover" else "manual")
        if mode == "bootstrap":
            boundary = None
        key = f"agy:gemini:{mode}:{boundary or int(now)}"
        with self.history.trigger_reservation_guard():
            blocked = self._blocking_attempt(mode, boundary, now)
            if blocked:
                return Outcome(blocked)
            self._check_cancelled()
            attempt = self.history.reserve_trigger(
                mode=mode, idempotency_key=key, boundary_reset_at=boundary,
                model=self.cli.model, reasoning_effort=self.cli.model.rsplit("-", 1)[-1], now=now,
            )
        launched = False

        def mark_starting():
            nonlocal launched
            self._check_cancelled()
            if (not 0 <= self._clock() - latest.observed_at <= 20
                    or (due is not None and not due())):
                raise AgyBlocked("stale_preflight")
            self.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=self._clock())
            launched = True
            self._check_cancelled()

        try:
            result = self.cli.run(on_request_starting=mark_starting)
            self.history.transition_trigger(
                attempt.attempt_id, "request_possibly_sent",
                outcome=result.terminal_outcome, now=self._clock(),
            )
            self._check_cancelled()
            self._sleep(10)
            post, verdict = self.collect()
            reset = self._verify_window(post, result.submitted_at, verdict, ahead, renewed)
            verified = reset is not None and result.terminal_outcome == "headless_success"
            if verified:
                self._record(post, verdict)
            self.history.transition_trigger(
                attempt.attempt_id, "verified" if verified else "failed_guarded",
                outcome="anchor_verified" if verified else "anchor_not_verified",
                observed_state=verdict.state, now=self._clock(),
            )
            return Outcome("verified" if verified else "needs_review", reset if verified else None, True)
        except ERRORS as exc:
            if launched:
                # Even if durable storage failed after launch, the prior
                # launch_attempted row still blocks every subsequent mode.
                return Outcome("needs_review", sent=True)
            self.history.transition_trigger(attempt.attempt_id, "failed_recoverable",
                                            outcome="not_sent", now=self._clock())
            return Outcome.blocked(exc) if isinstance(exc, AgyBlocked) else Outcome("preflight_failed")

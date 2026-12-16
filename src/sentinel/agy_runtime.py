"""Antigravity Gemini scheduler adapted from dongyue-19's PR #14.

All models in the group share one guard. Dashboard data never authorizes
a start. An interrupted, ambiguous or unqualified send needs human review.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
import subprocess
import time
from typing import Callable

from .agy import Bucket
from .agy_schedule import RECOVERY_LIMIT
from .agy_trigger import AgyBlocked, AgyHeadlessRunner
from .classifier import classify
from .history import SafeHistory, HistoryStateError, _snapshot_from_row
from .quota import QuotaSnapshot, QuotaWindow
from .schedule import FIVE_HOUR_WINDOW_SECONDS, RESET_BUFFER_SECONDS
from .single_instance import SingleInstanceGuard


GROUP = "agy-gemini"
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
        if row.get("event") == "trigger_state":
            with self.path.open("ab") as stream:
                os.fsync(stream.fileno())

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
        owned = {row.get("attempt_id") for row in self._read_rows(strict=True)
                 if row.get("event") == "trigger_state" and row.get("state") == "reserved"
                 and self.account_tag and row.get("account_tag") == self.account_tag}
        for attempt in self.trigger_attempts():
            if (attempt.attempt_id in owned and attempt.state not in {"verified", "failed_recoverable"}
                    and reset >= attempt.created_at + FIVE_HOUR_WINDOW_SECONDS - 10
                    and not self.reviewed(attempt, reset)):
                self._append({"event": "agy_reviewed_boundary", "attempt_id": attempt.attempt_id,
                              "reset_at": reset, "observed_at": observed})

    def record_clock(self, kind, reset, observed, prior=None):
        self._append({"event": kind, "previous_reset": prior, "account_tag": self.account_tag,
                      "reset_at": reset, "observed_at": observed})

    def recent_events(self, limit=10):
        """Only attribute a start to UsageLoop when there is a matching attempt."""
        attempts = {a.attempt_id: a for a in self.trigger_attempts()}
        events = []
        for row in self._read_rows(strict=True):
            if self.account_tag and row.get("account_tag") != self.account_tag:
                continue
            kind = row.get("event")
            if kind == "trigger_state" and row.get("state") == "reserved":
                attempt = attempts.get(row.get("attempt_id"))
                if attempt:
                    events.append((attempt.created_at, row.get("origin", attempt.mode), attempt.state))
            elif kind in ("agy_provider_continued", "agy_clock_recovered", "agy_observed_activity"):
                if type(row.get("observed_at")) in (float, int):
                    events.append((row["observed_at"], kind, None))
        return list(reversed(events[-limit:]))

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
    def _verify_window(observations, submitted_at, classification):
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
        expected = submitted_at + FIVE_HOUR_WINDOW_SECONDS
        if not all(expected - 10 <= reset <= expected + 120 for reset in resets):
            return None
        return max(resets)

    def _blocking_attempt(self, mode, boundary, now):
        for attempt in self.history.trigger_attempts():
            if attempt.state == "failed_recoverable":
                continue
            if attempt.state != "verified":
                previous = self.history.latest_reset()
                if not previous or now < previous + RESET_BUFFER_SECONDS or not self.history.reviewed(attempt, previous):
                    return "needs_review"
            if mode == "rollover" and attempt.boundary_reset_at == boundary:
                return "already_recorded"
            if now < attempt.created_at + FIVE_HOUR_WINDOW_SECONDS:
                return "cooldown"
        return None

    def run(self, mode: str, *, boundary: int | None = None, due: Callable[[], bool] | None = None):
        if mode not in {"bootstrap", "rollover", "sync", "review"}:
            raise ValueError("Unsupported Antigravity action")
        lease = SingleInstanceGuard("UsageLoop-Antigravity-Gemini")
        if not lease.acquire():
            return Outcome("busy")
        try:
            return self._run(mode, boundary, due)
        except AgyBlocked as exc:
            return Outcome.blocked(exc)
        except ERRORS:
            return Outcome("preflight_failed")
        finally:
            lease.close()

    def _run(self, mode, boundary, due):
        self._check_cancelled()
        self.history.account_tag = self.cli.account_tag
        if mode not in {"sync", "review"}:
            blocked = self._blocking_attempt(mode, boundary, self._clock())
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
            if (not prior or classification.confidence != "high"
                    or any(item.windows[0].resets_at != reset or item.windows[0].used_percent
                           for item in observations)):
                return Outcome("not_eligible")
            if reset == prior:
                return Outcome("already_anchored", reset)
            gap = reset - prior
            if (not 0 < gap <= RECOVERY_LIMIT or gap % FIVE_HOUR_WINDOW_SECONDS
                    or observations[0].observed_at < prior):
                return Outcome("not_eligible")
            self._record(observations, classification)
            status = "provider_continued" if gap == FIVE_HOUR_WINDOW_SECONDS else "clock_recovered"
            self.history.record_clock("agy_" + status, reset, latest.observed_at, prior)
            return Outcome(status, reset)
        self._record(observations, classification)
        if classification.state == "ANCHORED" and classification.confidence == "high":
            reset = max(item.windows[0].resets_at for item in observations)
            if reset != previous:
                self.history.record_clock("agy_observed_activity", reset, latest.observed_at)
            if mode == "review":
                self.history.review_boundary(reset, latest.observed_at)
            return Outcome("already_anchored", reset)
        if (classification.state != "UNANCHORED" or classification.confidence != "high"
                or any(item.windows[0].used_percent != 0 for item in observations)
                or any(abs(item.windows[0].resets_at - item.observed_at - FIVE_HOUR_WINDOW_SECONDS) > 30
                       for item in observations)):
            return Outcome("not_eligible")
        if mode in {"sync", "review"}:
            return Outcome("unanchored")
        now = self._clock()
        previous = self.history.latest_reset()
        if previous is not None and now < previous + RESET_BUFFER_SECONDS:
            return Outcome("reset_buffer", previous)
        if mode == "rollover" and (not boundary or boundary != previous
                                   or now - boundary >= RECOVERY_LIMIT):
            return Outcome("unknown_boundary")
        self.history.origin = "rollover" if mode == "rollover" else "scheduled" if due else "manual"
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
            reset = self._verify_window(post, result.submitted_at, verdict)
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

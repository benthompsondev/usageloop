"""Bounded Codex rollover and explicit first-window bootstrap coordination."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence
import math
import uuid

from .classifier import Classification, classify
from .history import SafeHistory, TriggerAttempt
from .quota import QuotaSnapshot, QuotaWindow, select_five_hour, select_weekly
from .schedule import RESET_BUFFER_SECONDS
from .trigger import Trigger, TriggerDescription, TriggerRunResult


WEEKLY_PROTECTION_PERCENT = 99


@dataclass(frozen=True)
class ChainPolicy:
    reset_buffer_seconds: float = RESET_BUFFER_SECONDS
    weekly_protection_percent: int = WEEKLY_PROTECTION_PERCENT
    bootstrap_cooldown_seconds: float = 18_000.0
    reservation_recovery_seconds: float = 120.0
    # A request can open a window a little after it was recorded, so wait longer
    # than five hours before treating an unclear start as over.
    unclear_start_seconds: float = 18_600.0


@dataclass(frozen=True)
class ChainResult:
    status: str
    reason: str
    classification: Classification
    mode: str
    request_possibly_sent: bool
    boundary_reset_at: int | None
    trigger: TriggerDescription
    attempt_state: str | None = None
    terminal_outcome: str | None = None

    @property
    def anchored(self) -> bool:
        return self.status in {"ALREADY_ANCHORED", "ANCHOR_VERIFIED"}

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "reason": self.reason,
            "mode": self.mode,
            "anchored": self.anchored,
            "request_possibly_sent": self.request_possibly_sent,
            "boundary_reset_at": self.boundary_reset_at,
            "attempt_state": self.attempt_state,
            "terminal_outcome": self.terminal_outcome,
            "classification": {
                "state": self.classification.state,
                "confidence": self.classification.confidence,
                "reason": self.classification.reason,
                "evidence": self.classification.evidence,
            },
            "trigger": {
                "mechanism": self.trigger.mechanism,
                "model": self.trigger.model,
                "reasoning_effort": self.trigger.reasoning_effort,
                "prompt_characters": self.trigger.prompt_characters,
            },
        }


class ChainCoordinator:
    def __init__(self, trigger: Trigger, history: SafeHistory, policy: ChainPolicy):
        self.trigger = trigger
        self.history = history
        self.policy = policy

    def run(
        self,
        observations: Sequence[QuotaSnapshot],
        collect_verification: Callable[[], Sequence[QuotaSnapshot]],
        *,
        dry_run: bool = False,
        first_start_after: float | None = None,
    ) -> ChainResult:
        """Start the next window.

        ``first_start_after`` is when the person set a chosen start time. It
        stands in for the previous reset only while no window was ever seen.
        """
        return self._run(
            "rollover",
            observations,
            collect_verification,
            confirmed=True,
            dry_run=dry_run,
            first_start_after=first_start_after,
        )

    def run_bootstrap(
        self,
        observations: Sequence[QuotaSnapshot],
        collect_verification: Callable[[], Sequence[QuotaSnapshot]],
        *,
        confirmed: bool,
        dry_run: bool = False,
    ) -> ChainResult:
        return self._run(
            "bootstrap",
            observations,
            collect_verification,
            confirmed=confirmed,
            dry_run=dry_run,
        )

    def _run(
        self,
        mode: str,
        observations: Sequence[QuotaSnapshot],
        collect_verification: Callable[[], Sequence[QuotaSnapshot]],
        *,
        confirmed: bool,
        dry_run: bool,
        first_start_after: float | None = None,
    ) -> ChainResult:
        preflight = classify(observations)
        description = self.trigger.describe()
        if any(
            item.ordinary_usage_allowed is False or item.spend_control_reached is True
            for item in observations
        ):
            return self._result(
                "USAGE_POLICY_BLOCKED", "Codex usage policy blocked the start.",
                preflight, mode, False, None, description,
            )
        if preflight.state == "ANCHORED":
            return self._result(
                "ALREADY_ANCHORED",
                "The five-hour window is already anchored; no request was sent.",
                preflight,
                mode,
                False,
                None,
                description,
            )
        if preflight.state != "UNANCHORED":
            return self._result(
                "NOT_ELIGIBLE",
                "A trigger requires conservative UNANCHORED evidence.",
                preflight,
                mode,
                False,
                None,
                description,
            )
        if not _strong_evidence(preflight):
            return self._result(
                "EVIDENCE_TOO_WEAK",
                "Quota-consuming actions require four observations spanning at least 30 seconds.",
                preflight,
                mode,
                False,
                None,
                description,
            )
        if mode == "bootstrap" and not confirmed and not dry_run:
            return self._result(
                "CONSENT_REQUIRED",
                "Starting the first window requires explicit confirmation.",
                preflight,
                mode,
                False,
                None,
                description,
            )

        current = max(observations, key=lambda item: item.observed_at)
        previous_reset = (
            self.history.latest_anchored_reset_before(current.observed_at)
            if mode == "rollover" else None
        )
        first_start = (
            mode == "rollover" and previous_reset is None and first_start_after is not None
        )
        if (mode == "bootstrap" or first_start) and not _bootstrap_usage_suitable(observations):
            return self._result(
                "BOOTSTRAP_USAGE_UNSUITABLE",
                "Bootstrap requires every selected five-hour observation to report zero percent used.",
                preflight,
                mode,
                False,
                None,
                description,
            )

        weekly = _select_weekly(current)
        if weekly is None:
            return self._result(
                "WEEKLY_UNAVAILABLE",
                "The weekly Codex window is absent or ambiguous, so no quota is used.",
                preflight,
                mode,
                False,
                None,
                description,
            )
        if weekly.used_percent >= self.policy.weekly_protection_percent or weekly.blocked_reason:
            return self._result(
                "WEEKLY_EXHAUSTED",
                "Weekly protection blocked the trigger.",
                preflight,
                mode,
                False,
                None,
                description,
            )

        if mode == "rollover":
            boundary = int(first_start_after) if first_start else previous_reset
            if boundary is None:
                return self._result(
                    "ROLLOVER_BOUNDARY_UNKNOWN",
                    "No recent anchored reset proves that a genuine rollover occurred.",
                    preflight,
                    mode,
                    False,
                    None,
                    description,
                )
            if current.observed_at < boundary + self.policy.reset_buffer_seconds:
                return self._result(
                    "RESET_BUFFER",
                    "The known rollover has not cleared the configured reset buffer.",
                    preflight,
                    mode,
                    False,
                    boundary,
                    description,
                )
            idempotency_key = f"rollover:{boundary}"
        else:
            boundary = None
            idempotency_key = f"bootstrap:{uuid.uuid4().hex}"

        with self.history.trigger_reservation_guard():
            if self.history.usage_policy_blocked():
                return self._result(
                    "USAGE_POLICY_BLOCKED", "Codex usage policy blocked the start.",
                    preflight, mode, False, boundary, description,
                )
            repaired_at = self.history.repaired_at()
            if (repaired_at is not None
                    and current.observed_at < repaired_at + self.policy.unclear_start_seconds):
                return self._result(
                    "HISTORY_REPAIRED",
                    "Saved history was damaged and has been repaired. The next start waits until any lost one has ended.",
                    preflight, mode, False, boundary, description,
                )
            blocking = (
                self._blocking_rollover_attempt(idempotency_key, boundary, current.observed_at)
                if mode == "rollover" and boundary is not None and not first_start
                else self._blocking_bootstrap_attempt(current.observed_at)
            )
            if blocking is not None:
                status = "ATTEMPT_ALREADY_RECORDED" if mode == "rollover" else "BOOTSTRAP_COOLDOWN"
                reason = (
                    "A request may already have been sent for this rollover; another will not be sent."
                    if mode == "rollover"
                    else "A bootstrap request may have been sent within one full five-hour window."
                )
                return self._result(
                    status,
                    reason,
                    preflight,
                    mode,
                    False,
                    boundary,
                    description,
                    attempt_state=blocking.state,
                )

            if dry_run:
                return self._result(
                    "DRY_RUN",
                    f"Eligible {mode} detected; dry-run created no reservation and sent no request.",
                    preflight,
                    mode,
                    False,
                    boundary,
                    description,
                )

            attempt = self.history.reserve_trigger(
                mode=mode,
                idempotency_key=idempotency_key,
                boundary_reset_at=boundary,
                model=description.model,
                reasoning_effort=description.reasoning_effort,
                now=current.observed_at,
            )
            launch_recorded = False

            def record_request_starting() -> None:
                nonlocal launch_recorded
                self.history.transition_trigger(
                    attempt.attempt_id, "launch_attempted", now=current.observed_at
                )
                launch_recorded = True

            try:
                trigger_result = self.trigger.run(
                    on_request_starting=record_request_starting
                )
            except Exception:
                trigger_result = TriggerRunResult("runtime_error", launch_recorded)

            # A third-party Trigger implementation may conservatively report
            # that a request could have been sent without using the callback.
            # Persist the guard before interpreting that result. Keeping the
            # short reservation lock through this point prevents another
            # process from recovering a live reservation while thread/start is
            # still in flight.
            if trigger_result.request_possibly_sent and not launch_recorded:
                record_request_starting()

        if not trigger_result.request_possibly_sent:
            self.history.transition_trigger(
                attempt.attempt_id,
                "failed_recoverable",
                outcome=trigger_result.terminal_outcome,
                observed_state=preflight.state,
                now=current.observed_at,
            )
            return self._result(
                "TRIGGER_NOT_SENT",
                "Codex did not launch, so this opportunity remains recoverable.",
                preflight,
                mode,
                False,
                boundary,
                description,
                attempt_state="failed_recoverable",
                terminal_outcome=trigger_result.terminal_outcome,
            )

        try:
            self._transition_after_request(
                attempt.attempt_id,
                "request_possibly_sent",
                outcome=trigger_result.terminal_outcome,
                observed_state=preflight.state,
                now=current.observed_at,
            )
        except OSError:
            # `launch_attempted` is already durable and guards against a retry.
            # A transient diagnostic write failure must not suppress the
            # authoritative read-only verification that follows a possible turn.
            pass
        try:
            verification = list(collect_verification())
            verified = classify(verification)
            verified_at = (
                max(verification, key=lambda item: item.observed_at).observed_at
                if verification
                else current.observed_at
            )
        except Exception:
            self._transition_after_request(
                attempt.attempt_id,
                "failed_guarded",
                outcome="verification_unavailable",
                observed_state="UNKNOWN",
                now=current.observed_at,
            )
            return self._result(
                "VERIFICATION_UNAVAILABLE",
                "A request may have been sent, but read-only verification was unavailable; no retry is allowed.",
                preflight,
                mode,
                True,
                boundary,
                description,
                attempt_state="failed_guarded",
                terminal_outcome=trigger_result.terminal_outcome,
            )

        # A fixed window after the send shows that a window is running. Only
        # the stricter timing check below may attribute it to this request.
        window_reset = (_running_window_reset(observations, verification)
                        if verified.state == "ANCHORED" and _strong_evidence(verified) else None)
        if (verified.state == "ANCHORED" and _strong_evidence(verified)
                and _fresh_target_anchor(observations, verification,
                                         trigger_result.submitted_at)):
            self._transition_after_request(
                attempt.attempt_id,
                "verified",
                outcome="anchor_verified",
                observed_state=verified.state,
                window_reset_at=window_reset,
                now=verified_at,
            )
            return self._result(
                "ANCHOR_VERIFIED",
                "Post-trigger observations prove that the reset timestamp is fixed.",
                verified,
                mode,
                True,
                boundary,
                description,
                attempt_state="verified",
                terminal_outcome=trigger_result.terminal_outcome,
            )

        self._transition_after_request(
            attempt.attempt_id,
            "failed_guarded",
            outcome="anchor_not_verified",
            observed_state=verified.state,
            window_reset_at=window_reset,
            now=verified_at,
        )
        return self._result(
            "ANCHOR_NOT_VERIFIED",
            "Codex may have received the request, but observations did not prove anchoring; no retry is allowed.",
            verified,
            mode,
            True,
            boundary,
            description,
            attempt_state="failed_guarded",
            terminal_outcome=trigger_result.terminal_outcome,
        )

    def _transition_after_request(self, attempt_id: str, state: str, **kwargs: object) -> None:
        try:
            self.history.transition_trigger(attempt_id, state, **kwargs)
        except OSError:
            self.history.transition_trigger(attempt_id, state, **kwargs)

    def _blocking_rollover_attempt(
        self, idempotency_key: str, boundary: int, now: float
    ) -> TriggerAttempt | None:
        # Once any window that start could have opened is over, it no longer stands
        # in the way. Without this, one request that never arrived ends the schedule:
        # no new window is ever seen, so the same reset stays the latest one forever.
        # Fresh readings have already shown that no window is running.
        cutoff = now - self.policy.unclear_start_seconds
        attempts = [
            item
            for item in self.history.trigger_attempts()
            if item.created_at >= cutoff and (
                (item.mode == "rollover" and item.idempotency_key == idempotency_key)
                or item.created_at >= boundary
            )
        ]
        blocking = self._recover_bare_reservations(attempts, now)
        if blocking:
            return blocking[-1]
        if self.history.trigger_attempt_count(boundary):
            return TriggerAttempt(
                "legacy",
                "rollover",
                idempotency_key,
                boundary,
                "failed_guarded",
                now,
                now,
            )
        return None

    def _blocking_bootstrap_attempt(self, now: float) -> TriggerAttempt | None:
        cutoff = now - self.policy.bootstrap_cooldown_seconds
        attempts = [
            item
            for item in self.history.trigger_attempts()
            if item.created_at >= cutoff
        ]
        blocking = self._recover_bare_reservations(attempts, now)
        return blocking[-1] if blocking else None

    def _recover_bare_reservations(
        self, attempts: Sequence[TriggerAttempt], now: float
    ) -> list[TriggerAttempt]:
        blocking: list[TriggerAttempt] = []
        for attempt in attempts:
            if attempt.state == "reserved":
                if now - attempt.updated_at >= self.policy.reservation_recovery_seconds:
                    self.history.transition_trigger(
                        attempt.attempt_id,
                        "failed_recoverable",
                        outcome="reservation_recovered",
                        observed_state="UNKNOWN",
                        now=now,
                    )
                else:
                    blocking.append(attempt)
            elif attempt.state != "failed_recoverable":
                blocking.append(attempt)
        return blocking

    @staticmethod
    def _result(
        status: str,
        reason: str,
        classification: Classification,
        mode: str,
        request_possibly_sent: bool,
        boundary: int | None,
        description: TriggerDescription,
        *,
        attempt_state: str | None = None,
        terminal_outcome: str | None = None,
    ) -> ChainResult:
        return ChainResult(
            status,
            reason,
            classification,
            mode,
            request_possibly_sent,
            boundary,
            description,
            attempt_state,
            terminal_outcome,
        )


def _strong_evidence(classification: Classification) -> bool:
    evidence = classification.evidence
    return (
        classification.confidence == "high"
        and evidence.get("sample_count", 0) >= 4
        and evidence.get("elapsed_seconds", 0) >= 30
    )


def _running_window_reset(
    preflight: Sequence[QuotaSnapshot], verification: Sequence[QuotaSnapshot],
) -> int | None:
    """The latest fixed reset in the pre-send bucket, for display only.

    This says a window was running when Codex was read. It says nothing about
    which client started it.
    """
    if not preflight or not verification:
        return None
    before = select_five_hour(max(preflight, key=lambda item: item.observed_at)).window
    windows = [select_five_hour(item).window for item in verification]
    if before is None or any(window is None for window in windows):
        return None
    identity = (before.limit_id, before.slot, before.duration_minutes)
    if any((window.limit_id, window.slot, window.duration_minutes) != identity
           for window in windows if window is not None):
        return None
    latest = max(verification, key=lambda item: item.observed_at)
    reset = select_five_hour(latest).window.resets_at
    return reset if isinstance(reset, int) and reset > latest.observed_at else None


def _fresh_target_anchor(
    preflight: Sequence[QuotaSnapshot], verification: Sequence[QuotaSnapshot],
    submitted_at: float | None,
) -> bool:
    """Require a fixed target clock consistent with this turn's submission."""
    if (not isinstance(submitted_at, (int, float)) or isinstance(submitted_at, bool)
            or not math.isfinite(submitted_at)):
        return False
    current = max(preflight, key=lambda item: item.observed_at)
    before = select_five_hour(current).window
    if before is None or before.resets_at is None or before.duration_minutes is None:
        return False
    if submitted_at < current.observed_at:
        return False
    selected = [select_five_hour(item).window for item in verification]
    if not selected or any(window is None for window in selected):
        return False
    windows = [window for window in selected if window is not None]
    identity = (before.limit_id, before.slot, before.duration_minutes)
    if any((window.limit_id, window.slot, window.duration_minutes) != identity
           for window in windows):
        return False
    first = min(verification, key=lambda item: item.observed_at)
    if first.observed_at <= submitted_at:
        return False
    reset = windows[-1].resets_at
    if reset is None or reset < before.resets_at:
        return False
    expected_reset = submitted_at + before.duration_minutes * 60
    # Codex reports integer seconds. A turn submitted within the same second
    # as the final sliding read can legitimately produce that same integer reset.
    if reset == before.resets_at and not (
        submitted_at - current.observed_at < 1
        and reset == math.floor(expected_reset)
    ):
        return False
    return math.floor(expected_reset) <= reset <= expected_reset + 300


def _bootstrap_usage_suitable(observations: Sequence[QuotaSnapshot]) -> bool:
    selections = [select_five_hour(snapshot) for snapshot in observations]
    return all(
        selection.status == "selected"
        and selection.window is not None
        and selection.window.used_percent == 0
        for selection in selections
    )


def _select_weekly(snapshot: QuotaSnapshot) -> QuotaWindow | None:
    return select_weekly(snapshot)

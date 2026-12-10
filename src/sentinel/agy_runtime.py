"""Application-facing Antigravity Gemini provider and guarded operation runner."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import time
import uuid
from typing import Callable

from .agy import (
    AGY_MODEL,
    AgyAuthenticationError,
    AgyError,
    AgyHeadlessRunner,
    AgyNotFoundError,
    AgyProtocolError,
    AgyQueryError,
    AgyRuntime,
    AgyTriggerOutput,
    AgyUsageReport,
    discover_runtime,
    group_to_snapshot,
    list_models,
    read_usage,
    require_fixed_model,
)
from .app_state import ProviderViewState
from .classifier import Classification, classify
from .diagnostics import ConnectionStatus
from .history import HistoryStateError, SafeHistory, TriggerAttempt
from .monitoring import MonitoringSnapshot, TokenActivity
from .providers import CompatibilityResult
from .provider_runtime import ProviderOperationResult
from .quota import QuotaSnapshot, select_five_hour, select_weekly
from .schedule import RESET_BUFFER_SECONDS


PROVIDER_ID = "agy"
DISPLAY_NAME = "Antigravity Gemini"
ROLLOVER_BUFFER_SECONDS = RESET_BUFFER_SECONDS
BOOTSTRAP_COOLDOWN_SECONDS = 18_000.0
WEEKLY_PROTECTION_PERCENT = 99


def _safe_error_category(exc: Exception) -> str:
    return getattr(exc, "category", "agy_unexpected_error")


def _group_snapshot(report: AgyUsageReport) -> QuotaSnapshot:
    return group_to_snapshot(report.gemini)


def _state_from_snapshot(
    snapshot: QuotaSnapshot,
    *,
    installed: bool,
    runtime_identity: str | None,
    runtime_version: str | None,
    report: AgyUsageReport | None = None,
    last_action: str | None = None,
    classification_state: str | None = None,
) -> ProviderViewState:
    selected = select_five_hour(snapshot).window
    weekly = select_weekly(snapshot, limit_id="agy-gemini")
    group_state = report.gemini.state if report is not None else _snapshot_state(snapshot)
    weekly_protected = (
        group_state == "WEEKLY_PROTECTED"
        or (
            weekly is not None
            and weekly.used_percent is not None
            and weekly.used_percent >= WEEKLY_PROTECTION_PERCENT
        )
    )
    if weekly_protected:
        group_state = "WEEKLY_PROTECTED"
    elif classification_state in {"UNANCHORED", "ANCHORED", "ABSENT", "EXHAUSTED"}:
        group_state = {
            "UNANCHORED": "UNANCHORED",
            "ANCHORED": "ANCHORED",
            "ABSENT": "NOT_STARTED",
            "EXHAUSTED": "EXHAUSTED",
        }[classification_state]
    if not installed:
        return ProviderViewState.waiting(PROVIDER_ID, DISPLAY_NAME, installed=False)
    active = (
        group_state == "ANCHORED"
        and selected is not None
        and selected.resets_at is not None
        and selected.resets_at > snapshot.observed_at
    )
    if group_state == "WEEKLY_PROTECTED":
        status, detail = "Needs attention", "Gemini Models weekly allowance reached the safety threshold."
    elif group_state == "UNKNOWN":
        status, detail = "Needs attention", "Gemini Models quota was not understood safely."
    elif group_state in {"EXHAUSTED", "EXPIRED"}:
        status, detail = "Waiting", "Gemini Models has no active five-hour window."
    elif active:
        status, detail = "Ready", "Gemini Models has an active five-hour window."
    else:
        status, detail = "Waiting", "Gemini Models is waiting for its first five-hour window."
    return ProviderViewState(
        provider_id=PROVIDER_ID,
        display_name=DISPLAY_NAME,
        installed=True,
        automation_supported=group_state != "UNKNOWN",
        status=status,
        detail=detail,
        runtime_identity=runtime_identity,
        runtime_version=runtime_version,
        reset_at=(
            selected.resets_at
            if selected is not None and group_state in {"ANCHORED", "UNANCHORED"}
            else None
        ),
        last_verified_at=snapshot.observed_at if active else None,
        last_action=last_action,
        used_percent=selected.used_percent if selected is not None else None,
        usage_checked_at=snapshot.observed_at,
        weekly_used_percent=weekly.used_percent if weekly is not None else None,
        weekly_reset_at=weekly.resets_at if weekly is not None else None,
        quota_state=group_state,
        quota_evidence="valid_weekly_only" if group_state == "NOT_STARTED" else "inconclusive",
    )


def _snapshot_state(snapshot: QuotaSnapshot) -> str:
    five = select_five_hour(snapshot).window
    weekly = select_weekly(snapshot, limit_id="agy-gemini")
    if weekly is not None and weekly.used_percent >= WEEKLY_PROTECTION_PERCENT:
        return "WEEKLY_PROTECTED"
    if five is None:
        return "NOT_STARTED"
    if five.resets_at is not None and five.resets_at > snapshot.observed_at:
        return "ANCHORED"
    if five.resets_at is not None:
        return "EXPIRED"
    return "UNKNOWN"


def _state_from_error(
    installed: bool,
    runtime_identity: str | None,
    runtime_version: str | None,
    exc: Exception,
) -> ProviderViewState:
    category = _safe_error_category(exc)
    detail = {
        "agy_not_found": "Antigravity CLI (agy) was not found.",
        "agy_version_unsupported": str(exc),
        "agy_authentication_required": "Antigravity CLI authentication is required. Run `agy` in a terminal and sign in.",
        "agy_model_unavailable": f"{AGY_MODEL} is not available; automatic wake is paused.",
        "agy_usage_unavailable": "Antigravity usage could not be read safely.",
        "agy_protocol_unsupported": "Antigravity usage JSON has an unsupported structure.",
    }.get(category, "Antigravity provider check failed safely.")
    return ProviderViewState(
        provider_id=PROVIDER_ID,
        display_name=DISPLAY_NAME,
        installed=installed,
        automation_supported=False,
        status="Needs attention",
        detail=detail,
        runtime_identity=runtime_identity,
        runtime_version=runtime_version,
    )

class AgyProvider:
    provider_id = PROVIDER_ID
    display_name = DISPLAY_NAME

    def __init__(
        self,
        *,
        history: SafeHistory,
        workspace_root: Path | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        runner: "AgyOperationRunner | None" = None,
    ):
        self.history = history
        self.workspace_root = workspace_root or history.path.parent / "trigger-workspace" / "agy"
        self.workspace_root.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._sleep = sleep
        self.last_stream = None
        self._runner = runner
        self._runtime: AgyRuntime | None = None
        self._runtime_failure: Exception | None = None

    def _detect_runtime(self) -> AgyRuntime | None:
        if self._runtime is not None:
            return self._runtime
        if self._runtime_failure is not None:
            return None
        try:
            self._runtime = discover_runtime(cwd=self.workspace_root.parent)
            return self._runtime
        except (AgyError, OSError) as exc:
            self._runtime_failure = exc
            return None

    def detect(self) -> ProviderViewState:
        runtime = self._detect_runtime()
        if runtime is None:
            exc = self._runtime_failure or AgyNotFoundError()
            return _state_from_error(False, None, None, exc)
        try:
            snapshots = self.history.load_recent(now=self._clock(), limit=4)
            if not snapshots:
                return ProviderViewState.waiting(
                    PROVIDER_ID, DISPLAY_NAME, installed=True,
                    runtime_identity=runtime.identity,
                )
            latest = snapshots[-1]
            classification = classify(snapshots) if len(snapshots) >= 3 else None
            state = _state_from_snapshot(
                latest,
                installed=True,
                runtime_identity=runtime.identity,
                runtime_version=runtime.version,
                last_action=self._latest_action(),
                classification_state=classification.state if classification is not None else None,
            )
            if select_five_hour(latest).window is None:
                state = replace(state, status="Waiting", reset_at=None, last_verified_at=None)
            return state
        except (AgyError, OSError, HistoryStateError) as exc:
            return _state_from_error(True, runtime.identity, runtime.version, exc)

    def probe(self) -> CompatibilityResult:
        runtime = self._detect_runtime()
        if runtime is None:
            exc = self._runtime_failure or AgyNotFoundError()
            return CompatibilityResult(False, "Needs attention", str(exc), "unavailable", failure_category=_safe_error_category(exc))
        try:
            models = list_models(runtime, cwd=self.workspace_root.parent)
            require_fixed_model(models)
            runner = self._operation_runner(runtime)
            observations = runner.collect(count=4)
            report = observations[-1]
            classification = classify([_group_snapshot(item) for item in observations])
            state = _state_from_snapshot(
                _group_snapshot(report), installed=True,
                runtime_identity=runtime.identity, runtime_version=runtime.version,
                report=report, classification_state=classification.state,
            )
            if state.status == "Needs attention":
                return CompatibilityResult(
                    False, state.status, state.detail, runtime.identity,
                    failure_stage="quota_evidence",
                )
            return CompatibilityResult(
                True, "Waiting",
                "Compatibility check passed. The guarded Antigravity path will be used.",
                runtime.identity,
            )
        except (AgyError, OSError, HistoryStateError) as exc:
            return CompatibilityResult(
                False, "Needs attention", str(exc), runtime.identity,
                failure_category=_safe_error_category(exc),
            )

    def run_action(self, mode: str, *, current_state: ProviderViewState | None = None):
        runtime = self._detect_runtime()
        if runtime is None:
            exc = self._runtime_failure or AgyNotFoundError()
            return ProviderOperationResult(
                "PREFLIGHT_FAILED",
                _state_from_error(False, None, None, exc),
                False,
            )
        runner = self._operation_runner(runtime)
        result = runner.run(mode)
        if current_state is not None and result.state.runtime_identity == runtime.identity:
            result = replace(result, state=replace(result.state, runtime_version=runtime.version))
        return result

    def read_usage_snapshot(self, runtime_identity: str) -> MonitoringSnapshot:
        runtime = self._detect_runtime()
        if runtime is None:
            raise AgyNotFoundError()
        if runtime.identity != runtime_identity:
            raise AgyError("agy_runtime_changed", "Antigravity runtime changed before the usage check.")
        report = read_usage(runtime, cwd=self.workspace_root.parent)
        snapshot = _group_snapshot(report)
        if report.gemini.used_percent is None:
            snapshot = replace(
                snapshot, windows=tuple(window for window in snapshot.windows if window.slot != "primary"),
            )
        return MonitoringSnapshot(snapshot)

    def check_connection(self, runtime_identity: str | None) -> ConnectionStatus:
        runtime = self._detect_runtime()
        if runtime is None:
            return ConnectionStatus.NOT_FOUND
        try:
            report = read_usage(runtime, cwd=self.workspace_root.parent)
            return ConnectionStatus.CONNECTED if report.gemini.weekly is not None else ConnectionStatus.ALLOWANCE_UNAVAILABLE
        except AgyAuthenticationError:
            return ConnectionStatus.SIGN_IN_REQUIRED
        except (AgyError, OSError):
            return ConnectionStatus.SERVER_UNAVAILABLE

    def read_token_activity(self, runtime_identity: str) -> TokenActivity:
        raise AgyError("agy_activity_unavailable", "Antigravity activity is not part of this product scope.")

    def sync_usage(self, *, current_state: ProviderViewState | None = None):
        runtime = self._detect_runtime()
        if runtime is None:
            exc = self._runtime_failure or AgyNotFoundError()
            return ProviderOperationResult("PREFLIGHT_FAILED", _state_from_error(False, None, None, exc), False)
        try:
            readings = self._operation_runner(runtime).collect(count=4)
            latest = readings[-1]
            classification = classify([_group_snapshot(item) for item in readings])
            state = _state_from_snapshot(
                _group_snapshot(latest), installed=True,
                runtime_identity=runtime.identity, runtime_version=runtime.version,
                report=latest, classification_state=classification.state,
            )
            outcome = "SYNC_UPDATED" if state.quota_state != "UNKNOWN" else "SYNC_INCONCLUSIVE"
            return ProviderOperationResult(outcome, state, False)
        except (AgyError, OSError, HistoryStateError) as exc:
            return ProviderOperationResult("PREFLIGHT_FAILED", _state_from_error(True, runtime.identity, runtime.version, exc), False)

    def _operation_runner(self, runtime: AgyRuntime) -> "AgyOperationRunner":
        if self._runner is None or self._runner.runtime != runtime:
            self._runner = AgyOperationRunner(
                runtime, self.history, self.workspace_root,
                clock=self._clock, sleep=self._sleep,
            )
        return self._runner

    def _latest_action(self) -> str | None:
        attempts = self.history.trigger_attempts()
        if not attempts:
            return None
        return {
            "reserved": "Preparing the next AGY window",
            "launch_attempted": "Starting the next AGY window",
            "request_possibly_sent": "AGY start outcome unclear; no retry",
            "verified": "Started and verified the next AGY window",
            "failed_recoverable": "AGY start stopped before a request was sent",
            "failed_guarded": "AGY start not verified; no retry",
        }.get(attempts[-1].state)

class AgyOperationRunner:
    def __init__(
        self,
        runtime: AgyRuntime,
        history: SafeHistory,
        workspace_root: Path,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.runtime = runtime
        self.history = history
        self.workspace_root = workspace_root
        self._clock = clock
        self._sleep = sleep

    def collect(self, *, count: int = 4) -> list[AgyUsageReport]:
        reports: list[AgyUsageReport] = []
        for index in range(count):
            report = read_usage(self.runtime, cwd=self.workspace_root.parent)
            reports.append(report)
            if index + 1 < count:
                self._sleep(10.0)
        snapshots = [_group_snapshot(report) for report in reports]
        classification = classify(snapshots)
        for snapshot in snapshots:
            self.history.record_observation(snapshot, classification, self.runtime.version)
        return reports

    def run(self, mode: str) -> ProviderOperationResult:
        if mode not in {"bootstrap", "rollover"}:
            raise ValueError("Unsupported Antigravity action.")
        try:
            models = list_models(self.runtime, cwd=self.workspace_root.parent)
            require_fixed_model(models)
            preflight = self.collect(count=4)
        except (AgyError, OSError, HistoryStateError) as exc:
            state = _state_from_error(True, self.runtime.identity, self.runtime.version, exc)
            return ProviderOperationResult("PREFLIGHT_FAILED", state, False)
        latest = preflight[-1]
        group = latest.gemini
        classification = classify([_group_snapshot(item) for item in preflight])
        state = _state_from_snapshot(
            _group_snapshot(latest), installed=True,
            runtime_identity=self.runtime.identity,
            runtime_version=self.runtime.version,
            report=latest, classification_state=classification.state,
        )
        if classification.state == "ANCHORED":
            return ProviderOperationResult("ALREADY_ANCHORED", state, False)
        if group.state == "WEEKLY_PROTECTED":
            return ProviderOperationResult("WEEKLY_EXHAUSTED", state, False)
        if classification.state == "EXHAUSTED" or group.state == "EXHAUSTED":
            return ProviderOperationResult("NOT_ELIGIBLE", state, False)
        eligible = (
            classification.state in {"UNANCHORED", "ABSENT"}
            or group.state in {"NOT_STARTED", "EXPIRED"}
        )
        if not eligible:
            return ProviderOperationResult("NOT_ELIGIBLE", state, False)
        if mode == "rollover":
            boundary = self.history.latest_anchored_reset_before(latest.observed_at)
            if boundary is None:
                return ProviderOperationResult("ROLLOVER_BOUNDARY_UNKNOWN", state, False)
            if latest.observed_at < boundary + ROLLOVER_BUFFER_SECONDS:
                return ProviderOperationResult("RESET_BUFFER", state, False)
            idempotency_key = f"agy:gemini:rollover:{int(boundary)}"
        else:
            boundary = None
            idempotency_key = f"agy:gemini:bootstrap:{uuid.uuid4().hex}"

        with self.history.trigger_reservation_guard():
            blocking = self._blocking_attempt(idempotency_key, mode, latest.observed_at)
            if blocking is not None:
                return ProviderOperationResult(
                    "ATTEMPT_ALREADY_RECORDED" if mode == "rollover" else "BOOTSTRAP_COOLDOWN",
                    state, False,
                )
            attempt = self.history.reserve_trigger(
                mode=mode,
                idempotency_key=idempotency_key,
                boundary_reset_at=boundary,
                model=AGY_MODEL,
                reasoning_effort="medium",
                now=latest.observed_at,
            )
            launch_recorded = False

            def mark_starting() -> None:
                nonlocal launch_recorded
                self.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=latest.observed_at)
                launch_recorded = True

            trigger = AgyHeadlessRunner(
                self.runtime,
                self.workspace_root / "current",
                model=AGY_MODEL,
                clock=self._clock,
            )
            trigger_result = trigger.run(on_request_starting=mark_starting)
            self.last_stream = trigger_result.stream
            if trigger_result.request_possibly_sent and not launch_recorded:
                mark_starting()

        if not trigger_result.request_possibly_sent:
            self.history.transition_trigger(
                attempt.attempt_id, "failed_recoverable",
                outcome=trigger_result.terminal_outcome,
                observed_state="UNKNOWN",
                now=latest.observed_at,
            )
            return ProviderOperationResult("TRIGGER_NOT_SENT", state, False)

        self.history.transition_trigger(
            attempt.attempt_id, "request_possibly_sent",
            outcome=trigger_result.terminal_outcome,
            observed_state="UNKNOWN",
            now=latest.observed_at,
        )
        self._sleep(10.0)
        try:
            verification = self.collect(count=4)
        except (AgyError, OSError, HistoryStateError):
            self.history.transition_trigger(
                attempt.attempt_id, "failed_guarded",
                outcome="verification_unavailable", observed_state="UNKNOWN",
                now=latest.observed_at,
            )
            return ProviderOperationResult("VERIFICATION_UNAVAILABLE", state, True)
        verification_classification = classify([_group_snapshot(item) for item in verification])
        verified_report = self._verify_window(
            verification, trigger_result.submitted_at, verification_classification
        )
        if verified_report is not None and trigger_result.stream is not None and trigger_result.stream.terminal_outcome == "headless_success":
            self.history.transition_trigger(
                attempt.attempt_id, "verified", outcome="anchor_verified",
                observed_state="ANCHORED",
                now=verification[-1].observed_at,
            )
            verified_state = _state_from_snapshot(
                _group_snapshot(verification[-1]), installed=True,
                runtime_identity=self.runtime.identity,
                runtime_version=self.runtime.version,
                report=verification[-1], last_action="ANCHOR_VERIFIED",
                classification_state=verification_classification.state,
            )
            return ProviderOperationResult("ANCHOR_VERIFIED", verified_state, True)
        if verified_report is not None:
            self.history.transition_trigger(
                attempt.attempt_id, "failed_guarded",
                outcome="started_unqualified", observed_state="ANCHORED",
                now=verification[-1].observed_at,
            )
            verified_state = _state_from_snapshot(
                _group_snapshot(verification[-1]), installed=True,
                runtime_identity=self.runtime.identity,
                runtime_version=self.runtime.version,
                report=verification[-1], last_action="STARTED_UNQUALIFIED",
                classification_state=verification_classification.state,
            )
            return ProviderOperationResult("STARTED_UNQUALIFIED", verified_state, True)
        self.history.transition_trigger(
            attempt.attempt_id, "failed_guarded",
            outcome="anchor_not_verified", observed_state=group.state,
            now=verification[-1].observed_at,
        )
        failed_state = _state_from_snapshot(
            _group_snapshot(verification[-1]), installed=True,
            runtime_identity=self.runtime.identity,
            runtime_version=self.runtime.version,
            report=verification[-1], last_action="ANCHOR_NOT_VERIFIED",
            classification_state=verification_classification.state,
        )
        return ProviderOperationResult("ANCHOR_NOT_VERIFIED", failed_state, True)

    def _blocking_attempt(self, idempotency_key: str, mode: str, now: float) -> TriggerAttempt | None:
        attempts = self.history.trigger_attempts()
        if mode == "rollover":
            for attempt in attempts:
                if attempt.idempotency_key == idempotency_key and attempt.state != "failed_recoverable":
                    return attempt
            return None
        cutoff = now - BOOTSTRAP_COOLDOWN_SECONDS
        for attempt in attempts:
            if attempt.created_at >= cutoff and attempt.state != "failed_recoverable":
                return attempt
        return None

    def _verify_window(
        self,
        reports: list[AgyUsageReport],
        submitted_at: float | None,
        classification: Classification,
    ) -> AgyUsageReport | None:
        if submitted_at is None or getattr(classification, "state", None) != "ANCHORED":
            return None
        active = [
            report for report in reports
            if report.gemini.state == "ACTIVE" and report.gemini.five_hour is not None
        ]
        if not active:
            return None
        resets = [
            report.gemini.five_hour.reset_at
            for report in active
            if report.gemini.five_hour is not None and report.gemini.five_hour.reset_at is not None
        ]
        if not resets or max(resets) - min(resets) > 2:
            return None
        latest = reports[-1]
        reset = latest.gemini.five_hour.reset_at if latest.gemini.five_hour else None
        if reset is None:
            return None
        expected = submitted_at + 300.0 * 60.0
        if not (expected - 300.0 <= reset <= expected + 300.0):
            return None
        return latest

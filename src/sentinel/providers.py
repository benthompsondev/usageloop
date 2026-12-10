"""Narrow, presentation-safe provider adapters for the desktop app."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import time
from typing import Callable

from .app_state import ProviderViewState, preserve_verified_boundary
from .classifier import classify
from .diagnostics import ConnectionStatus
from .history import SafeHistory
from .monitoring import MonitoringSnapshot, TokenActivity
from .quota import select_five_hour, select_weekly
from .transport import (
    CodexNotFoundError, CodexOverrideError, CodexRuntimeChangedError, discover_codex_runtime,
)


ExecutableFinder = Callable[[], Path | None]
IdentityReader = Callable[[Path], str]
VersionReader = Callable[[Path], str | None]

ORIGINAL_USAGELOOP_RUNNING = "Original UsageLoop is running. Dual Codex automatic starts are paused."
CODEX_SCHEDULER_LOCK_UNAVAILABLE = "The Codex scheduler lock could not be checked."
CODEX_SCHEDULER_LOCK_BLOCKED = "CODEX_SCHEDULER_LOCK_BLOCKED"

LIGHTWEIGHT_MODEL_UNAVAILABLE_DETAIL = (
    "No supported lightweight trigger model and reasoning level are available. "
    "Automatic starts are paused. No Codex request was sent because UsageLoop "
    "will not use a higher-cost model. Check for updates because Codex's model "
    "lineup may have changed."
)


@dataclass(frozen=True)
class CompatibilityResult:
    compatible: bool
    status: str
    detail: str
    runtime_identity: str
    failure_category: str | None = None
    failure_stage: str | None = None

    @classmethod
    def from_capabilities(
        cls,
        *,
        runtime_identity: str,
        initialized: bool,
        rate_limits_available: bool | None,
        model_catalog_available: bool,
        suitable_model_available: bool,
    ) -> "CompatibilityResult":
        checks = (
            initialized,
            rate_limits_available is True,
            model_catalog_available,
            suitable_model_available,
        )
        if all(checks):
            return cls(
                True,
                "Waiting",
                "Compatibility check passed. The guarded Codex path will be used.",
                runtime_identity,
            )
        if initialized and rate_limits_available is True and model_catalog_available and not suitable_model_available:
            return cls(
                False,
                "Needs attention",
                LIGHTWEIGHT_MODEL_UNAVAILABLE_DETAIL,
                runtime_identity,
            )
        return cls(
            False,
            "Needs attention",
            "Codex capabilities were missing or ambiguous, so automatic actions are paused.",
            runtime_identity,
        )


class CodexProvider:
    provider_id = "codex"
    display_name = "Codex"

    def __init__(
        self,
        *,
        history: SafeHistory | None = None,
        executable_finder: ExecutableFinder | None = None,
        identity_reader: IdentityReader | None = None,
        version_reader: VersionReader | None = None,
        capability_probe: Callable[[], CompatibilityResult] | None = None,
        operation_runner: object | None = None,
        automation_gate: Callable[[], bool] | None = None,
        now: Callable[[], float] = time.time,
    ):
        self.history = history or SafeHistory()
        self._find = executable_finder
        self._identity = identity_reader or file_runtime_identity
        self._version = version_reader
        self._probe = capability_probe
        self._runner = operation_runner
        self._automation_gate = automation_gate
        self._now = now

    def detect(self) -> ProviderViewState:
        state = self._detect_ungated()
        return replace(state, automation_block_reason=self._automation_block_reason())

    def _automation_block_reason(self) -> str | None:
        try:
            if self._automation_gate is not None and not self._automation_gate():
                return ORIGINAL_USAGELOOP_RUNNING
        except OSError:
            return CODEX_SCHEDULER_LOCK_UNAVAILABLE
        return None

    def _detect_ungated(self) -> ProviderViewState:
        runtime = None
        try:
            if self._find is None:
                runtime = discover_codex_runtime()
                executable = runtime.executable
            else:
                executable = self._find()
        except (CodexNotFoundError, CodexOverrideError) as exc:
            return replace(
                ProviderViewState.waiting(self.provider_id, self.display_name, installed=False),
                automation_supported=False,
                detail=str(exc),
                runtime_discovery="Explicit override" if isinstance(exc, CodexOverrideError) else None,
            )
        if executable is None:
            return ProviderViewState.waiting(
                self.provider_id, self.display_name, installed=False
            )
        state = ProviderViewState.waiting(
            self.provider_id,
            self.display_name,
            installed=True,
            runtime_identity=self._identity(executable),
        )
        state = replace(
            state,
            runtime_version=self._version(executable) if self._version else runtime.version if runtime else None,
            runtime_discovery=runtime.diagnostic if runtime else None,
            runtime_discovery_warning="; ".join(runtime.skipped) if runtime and runtime.skipped else None,
        )
        snapshots = self.history.load_recent(now=self._now(), limit=4)
        if not snapshots:
            return state
        classification = classify(snapshots)
        latest = snapshots[-1]
        selected = select_five_hour(latest).window
        weekly = select_weekly(latest)
        if selected is None:
            if classification.state == "ABSENT" and all(
                snapshot.valid_weekly_only for snapshot in snapshots
            ) and weekly is not None:
                return replace(
                    state, status="Waiting",
                    detail="Codex isn't reporting a five-hour window right now. There's no five-hour start to schedule.",
                    quota_state="ABSENT", quota_evidence="valid_weekly_only",
                    usage_checked_at=latest.observed_at,
                    weekly_used_percent=weekly.used_percent,
                    weekly_reset_at=weekly.resets_at,
                )
            return state
        status = {
            "ANCHORED": "Ready",
            "UNANCHORED": "Waiting",
            # Exhaustion is a real, conclusive quota state, not a permanent
            # compatibility or transport failure. Once its reset passes, the
            # scheduler must be allowed to re-read until Codex exposes the new
            # unanchored window.
            "EXHAUSTED": "Waiting",
        }.get(classification.state, "Needs attention")
        detail = {
            "ANCHORED": "The last verified five-hour window is ready.",
            "UNANCHORED": "The last check did not prove a fixed reset.",
            "EXHAUSTED": "The last check reported that this window was exhausted.",
        }.get(classification.state, "The last provider check was inconclusive.")
        return replace(
            state,
            status=status,
            detail=detail,
            reset_at=selected.resets_at,
            last_verified_at=latest.observed_at if classification.state == "ANCHORED" else None,
            used_percent=selected.used_percent,
            usage_checked_at=latest.observed_at,
            weekly_used_percent=weekly.used_percent if weekly else None,
            weekly_reset_at=weekly.resets_at if weekly else None,
            last_action=_latest_trigger_action(self.history),
            quota_state=classification.state,
        )

    def probe(self) -> CompatibilityResult:
        state = self.detect()
        identity = state.runtime_identity or "unavailable"
        if self._probe is not None:
            return self._probe()
        return self._operation_runner().probe(identity)

    def run_action(self, mode: str, *, current_state: ProviderViewState | None = None):
        state = self.detect()
        if current_state is not None and state.runtime_identity != current_state.runtime_identity:
            raise CodexRuntimeChangedError()
        if state.automation_block_reason is not None:
            from .provider_runtime import ProviderOperationResult
            return ProviderOperationResult(
                CODEX_SCHEDULER_LOCK_BLOCKED,
                replace(current_state or state, automation_block_reason=state.automation_block_reason),
                False,
            )
        identity = state.runtime_identity or "unavailable"
        result = self._operation_runner().run(mode, runtime_identity=identity)
        result_state = result.state
        if (
            result.outcome not in {"ALREADY_ANCHORED", "ANCHOR_VERIFIED"}
            and current_state is not None
            and current_state.reset_at is not None
            # A manual bootstrap check should refresh useful quota timing just
            # like Sync, including an exhausted window's future reset.
            and not (mode == "bootstrap" and result_state.quota_state in {"UNANCHORED", "EXHAUSTED"})
        ):
            # Sliding UNANCHORED resets are evidence for the classifier, not a
            # new authoritative countdown. Keep showing the last verified
            # boundary until post-trigger observations prove a replacement.
            result_state = replace(
                result_state,
                reset_at=current_state.reset_at,
                last_verified_at=current_state.last_verified_at,
            )
        return replace(
            result,
            state=_with_runtime_details(result_state, state),
        )

    def read_usage_snapshot(self, runtime_identity: str) -> MonitoringSnapshot:
        return self._operation_runner().read_usage_snapshot(runtime_identity)

    def check_connection(self, runtime_identity: str | None) -> ConnectionStatus:
        return self._operation_runner().check_connection(runtime_identity)

    def read_token_activity(self, runtime_identity: str) -> TokenActivity:
        return self._operation_runner().read_token_activity(runtime_identity)

    def sync_usage(self, *, current_state: ProviderViewState | None = None):
        detected = current_state if current_state is not None else self.detect()
        identity = detected.runtime_identity or "unavailable"
        result = self._operation_runner().sync(identity)
        if result.outcome == "SYNC_INCONCLUSIVE" and current_state is not None:
            synced_state = replace(
                current_state,
                status="Needs attention",
                detail=result.state.detail,
                runtime_identity=identity,
                runtime_version=detected.runtime_version,
                automation_supported=detected.automation_supported,
                quota_state=result.state.quota_state or "UNKNOWN",
                quota_evidence="inconclusive",
                usage_checked_at=(result.state.usage_checked_at
                                  if result.state.usage_checked_at is not None
                                  else current_state.usage_checked_at),
            )
        else:
            synced_state = replace(
                _with_runtime_details(result.state, detected),
                automation_supported=detected.automation_supported,
                last_action=(
                    current_state.last_action
                    if current_state is not None
                    else detected.last_action
                ),
            )
            if current_state is not None:
                synced_state = preserve_verified_boundary(current_state, synced_state)
        return replace(result, state=synced_state)

    def _operation_runner(self):
        if self._runner is None:
            from .provider_runtime import CodexOperationRunner

            self._runner = CodexOperationRunner(self.history)
        return self._runner


def _with_runtime_details(state: ProviderViewState, detected: ProviderViewState) -> ProviderViewState:
    return replace(
        state,
        runtime_version=detected.runtime_version,
        runtime_discovery=detected.runtime_discovery,
        runtime_discovery_warning=detected.runtime_discovery_warning,
    )


def file_runtime_identity(executable: Path) -> str:
    try:
        stat = executable.stat()
    except OSError:
        return "unavailable"
    return f"file:{stat.st_size}:{stat.st_mtime_ns}"


def _latest_trigger_action(history: SafeHistory) -> str | None:
    attempts = history.trigger_attempts()
    if not attempts:
        return None
    return {
        "reserved": "Preparing the next window",
        "launch_attempted": "Starting the next window",
        "request_possibly_sent": "Start outcome unclear; no retry",
        "verified": "Started and verified the next window",
        "failed_recoverable": "Start stopped before a request was sent",
        "failed_guarded": "Start not verified; no retry",
    }.get(attempts[-1].state)

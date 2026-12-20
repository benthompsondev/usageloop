"""Qt-independent application coordination and fail-closed state transitions."""

from __future__ import annotations

from dataclasses import replace
import sys
import time
import uuid
from typing import Iterable, Protocol, Collection, Mapping, Sequence

from .agy_schedule import AgySchedule
from .app_state import (
    AppSettings,
    AppStateStore,
    AutomationDecision,
    ProviderViewState,
    automation_decision,
    is_valid_daily_start_time,
    next_start,
    preserve_verified_boundary,
)
from .locales import CATALOGUES
from .monitoring import MonitoringSettings
from .providers import CompatibilityResult
from .schedule import SCHEDULE_MODES, WEEKLY, normalize_weekly_times


RECOVERY_INITIAL_SECONDS = 60
RECOVERY_MAX_SECONDS = 15 * 60
#: OpenAI has taken the five-hour limit away for weeks at a time. An hour is soon enough to see it return.
NO_LIMIT_SECONDS = 60 * 60
COMPATIBILITY_RETRY_DELAYS = (60, 120, 300, 600, 900)
COMPATIBILITY_EPISODE_SECONDS = 60 * 60
RECHECK_SECONDS = 60 * 60
#: Longer than any window that an unclear start could have opened.
UNCLEAR_START_SECONDS = 18_600
TRANSIENT_COMPATIBILITY_FAILURES = frozenset({"app_server_unavailable", "app_server_timeout"})
SIGN_IN_FAILURES = frozenset({"auth_unavailable", "authentication_unavailable"})
_LEGACY_START_ERROR = "The check stopped safely ({0}). Nothing was retried. See Settings for detail."
_LEGACY_TRANSIENT_DETAILS = frozenset(
    template.format(category)
    for template in (
        _LEGACY_START_ERROR,
        *(catalog.get(_LEGACY_START_ERROR, _LEGACY_START_ERROR) for catalog in CATALOGUES.values()),
    )
    for category in TRANSIENT_COMPATIBILITY_FAILURES | {"rate_limits_unavailable"}
)


class DetectingProvider(Protocol):
    provider_id: str

    def detect(self) -> ProviderViewState: ...


def detect_provider(provider: DetectingProvider) -> ProviderViewState:
    """Read local state without mutating controller state."""
    try:
        return provider.detect()
    except Exception:
        return ProviderViewState(
            provider.provider_id, provider.provider_id.title(), False, False,
            "Needs attention", "Provider detection failed safely.",
        )


class ErrorHistory(Protocol):
    def record_error(self, category: str) -> None: ...


class ApplicationController:
    def __init__(
        self,
        providers: Iterable[DetectingProvider],
        store: AppStateStore,
        *,
        error_history: ErrorHistory | None = None,
    ):
        self.providers = {provider.provider_id: provider for provider in providers}
        self.store = store
        self.error_history = error_history
        self.settings = AppSettings()
        self.states: dict[str, ProviderViewState] = {}
        self.persistence_error: str | None = None

    def detect_local_states(self) -> dict[str, ProviderViewState]:
        return {key: detect_provider(provider) for key, provider in self.providers.items()}

    def start(self, detected_states: Mapping[str, ProviderViewState] | None = None) -> None:
        self.settings = self.store.load()
        active_provider_ids = set(self.providers)
        self.settings = replace(
            self.settings,
            compatible_runtime_identities={
                key: value
                for key, value in (self.settings.compatible_runtime_identities or {}).items()
                if key in active_provider_ids
            },
            checked_runtime_identities={
                key: value
                for key, value in (self.settings.checked_runtime_identities or {}).items()
                if key in active_provider_ids
            },
        )
        cached = self.store.load_provider_cache()
        checked = dict(self.settings.checked_runtime_identities)
        compatible = dict(self.settings.compatible_runtime_identities)
        detected: dict[str, ProviderViewState] = {}
        for provider_id, state in (
            self.detect_local_states() if detected_states is None else detected_states
        ).items():
            previous = cached.get(provider_id)
            if (
                previous is not None
                and state.installed
                and previous.runtime_identity == state.runtime_identity
            ):
                state = preserve_verified_boundary(previous, state)
                if _has_new_usage(previous, state):
                    same_evidence = _provider_evidence(state) == _provider_evidence(previous)
                    state = replace(
                        state,
                        last_action=previous.last_action,
                        automation_blocked_until=previous.automation_blocked_until,
                        compatibility_incident_id=previous.compatibility_incident_id,
                        compatibility_failure_category=previous.compatibility_failure_category,
                        compatibility_failure_origin=previous.compatibility_failure_origin,
                        compatibility_failure_stage=previous.compatibility_failure_stage,
                        compatibility_attempts=previous.compatibility_attempts,
                        compatibility_started_at=previous.compatibility_started_at,
                        compatibility_next_retry_at=previous.compatibility_next_retry_at,
                        compatibility_notified=previous.compatibility_notified,
                        compatibility_blocked_notified=previous.compatibility_blocked_notified,
                        compatibility_terminal_notified=previous.compatibility_terminal_notified,
                        compatibility_blocked_opportunity=previous.compatibility_blocked_opportunity,
                        recovery_signature=(
                            previous.recovery_signature if same_evidence else None
                        ),
                        recovery_attempts=(
                            previous.recovery_attempts if same_evidence else 0
                        ),
                        recovery_not_before=(
                            previous.recovery_not_before if same_evidence else None
                        ),
                    )
                elif previous.retry_after_restart:
                    state = replace(
                        state,
                        reset_at=previous.reset_at,
                        last_verified_at=previous.last_verified_at,
                        used_percent=previous.used_percent,
                        usage_checked_at=previous.usage_checked_at,
                        weekly_used_percent=previous.weekly_used_percent,
                        weekly_reset_at=previous.weekly_reset_at,
                    )
                else:
                    state = replace(
                        previous,
                        installed=True,
                        runtime_version=state.runtime_version,
                        runtime_discovery=state.runtime_discovery,
                        runtime_discovery_warning=state.runtime_discovery_warning,
                        automation_supported=(
                            previous.automation_supported
                            if previous.compatibility_incident_id else state.automation_supported
                        ),
                    )
            if (
                state.installed and state.runtime_identity is not None
                and compatible.get(provider_id) == state.runtime_identity
                and previous is not None and previous.runtime_identity == state.runtime_identity
                and previous.status == "Needs attention"
                and previous.compatibility_incident_id is None
                and previous.detail in _LEGACY_TRANSIENT_DETAILS
            ):
                # The old worker error carried no send-phase evidence. Require
                # a fresh read-only check and leave all attempt guards intact.
                compatible.pop(provider_id)
                checked.pop(provider_id, None)
                state = replace(
                    state, status="Waiting", automation_supported=True,
                    detail="Detected. Waiting for a verified window.",
                    compatibility_failure_origin="unknown_start",
                )
            elif state.compatibility_incident_id is not None and state.status == "Checking":
                status = "Reconnecting" if state.compatibility_next_retry_at is not None else "Needs attention"
                state = replace(state, status=status)
            if (
                state.runtime_identity is not None
                and checked.get(provider_id) == state.runtime_identity
                and compatible.get(provider_id) != state.runtime_identity
            ):
                state = replace(
                    state,
                    automation_supported=False,
                    status=(state.status if state.compatibility_incident_id else "Needs attention"),
                    detail=(
                        previous.detail
                        if previous is not None
                        else "Provider compatibility could not be confirmed, so automation is paused."
                    ),
                )
            detected[provider_id] = state
        self.states = detected
        self.settings = replace(self.settings, checked_runtime_identities=checked,
                                compatible_runtime_identities=compatible,
                                # Saved before this existed, so count from now and never from the past.
                                schedule_set_at=self.settings.schedule_set_at or time.time())
        self._save()

    def set_automation_enabled(self, enabled: bool) -> bool:
        candidate = replace(
            self.settings,
            automation_enabled=bool(enabled),
            first_run_complete=True,
            automation_paused_until=(self.settings.automation_paused_until if enabled else None),
            schedule_set_at=time.time(),
        )
        previous_states = self.states
        if not enabled:
            self._stop_compatibility_retries()
        if self._save_settings(candidate):
            return True
        self.states = previous_states
        return False

    def pause_until_tomorrow(self, *, now: float) -> bool:
        if not self.settings.automation_enabled or self.settings.pause_active(now):
            return False
        target = self.settings.tomorrow_first_start(now)
        if target is None:
            return False
        previous_states = self.states
        self._stop_compatibility_retries()
        if self._save_settings(replace(self.settings, automation_paused_until=target)):
            return True
        self.states = previous_states
        return False

    def _stop_compatibility_retries(self) -> None:
        self.states = {
            provider_id: (replace(state, status="Needs attention",
                                  detail="Read-only recovery stopped. Recheck Codex when ready.",
                                  compatibility_next_retry_at=None)
                          if state.compatibility_next_retry_at is not None
                          or (state.compatibility_incident_id and state.status == "Checking")
                          else state)
            for provider_id, state in self.states.items()
        }

    def resume_automation(self) -> bool:
        # Removing a pause never turns the main automation switch on.
        return self._save_settings(replace(self.settings, automation_paused_until=None))

    def set_antigravity(self, enabled: bool, *, background: bool = False) -> bool:
        return self._save_settings(replace(self.settings, antigravity_enabled=enabled,
                                           antigravity_background=enabled and background,
                                           agy_schedule=(self.settings.agy_schedule if enabled
                                                         else self.settings.agy_schedule.paused())))

    def set_agy_schedule(self, schedule: AgySchedule) -> bool:
        if not self.settings.antigravity_enabled:
            return False
        return self._save_settings(replace(self.settings, agy_schedule=schedule))

    def set_claude(self, enabled: bool, *, background: bool = False) -> bool:
        schedule = self.settings.claude_schedule
        return self._save_settings(replace(self.settings, claude_enabled=enabled,
                                           claude_background=enabled and background,
                                           claude_schedule=schedule if enabled else schedule.paused()))

    def set_claude_schedule(self, schedule: AgySchedule) -> bool:
        if not self.settings.claude_enabled:
            return False
        return self._save_settings(replace(self.settings, claude_schedule=schedule))

    def set_monitoring(self, settings: MonitoringSettings) -> bool:
        return self._save_settings(replace(self.settings, monitoring=settings))

    def set_welcome_seen(self) -> bool:
        return self._save_settings(replace(self.settings, welcome_seen=True))

    def set_start_with_windows(self, enabled: bool) -> bool:
        return self._save_settings(
            replace(self.settings, start_with_windows=bool(enabled))
        )

    def set_schedule_mode(self, mode: str) -> bool:
        if mode not in SCHEDULE_MODES:
            raise ValueError(f"unsupported schedule mode: {mode}")
        weekly_times = self.settings.weekly_start_times
        if mode == WEEKLY and weekly_times is None:
            weekly_times = (
                (self.settings.daily_start_hour, self.settings.daily_start_minute),
            ) * 7
        return self._save_settings(
            replace(
                self.settings,
                schedule_mode=mode,
                weekly_start_times=weekly_times,
                schedule_set_at=time.time(),
            )
        )

    def set_daily_start_time(self, hour: int, minute: int) -> bool:
        if not is_valid_daily_start_time(hour, minute):
            raise ValueError("daily start time requires integer hour and minute values")
        return self._save_settings(
            replace(
                self.settings,
                daily_start_hour=hour,
                daily_start_minute=minute,
                schedule_set_at=time.time(),
            )
        )

    def set_weekly_start_times(
        self, values: Sequence[tuple[int, int]]
    ) -> bool:
        weekly_times = normalize_weekly_times(values)
        return self._save_settings(
            replace(self.settings, weekly_start_times=weekly_times, schedule_set_at=time.time())
        )

    def set_weekly_routine(self, values: Sequence[tuple[int, int]]) -> bool:
        """Choose the weekly routine and its times in one save."""
        return self._save_settings(replace(
            self.settings, schedule_mode=WEEKLY, weekly_start_times=normalize_weekly_times(values),
            schedule_set_at=time.time()))

    def decisions(self, *, now: float) -> dict[str, AutomationDecision]:
        if self.persistence_error is not None:
            return {
                provider_id: AutomationDecision(
                    "WAIT", "Local state could not be saved safely."
                )
                for provider_id in self.states
            }
        compatible = self.settings.compatible_runtime_identities or {}
        checked = self.settings.checked_runtime_identities or {}
        return {
            provider_id: automation_decision(
                self.settings.automation_enabled,
                state,
                now=now,
                compatible_runtime_identity=compatible.get(provider_id),
                checked_runtime_identity=checked.get(provider_id),
                schedule_mode=self.settings.schedule_mode,
                daily_hour=self.settings.daily_start_hour,
                daily_minute=self.settings.daily_start_minute,
                weekly_times=self.settings.weekly_start_times,
                paused_until=self.settings.automation_paused_until,
                schedule_set_at=self.settings.schedule_set_at,
            )
            for provider_id, state in self.states.items()
        }

    def refresh_local_states(self, *, exclude: Collection[str] = ()) -> None:
        """Refresh executable identity and local caches without provider traffic."""
        detections = {}
        for provider_id, provider in self.providers.items():
            if provider_id in exclude:
                continue
            try:
                detections[provider_id] = provider.detect()
            except Exception:
                continue
        self.apply_local_states(detections)

    def apply_local_states(self, detections: Mapping[str, ProviderViewState]) -> None:
        """Reconcile detected states on the controller's owning thread."""
        previous_states = dict(self.states)
        changed = False
        for provider_id, detected in detections.items():
            current = self.states.get(provider_id)
            if (current is None or current.runtime_identity != detected.runtime_identity
                    or not current.installed or not detected.installed):
                if current == detected:
                    continue
                self.states[provider_id] = detected
                changed = True
                continue
            detected = preserve_verified_boundary(current, detected)
            with_runtime_details = replace(
                current,
                runtime_version=detected.runtime_version,
                runtime_discovery=detected.runtime_discovery,
                runtime_discovery_warning=detected.runtime_discovery_warning,
            )
            if with_runtime_details != current:
                self.states[provider_id] = with_runtime_details
                changed = True
            if current.compatibility_incident_id and current.runtime_identity == detected.runtime_identity:
                continue
            if current.status == "Needs attention" and not current.automation_supported:
                continue
            if _has_new_usage(current, detected):
                same_evidence = _provider_evidence(detected) == _provider_evidence(current)
                self.states[provider_id] = replace(
                    detected,
                    automation_blocked_until=current.automation_blocked_until,
                    last_action=current.last_action,
                    recovery_signature=(
                        current.recovery_signature if same_evidence else None
                    ),
                    recovery_attempts=(
                        current.recovery_attempts if same_evidence else 0
                    ),
                    recovery_not_before=(
                        current.recovery_not_before if same_evidence else None
                    ),
                )
                changed = True
        if changed or self.persistence_error is not None:
            # A virus scanner or a full disk can block one save. Nothing starts until
            # a save works again, so keep trying.
            if not self._save():
                self.states = previous_states

    def apply_compatibility(
        self, provider_id: str, result: CompatibilityResult, *,
        now: float | None = None, explicit: bool = False,
        failure_origin: str | None = None,
        opportunity: bool = False,
    ) -> bool:
        current_time = time.time() if now is None else now
        previous_settings = self.settings
        previous_state = self.states[provider_id]
        state = self.states[provider_id]
        if result.runtime_identity != state.runtime_identity:
            return False
        if not (explicit or opportunity or result.compatible) and state.compatibility_attempts >= 6:
            return False
        incident_id = None if explicit else state.compatibility_incident_id
        if not result.compatible and incident_id is None:
            incident_id = uuid.uuid4().hex
        attempts = (min(state.compatibility_attempts + 1, 6)
                    if incident_id == state.compatibility_incident_id else 1)
        started = (state.compatibility_started_at
                   if incident_id == state.compatibility_incident_id and state.compatibility_started_at is not None
                   else current_time)
        category = result.failure_category or "capability_unavailable"
        origin = failure_origin or state.compatibility_failure_origin
        retryable = _can_recover(category, result.failure_stage, origin)
        next_retry = None
        if (not opportunity and not result.compatible and retryable and self.settings.automation_enabled
                and not self.settings.pause_active(current_time)
                and attempts <= len(COMPATIBILITY_RETRY_DELAYS)
                and current_time < started + COMPATIBILITY_EPISODE_SECONDS):
            candidate = current_time + COMPATIBILITY_RETRY_DELAYS[attempts - 1]
            if candidate < started + COMPATIBILITY_EPISODE_SECONDS:
                next_retry = candidate
        detail = result.detail
        if next_retry is not None:
            detail = "Codex is temporarily unavailable. UsageLoop is retrying read-only checks."
        elif (not result.compatible and retryable and self.settings.automation_enabled
              and not self.settings.pause_active(current_time) and attempts > 1):
            detail = "Codex did not reconnect in the retry window. Recheck it when ready."
        checked = dict(self.settings.checked_runtime_identities or {})
        checked[provider_id] = result.runtime_identity
        compatible = dict(self.settings.compatible_runtime_identities or {})
        if result.compatible:
            compatible[provider_id] = result.runtime_identity
        elif compatible.get(provider_id) == result.runtime_identity:
            compatible.pop(provider_id, None)
        self.settings = replace(
            self.settings,
            compatible_runtime_identities=compatible,
            checked_runtime_identities=checked,
        )
        self.states[provider_id] = replace(
            state,
            automation_supported=result.compatible,
            status=(result.status if result.compatible else
                    "Reconnecting" if next_retry is not None else "Needs attention"),
            detail=detail,
            runtime_identity=result.runtime_identity,
            compatibility_incident_id=None if result.compatible else incident_id,
            compatibility_failure_category=None if result.compatible else category,
            compatibility_failure_origin=None if result.compatible else origin,
            compatibility_failure_stage=None if result.compatible else result.failure_stage,
            compatibility_attempts=0 if result.compatible else attempts,
            compatibility_started_at=None if result.compatible else started,
            compatibility_next_retry_at=next_retry,
            compatibility_last_opportunity_check_at=(
                None if result.compatible or incident_id != state.compatibility_incident_id
                else state.compatibility_last_opportunity_check_at
            ),
            compatibility_notified=(False if result.compatible or incident_id != state.compatibility_incident_id
                                    else state.compatibility_notified),
            compatibility_blocked_notified=(False if result.compatible or incident_id != state.compatibility_incident_id
                                            else state.compatibility_blocked_notified),
            compatibility_terminal_notified=(False if result.compatible or incident_id != state.compatibility_incident_id
                                             else state.compatibility_terminal_notified),
            compatibility_blocked_opportunity=(None if result.compatible or incident_id != state.compatibility_incident_id
                                               else state.compatibility_blocked_opportunity),
        )
        if self._save():
            event = ("recovered" if result.compatible and state.compatibility_incident_id else
                     "retry" if not result.compatible and attempts > 1 else
                     "failed" if not result.compatible else None)
            if event is not None:
                if not self._record_compatibility_event(
                    state.compatibility_incident_id if event == "recovered" else incident_id,
                    result.runtime_identity,
                    state.compatibility_failure_category if event == "recovered" else category,
                    event, current_time, attempts, next_retry,
                ):
                    return False
            return True
        self.settings = previous_settings
        self.states[provider_id] = previous_state
        return False

    def expire_compatibility(self, *, now: float) -> list[str]:
        if not self.settings.automation_enabled or self.settings.pause_active(now):
            return []
        exhausted: list[str] = []
        for provider_id, state in list(self.states.items()):
            if (state.compatibility_next_retry_at is None or state.compatibility_started_at is None
                    or now < state.compatibility_started_at + COMPATIBILITY_EPISODE_SECONDS):
                continue
            applied = replace(state, status="Needs attention",
                              detail="Codex did not reconnect in the retry window. Recheck it when ready.",
                              compatibility_next_retry_at=None)
            if self.update_provider_state(applied) and self._record_compatibility_event(
                state.compatibility_incident_id, state.runtime_identity,
                state.compatibility_failure_category, "exhausted", now,
                state.compatibility_attempts, None,
            ):
                exhausted.append(provider_id)
        return exhausted

    def claim_recovery_opportunity(self, provider_id: str, *, now: float) -> bool:
        """Whether to make one read-only check now, after the quick retries ran out.

        Once an hour, and only while a start is due or no window is known yet. So
        an outage or a sign-out delays a start instead of losing it.
        """
        state = self.states[provider_id]
        if (
            self.persistence_error is not None or not self.settings.automation_enabled
            or self.settings.pause_active(now) or not state.installed
            or state.compatibility_incident_id is None or state.compatibility_next_retry_at is not None
            or state.compatibility_started_at is None
            or not _can_recheck_later(state, now)
        ):
            return False
        last_check = max(state.compatibility_started_at + COMPATIBILITY_EPISODE_SECONDS,
                         state.compatibility_last_opportunity_check_at or 0)
        if now < last_check + RECHECK_SECONDS:
            return False
        try:
            summary = next_start(self.settings, state, now=now)
        except (OSError, OverflowError, ValueError):
            return False
        if summary is not None and not summary.due:
            return False
        # Claim before queuing. Restarts and repeated polls cannot replay it.
        return self.update_provider_state(replace(state, compatibility_last_opportunity_check_at=now))

    def record_blocked_opportunity(self, provider_id: str, *, now: float) -> bool:
        state = self.states[provider_id]
        if (not self.settings.automation_enabled or self.settings.pause_active(now)
                or state.compatibility_incident_id is None):
            return False
        try:
            summary = next_start(self.settings, state, now=now)
        except (OSError, OverflowError, ValueError):
            return False
        if summary is None or not summary.due or summary.next_action_at is None:
            return False
        key = f"{self.settings.schedule_mode}:{int(summary.next_action_at)}"
        if key == state.compatibility_blocked_opportunity:
            return False
        if not self._record_compatibility_event(
            state.compatibility_incident_id, state.runtime_identity,
            state.compatibility_failure_category, "blocked_start", now,
            state.compatibility_attempts, state.compatibility_next_retry_at,
            opportunity_at=summary.next_action_at,
        ):
            return False
        return self.update_provider_state(replace(state, compatibility_blocked_opportunity=key))

    def mark_compatibility_notified(self, provider_id: str, *, kind: str) -> bool:
        state = self.states[provider_id]
        if kind not in {"blocked", "terminal"}:
            raise ValueError("Unsupported compatibility notification kind.")
        if (state.compatibility_incident_id is None
                or (kind == "blocked" and state.compatibility_blocked_notified)
                or (kind == "terminal" and state.compatibility_terminal_notified)):
            return False
        return self.update_provider_state(replace(
            state, compatibility_notified=True,
            compatibility_blocked_notified=(kind == "blocked" or state.compatibility_blocked_notified),
            compatibility_terminal_notified=(kind == "terminal" or state.compatibility_terminal_notified),
        ))

    def _record_compatibility_event(self, incident_id, runtime_identity, category,
                                    event, now, attempts, next_retry, opportunity_at=None) -> bool:
        if self.error_history is None or not hasattr(self.error_history, "record_compatibility_event"):
            return True
        try:
            self.error_history.record_compatibility_event(
                incident_id=incident_id, runtime_identity=runtime_identity,
                category=category, event=event, now=now, attempts=attempts,
                next_retry_at=next_retry, opportunity_at=opportunity_at,
            )
        except (OSError, RuntimeError):
            self.persistence_error = "history_write_failed"
            return False
        return True

    def update_provider_state(self, state: ProviderViewState) -> bool:
        previous = self.states.get(state.provider_id)
        self.states[state.provider_id] = state
        if self._save():
            return True
        if previous is None:
            self.states.pop(state.provider_id, None)
        else:
            self.states[state.provider_id] = previous
        return False

    def apply_sync_result(self, state: ProviderViewState) -> bool:
        current = self.states.get(state.provider_id)
        if current is None or current.runtime_identity != state.runtime_identity:
            return False
        state = preserve_verified_boundary(current, state)
        if current.compatibility_incident_id is not None:
            state = replace(
                current,
                reset_at=state.reset_at,
                last_verified_at=state.last_verified_at,
                used_percent=state.used_percent,
                usage_checked_at=state.usage_checked_at,
                weekly_used_percent=state.weekly_used_percent,
                weekly_reset_at=state.weekly_reset_at,
                quota_state=state.quota_state,
                quota_evidence=state.quota_evidence,
            )
        return self.update_provider_state(state)

    def apply_operation_result(
        self,
        outcome: str,
        state: ProviderViewState,
        *,
        now: float,
    ) -> ProviderViewState:
        """Persist a chain result with a bounded read-only recovery cadence."""
        from .provider_runtime import chain_outcome_policy

        policy = chain_outcome_policy(outcome)
        if not policy.read_only_recovery:
            applied = replace(
                state,
                recovery_signature=None,
                recovery_attempts=0,
                recovery_not_before=None,
            )
        else:
            signature = _recovery_signature(outcome, state)
            previous = self.states.get(state.provider_id)
            attempts = (
                previous.recovery_attempts + 1
                if previous is not None
                and previous.recovery_signature == signature
                else 1
            )
            no_limit = state.quota_state == "ABSENT" and state.quota_evidence == "valid_weekly_only"
            delay = min(
                NO_LIMIT_SECONDS if no_limit else RECOVERY_MAX_SECONDS,
                RECOVERY_INITIAL_SECONDS * (2 ** (attempts - 1)),
            )
            applied = replace(
                state,
                recovery_signature=signature,
                recovery_attempts=attempts,
                recovery_not_before=float(now) + delay,
            )
        if self.update_provider_state(applied):
            return applied
        return self.states.get(state.provider_id, applied)

    def _save_settings(self, candidate: AppSettings) -> bool:
        previous = self.settings
        self.settings = candidate
        if self._save():
            return True
        self.settings = previous
        return False

    def _save(self) -> bool:
        try:
            self.store.save(self.settings, self.states)
        # OSError covers the filesystem path. RuntimeError covers an explicit
        # storage-backend failure without hiding programming errors such as
        # AttributeError, AssertionError, or NameError.
        except (OSError, RuntimeError):
            if self.persistence_error is None:
                self._record_persistence_error()
            self.persistence_error = "state_write_failed"
            return False
        self.persistence_error = None
        return True

    def _record_persistence_error(self) -> None:
        if self.error_history is not None:
            try:
                self.error_history.record_error("state_write_failed")
                return
            except Exception:
                pass
        try:
            if sys.stderr is not None:
                print("UsageLoop: state_write_failed", file=sys.stderr)
        except Exception:
            pass


def _can_recover(category: str | None, stage: str | None, origin: str | None) -> bool:
    return origin != "unknown_start" and (
        category in TRANSIENT_COMPATIBILITY_FAILURES
        or (category == "rate_limits_unavailable" and stage == "quota_read")
    )


def _can_recheck_later(state: ProviderViewState, now: float) -> bool:
    """Whether a later read-only check can clear this problem.

    It sends nothing. Signing back in fixes a sign-in problem, and an unclear
    start stops mattering once any window it opened is over. The history guard
    still decides whether a start may follow.
    """
    if state.compatibility_failure_origin == "unknown_start":
        return now >= state.compatibility_started_at + UNCLEAR_START_SECONDS
    return (state.compatibility_failure_category in SIGN_IN_FAILURES
            or _can_recover(state.compatibility_failure_category, state.compatibility_failure_stage,
                            state.compatibility_failure_origin))


def _has_new_usage(previous: ProviderViewState, detected: ProviderViewState) -> bool:
    if previous.compatibility_incident_id or detected.usage_checked_at is None:
        return False
    if previous.usage_checked_at is None or detected.usage_checked_at > previous.usage_checked_at:
        return True
    if detected.usage_checked_at != previous.usage_checked_at:
        return False
    # Older versions saved these known, safe outcomes as stranded cached states.
    return (
        (detected.quota_state == "EXHAUSTED" and previous.quota_state is None)
        or (
            previous.status == "Needs attention"
            and previous.last_action == "Trigger Not Sent"
            and previous.detail == "Codex did not launch, so this opportunity remains recoverable."
            and detected.status != "Needs attention"
        )
    )


def _recovery_signature(outcome: str, state: ProviderViewState) -> str:
    values = (
        outcome,
        state.quota_state,
        state.reset_at,
        state.used_percent,
        state.weekly_used_percent,
        state.weekly_reset_at,
    )
    return "|".join("" if value is None else str(value) for value in values)


def _provider_evidence(state: ProviderViewState) -> tuple[object, ...]:
    return (
        state.quota_state,
        state.reset_at,
        state.used_percent,
        state.weekly_used_percent,
        state.weekly_reset_at,
    )

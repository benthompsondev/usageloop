"""Turn internal state into a health summary a non-technical user can read.

Pure functions only, so the wording and the status decisions can be tested
without a running Qt application. The Settings page renders these rows as badges
and keeps the raw technical text behind an expander.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import math
import re
from typing import Mapping, Sequence

from .app_state import AppSettings, ProviderViewState
from .host import is_windows, platform_label
from .product import PRODUCT




@dataclass(frozen=True)
class HealthRow:
    label: str
    status: str
    tone: str
    detail: str


class ConnectionStatus(Enum):
    CONNECTED = "connected"
    NOT_FOUND = "not_found"
    INVALID_OVERRIDE = "invalid_override"
    RUNTIME_CHANGED = "runtime_changed"
    SERVER_UNAVAILABLE = "server_unavailable"
    SERVER_TIMEOUT = "server_timeout"
    SIGN_IN_REQUIRED = "sign_in_required"
    UNSUPPORTED = "unsupported"
    ALLOWANCE_UNAVAILABLE = "allowance_unavailable"


_CONNECTION_ERRORS = {
    "app_server_unavailable": ConnectionStatus.SERVER_UNAVAILABLE,
    "auth_unavailable": ConnectionStatus.SIGN_IN_REQUIRED,
    "rate_limits_unavailable": ConnectionStatus.ALLOWANCE_UNAVAILABLE,
    "codex_not_found": ConnectionStatus.NOT_FOUND,
    "codex_override_invalid": ConnectionStatus.INVALID_OVERRIDE,
    "codex_runtime_changed": ConnectionStatus.RUNTIME_CHANGED,
    "app_server_timeout": ConnectionStatus.SERVER_TIMEOUT,
    "authentication_unavailable": ConnectionStatus.SIGN_IN_REQUIRED,
    "protocol_unsupported": ConnectionStatus.UNSUPPORTED,
}


def connection_failure(category: str, *, server_responded: bool) -> ConnectionStatus:
    fallback = (ConnectionStatus.ALLOWANCE_UNAVAILABLE if server_responded
                else ConnectionStatus.SERVER_UNAVAILABLE)
    return _CONNECTION_ERRORS.get(category, fallback)


def describe_failure(category: str | None) -> tuple[str, str] | None:
    """What stopped a scheduled start and how to fix it, when that is known."""
    status = _CONNECTION_ERRORS.get(category)
    return describe_connection(status) if status is not None else None


def describe_connection(status: ConnectionStatus) -> tuple[str, str]:
    """Use fixed copy so provider messages and paths never enter the UI."""
    return {
        ConnectionStatus.CONNECTED: (
            "Connected", "Codex responded and returned allowance data.",
        ),
        ConnectionStatus.NOT_FOUND: (
            "ChatGPT or Codex not found", "Install the ChatGPT desktop app or Codex, then check again.",
        ),
        ConnectionStatus.INVALID_OVERRIDE: (
            "Codex path needs attention", "Fix or clear the explicit Codex executable override, then reopen UsageLoop.",
        ),
        ConnectionStatus.RUNTIME_CHANGED: (
            "Codex changed", "Wait for UsageLoop to detect the updated runtime, then check again.",
        ),
        ConnectionStatus.SERVER_UNAVAILABLE: (
            "Codex didn’t respond", "Open ChatGPT or Codex to check that it starts, then try again.",
        ),
        ConnectionStatus.SERVER_TIMEOUT: (
            "Codex didn’t respond in time", "Try again. If it keeps timing out, check that Codex opens and can connect.",
        ),
        ConnectionStatus.SIGN_IN_REQUIRED: (
            "Sign-in needed", "Sign in to the ChatGPT desktop app or Codex on this PC, then check again.",
        ),
        ConnectionStatus.UNSUPPORTED: (
            "Usage protocol not supported", "Update Codex and UsageLoop, then check again.",
        ),
        ConnectionStatus.ALLOWANCE_UNAVAILABLE: (
            "Allowance unavailable", "Codex responded without usable allowance data. Check Usage & billing in Codex.",
        ),
    }[status]


def provider_health(
    state: ProviderViewState,
    *,
    automation_enabled: bool,
    compatible_identity: str | None,
    now: float,
) -> HealthRow:
    """Describe one provider in the words a normal user would use."""
    if not state.installed:
        return HealthRow(
            state.display_name,
            "Not found",
            "neutral",
            (
                f"{state.display_name} is not installed on this PC, so it is being skipped."
                if is_windows()
                else f"{state.display_name} was not found in $CODEX_HOME, in a Codex "
                "desktop installation, or on PATH, so it is being skipped."
            ),
        )
    if state.status == "Needs attention":
        return HealthRow(
            state.display_name,
            "Needs attention",
            "error",
            "A check stopped early. Nothing was retried. Technical details has the reason.",
        )
    if not state.automation_supported:
        return HealthRow(
            state.display_name,
            "Paused",
            "warning",
            "This version could not be confirmed as compatible, so automation is paused for it.",
        )
    if state.status == "Starting":
        return HealthRow(
            state.display_name, "Checking", "info", "A safe check is running right now."
        )
    if state.reset_at is not None and state.reset_at > now:
        return HealthRow(
            state.display_name,
            "Ready",
            "success",
            "A five-hour window is open and counting down.",
        )
    if not automation_enabled:
        return HealthRow(
            state.display_name,
            "Detected",
            "neutral",
            "Installed and detected. Turn the main switch on to have windows kept ready.",
        )
    if state.usage_checked_at is None:
        return HealthRow(
            state.display_name,
            "Not checked",
            "info",
            "No five-hour window reading has been captured yet.",
        )
    if compatible_identity is not None and compatible_identity == state.runtime_identity:
        return HealthRow(
            state.display_name,
            "Waiting",
            "info",
            "Detected and compatible. Waiting for a safe moment to start a window.",
        )
    return HealthRow(
        state.display_name,
        "Waiting",
        "info",
        "Detected. Compatibility is checked before anything is sent.",
    )


def automation_health(settings: AppSettings) -> HealthRow:
    if settings.automation_enabled:
        return HealthRow(
            "Automation",
            "On",
            "success",
            "The Codex reset clock is maintained using one minimal guarded request after rollover.",
        )
    return HealthRow(
        "Automation",
        "Off",
        "neutral",
        "No Codex request is sent while this is off.",
    )


def codex_installation_health(state: ProviderViewState) -> HealthRow:
    if not state.installed:
        return HealthRow("Codex installed", "Not found", "error", "Install and sign in to Codex before enabling automation.")
    if state.status == "Needs attention" or not state.automation_supported:
        return HealthRow("Codex installed", "Check needed", "error", "The current Codex capabilities could not be confirmed safely.")
    return HealthRow("Codex installed", "Detected", "success", "The local Codex executable is available.")


def five_hour_health(state: ProviderViewState, *, now: float) -> HealthRow:
    if state.reset_at is None:
        return HealthRow("5-hour window", "Not verified", "neutral", "No fixed five-hour reset has been verified yet.")
    if state.reset_at > now and state.status == "Ready":
        return HealthRow("5-hour window", "Clock running", "success", f"Last-known usage is {state.used_percent:g}% used." if state.used_percent is not None else "A fixed reset is counting down locally.")
    return HealthRow("5-hour window", "Waiting", "info", "The previous reset boundary has passed or is not currently anchored.")


def weekly_health(state: ProviderViewState) -> HealthRow:
    if state.weekly_used_percent is None:
        return HealthRow("Weekly allowance", "Not checked", "neutral", "No unique official weekly Codex window is cached. Automatic starts still fail closed without one.")
    if state.weekly_used_percent >= 99:
        return HealthRow("Weekly allowance", "Protected", "error", f"{state.weekly_used_percent:g}% used. UsageLoop will not start a window.")
    return HealthRow("Weekly allowance", "Safe", "success", f"Last-known usage is {state.weekly_used_percent:g}% used. This is checked before a start.")


def local_state_health(
    *,
    state_file_exists: bool,
    newest_observation_at: float | None,
    now: float,
    persistence_error: bool = False,
) -> HealthRow:
    if persistence_error:
        return HealthRow(
            "Local state",
            "Needs attention",
            "error",
            "A setting could not be saved. Automatic starts are paused until local state can be written again.",
        )
    if not state_file_exists:
        return HealthRow(
            "Local state",
            "Not saved yet",
            "neutral",
            "Nothing has been saved on this PC yet. That is normal on a first run.",
        )
    if newest_observation_at is None:
        return HealthRow(
            "Local state",
            "Healthy",
            "success",
            "Saved on this PC and readable. No provider readings stored yet.",
        )
    return HealthRow(
        "Local state", "Healthy", "success", "Saved and readable on this PC."
    )


def startup_health(enabled: bool) -> HealthRow:
    label = f"{platform_label()} startup"
    if enabled:
        return HealthRow(
            label,
            "Enabled",
            "success",
            f"{PRODUCT.display_name} opens in the tray when you sign in.",
        )
    return HealthRow(
        label,
        "Disabled",
        "neutral",
        f"{PRODUCT.display_name} only runs when you open it.",
    )


def build_health_rows(
    states: Mapping[str, ProviderViewState],
    settings: AppSettings,
    *,
    startup_enabled: bool,
    state_file_exists: bool,
    now: float,
    persistence_error: bool = False,
) -> tuple[HealthRow, ...]:
    state = states.get("codex") or ProviderViewState.waiting("codex", "Codex", installed=False)
    rows = [codex_installation_health(state), five_hour_health(state, now=now), weekly_health(state)]
    observations = [
        state.usage_checked_at
        for state in states.values()
        if state.usage_checked_at is not None
    ]
    rows.append(automation_health(settings))
    rows.append(
        local_state_health(
            state_file_exists=state_file_exists,
            newest_observation_at=max(observations) if observations else None,
            now=now,
            persistence_error=persistence_error,
        )
    )
    rows.append(startup_health(startup_enabled))
    return tuple(rows)


def overall_summary(
    rows: tuple[HealthRow, ...], *, automation_enabled: bool = False
) -> HealthRow:
    """One line for the top of the card, so the page answers itself at a glance.

    "All good" is reserved for a state that actually earned it. An app that is
    merely installed correctly says so instead, because claiming success before
    anything has been verified is the kind of thing people stop trusting.
    """
    if any(row.tone == "error" for row in rows):
        return HealthRow(
            "Overall",
            "Needs attention",
            "error",
            "Something needs a look. The rows below say which part.",
        )
    if any(row.tone == "warning" for row in rows):
        return HealthRow(
            "Overall",
            "Mostly fine",
            "warning",
            "Everything is running, but one thing is worth checking.",
        )
    if not automation_enabled:
        return HealthRow(
            "Overall",
            "Setup OK",
            "info",
            f"{PRODUCT.display_name} is installed correctly. Turn automation on when you are ready.",
        )
    if not any(row.status == "Clock running" for row in rows):
        return HealthRow(
            "Overall",
            "Setup OK",
            "info",
            "Automation is on. Nothing has been verified yet, so there is nothing to report.",
        )
    return HealthRow(
        "Overall", "All good", "success", "The Codex reset clock is running. Nothing needs you."
    )


def technical_summary(
    states: Mapping[str, ProviderViewState],
    settings: AppSettings,
    *,
    app_version: str = PRODUCT.version,
    persistence_error: bool = False,
    compatibility_events: Sequence[Mapping[str, object]] = (),
    now: float | None = None,
) -> str:
    """The raw detail, kept for troubleshooting and for the copy button.

    Deliberately excludes prompts, responses, credentials, and account identity,
    because this text is meant to be pasted into a bug report.
    """
    compatible = settings.compatible_runtime_identities or {}
    now = datetime.now().timestamp() if now is None else now
    local_data = (
        rf"%LOCALAPPDATA%\{PRODUCT.app_data_folder}"
        if is_windows()
        else "${XDG_STATE_HOME:-~/.local/state}/" + PRODUCT.app_data_folder.lower()
    )
    lines = [
        f"{PRODUCT.display_name} {app_version} on {platform_label()}",
        f"Local data: {local_data}",
        f"Local state: {'Needs attention' if persistence_error else 'Healthy'}",
        "",
        "Codex support",
        f"  Discovery: {_discovery_order()}",
        "  Observation: local app-server account/rateLimits/read",
        "  Start: ephemeral thread/start + turn/start with read-only sandbox",
        "  Verification: repeated fixed-reset observations are authoritative",
    ]
    for provider_id, state in states.items():
        version = state.runtime_version or "version unavailable"
        if state.compatibility_failure_origin == "pre_send":
            compatibility = "recheck required after a pre-send failure"
        elif state.compatibility_failure_origin == "unknown_start":
            compatibility = "recheck required after an unconfirmed start"
        elif state.compatibility_failure_category:
            compatibility = "failed"
        elif not state.automation_supported:
            compatibility = "not applicable"
        elif state.runtime_identity is not None and compatible.get(provider_id) == state.runtime_identity:
            compatibility = "passed"
        else:
            compatibility = "not confirmed"
        quota_reading, refresh_needed = _quota_reading(state, now)
        check, unconfirmed = _check_status(state)
        next_action = _safe_next_action(
            state, settings, now=now, unconfirmed=unconfirmed,
            refresh_needed=refresh_needed, persistence_error=persistence_error,
        )
        lines.extend(
            [
                "",
                state.display_name,
                f"  Installed: {'yes' if state.installed else 'no'}",
                f"  Version: {version}",
                f"  Runtime: {state.runtime_discovery or 'not recorded'}",
                f"  Compatibility: {compatibility}",
                f"  Check status: {check}",
                f"  Last quota reading: {quota_reading}",
                f"  Next safe action: {next_action}",
                f"  Raw state: {state.status}",
                f"  Outcome category: {state.outcome_category or 'not recorded'}",
                f"  Quota state: {state.quota_state or 'not recorded'}",
                f"  Last start outcome: {state.last_action or 'not recorded'}",
                f"  Detail: {state.detail}",
            ]
        )
        if state.runtime_discovery_warning:
            lines.append(f"  Skipped runtime candidates: {state.runtime_discovery_warning}")
    lines.extend(
        [
            "",
            "Automation",
            f"  Global control: {'enabled' if settings.automation_enabled else 'off'}",
            "  Codex-triggering activity while off: none",
        ]
    )
    event_lines = [_compatibility_event_line(row) for row in compatibility_events]
    event_lines = [line for line in event_lines if line is not None]
    if event_lines:
        lines.extend(["", "Recent connection events", *event_lines])
    return "\n".join(lines)


_FAILURE_STAGES = {
    "connect": "app-server connection or handshake",
    "quota_read": "quota read",
    "model_catalog": "model catalog",
    "quota_evidence": "quota evidence",
    "local_history": "saving local quota observations",
}

_FAILURE_CATEGORIES = {
    "app_server_timeout", "app_server_unavailable", "app_server_rejected",
    "authentication_unavailable", "capability_unavailable", "rate_limits_unavailable",
    "protocol_unsupported", "not_initialized", "invalid_json", "codex_not_found",
    "codex_override_invalid", "codex_runtime_changed", "history_corrupt",
    "history_unavailable", "local_io", "unexpected_error",
}


def _check_status(state: ProviderViewState) -> tuple[str, bool]:
    unconfirmed = (
        state.compatibility_failure_origin == "unknown_start"
        or state.last_action in {
            "ANCHOR_NOT_VERIFIED", "VERIFICATION_UNAVAILABLE",
            "Start outcome unclear; no retry", "Start not verified; no retry",
            "Window seen after start; start not attributed; no retry",
        }
    )
    if state.compatibility_failure_origin == "pre_send":
        message = "Start check failed before send"
    elif state.compatibility_failure_origin == "unknown_start":
        message = "Start unconfirmed; send status unknown"
    elif state.compatibility_failure_category:
        message = "Compatibility check failed"
    elif state.last_action == "Window seen after start; start not attributed; no retry":
        return ("A five-hour window was running after the last start, but the readings could not "
                "show which request started it. This attempt will not be retried."), True
    elif unconfirmed:
        return "Start unconfirmed; this attempt will not be retried.", True
    elif state.last_action == "TRIGGER_NOT_SENT":
        return "Start request was not sent.", False
    else:
        return "No failure recorded.", False

    stage = _FAILURE_STAGES.get(state.compatibility_failure_stage)
    category = state.compatibility_failure_category
    if category not in _FAILURE_CATEGORIES:
        category = "unknown"
    detail = f"{stage}; {category}" if stage else category
    if state.compatibility_failure_origin == "unknown_start":
        return f"{message} ({detail}). This attempt will not be retried.", True
    if unconfirmed:
        return f"{message} ({detail}). No new start sent. The earlier attempt will not be retried.", True
    return f"{message} ({detail}). No start request sent.", False


def _quota_reading(state: ProviderViewState, now: float) -> tuple[str, bool]:
    checked = _local_event_time(state.usage_checked_at)
    if checked is None:
        return "not checked", True
    if state.quota_state in {"UNKNOWN", "ABSENT"} and state.quota_evidence != "valid_weekly_only":
        return f"{checked} local (inconclusive)", True
    if any(
        reset is not None and state.usage_checked_at < reset <= now
        for reset in (state.reset_at, state.weekly_reset_at)
    ):
        return f"{checked} local (stale; a saved reset has passed)", True
    return f"{checked} local (snapshot)", False


def _safe_next_action(
    state: ProviderViewState, settings: AppSettings, *, now: float,
    unconfirmed: bool, refresh_needed: bool, persistence_error: bool,
) -> str:
    if persistence_error:
        return "Resolve the local state write error before starting a window."
    if not state.installed:
        return "Check the Codex install or executable override."
    if state.compatibility_failure_category or not state.automation_supported:
        if (state.compatibility_next_retry_at is not None
                and settings.automation_enabled and not settings.pause_active(now)):
            retry_at = _local_event_time(state.compatibility_next_retry_at)
            if retry_at is not None:
                return f"Wait for the read-only recheck at {retry_at} local."
        if unconfirmed:
            return "Review Recent starts, then use Recheck Codex compatibility to check the connection."
        return "Use Recheck Codex compatibility. Sign in to Codex first if needed."
    if unconfirmed:
        return "Review Recent starts. Sync schedule can refresh the clock without retrying this attempt."
    if state.last_action == "USAGE_POLICY_BLOCKED":
        return "Check your Codex usage controls. Sync schedule can refresh the reading without sending a start."
    if refresh_needed:
        return "Use Sync schedule to refresh the reading without starting a window."
    return "Follow the saved schedule." if settings.automation_enabled else "Automation is off."


def _compatibility_event_line(row: Mapping[str, object]) -> str | None:
    labels = {
        "failed": "Check failed", "retry": "Retry failed",
        "blocked_start": "Scheduled start blocked", "exhausted": "Retries exhausted",
        "recovered": "Recovered",
    }
    phase = row.get("phase")
    event = row.get("event")
    if (not isinstance(event, str)
            or event not in {"compatibility_incident", "compatibility_blocked_start"}
            or not isinstance(phase, str) or phase not in labels):
        return None
    if (phase == "blocked_start") != (event == "compatibility_blocked_start"):
        return None
    occurred = _local_event_time(row.get("occurred_at"))
    if occurred is None:
        return None
    category = row.get("category")
    if not isinstance(category, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", category) is None:
        category = "unknown"
    detail = f"  {occurred}: {labels[phase]} ({category})"
    if phase == "blocked_start":
        opportunity = _local_event_time(row.get("opportunity_at"))
        if opportunity is not None:
            detail += f"; scheduled for {opportunity}"
    return detail


def _local_event_time(value: object) -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        if not math.isfinite(value):
            return None
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return None


def _discovery_order() -> str:
    """Name where UsageLoop looks for Codex, symbolically and in order.

    This is a fixed description of the search, not a report of what was found,
    so it adds no state and expands no path from the user's home directory.
    """
    if is_windows():
        return "explicit override, registered Codex MSIX or its matching repair, other desktop runtimes, then PATH"
    return "explicit override, installed Linux Codex runtimes, then PATH"

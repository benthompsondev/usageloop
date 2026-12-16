"""Normalize safe quota fields from Codex app-server responses."""

from dataclasses import dataclass
import re
from typing import Any


_SAFE_LIMIT_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_BLOCK_REASONS = {
    "rate_limit_reached",
    "workspace_owner_credits_depleted",
    "workspace_member_credits_depleted",
    "workspace_owner_usage_limit_reached",
    "workspace_member_usage_limit_reached",
}


@dataclass(frozen=True)
class QuotaWindow:
    limit_id: str | None
    slot: str
    used_percent: int
    duration_minutes: int | None
    resets_at: int | None
    blocked_reason: str | None


@dataclass(frozen=True)
class QuotaSnapshot:
    observed_at: float
    windows: tuple[QuotaWindow, ...]
    valid_structure: bool = False
    valid_weekly_only: bool = False
    ordinary_usage_allowed: bool | None = None
    spend_control_reached: bool | None = None
    reset_credit_count: int | None = None


@dataclass(frozen=True)
class FiveHourSelection:
    status: str
    window: QuotaWindow | None
    reason: str


def normalize_rate_limits(payload: dict[str, Any], observed_at: float) -> QuotaSnapshot:
    if not isinstance(payload, dict):
        return QuotaSnapshot(observed_at=observed_at, windows=())

    compatibility = payload.get("rateLimits")
    by_limit_id = payload.get("rateLimitsByLimitId")
    if isinstance(by_limit_id, dict) and by_limit_id:
        buckets = tuple(by_limit_id.items())
    else:
        buckets = (("codex", compatibility),) if isinstance(compatibility, dict) else ()

    # Codex reports workspace spend control on its canonical bucket. Honor a
    # denial in either view even if one omits the flag or the views disagree.
    spend_flags = [
        bucket.get("spendControlReached")
        for key, bucket in (*buckets, ("codex", compatibility))
        if isinstance(bucket, dict)
        and (key == "codex" or bucket.get("limitId") == "codex")
    ]
    spend_reached = (True if any(flag is True for flag in spend_flags)
                     else False if any(flag is False for flag in spend_flags) else None)
    ordinary_allowed = payload.get("ordinaryUsageAllowed")
    resets = payload.get("rateLimitResetCredits")
    reset_count = resets.get("availableCount") if isinstance(resets, dict) else None

    windows: list[QuotaWindow] = []
    for map_key, bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        limit_id = _safe_limit_id(bucket.get("limitId")) or _safe_limit_id(map_key)
        blocked_reason = _blocked_reason(bucket)
        for slot in ("primary", "secondary"):
            window = _normalize_window(
                bucket.get(slot),
                limit_id=limit_id,
                slot=slot,
                blocked_reason=blocked_reason,
            )
            if window is not None:
                windows.append(window)
    snapshot = QuotaSnapshot(observed_at=observed_at, windows=tuple(windows))
    valid = _valid_payload_structure(payload, buckets, observed_at)
    weekly_only = (
        valid and select_weekly(snapshot) is not None
        and select_five_hour(snapshot).status == "absent"
    )
    return QuotaSnapshot(
        observed_at, tuple(windows), valid, weekly_only,
        ordinary_usage_allowed=ordinary_allowed if isinstance(ordinary_allowed, bool) else None,
        spend_control_reached=spend_reached,
        reset_credit_count=reset_count if _is_int(reset_count) and reset_count >= 0 else None,
    )


def _valid_payload_structure(payload: Any, buckets: tuple, observed_at: float) -> bool:
    if not isinstance(payload, dict) or not buckets:
        return False
    seen = False
    for map_key, bucket in buckets:
        if not isinstance(bucket, dict) or _safe_limit_id(bucket.get("limitId")) is None:
            return False
        for slot in ("primary", "secondary"):
            value = bucket.get(slot)
            if value is None:
                continue
            if not isinstance(value, dict):
                return False
            window = _normalize_window(value, limit_id=_safe_limit_id(map_key),
                                       slot=slot, blocked_reason=None)
            if (window is None or window.duration_minutes is None
                    or window.resets_at is None or window.resets_at <= observed_at):
                return False
            seen = True
    return seen


def select_five_hour(snapshot: QuotaSnapshot, *, limit_id: str = "codex") -> FiveHourSelection:
    candidates = [
        window
        for window in snapshot.windows
        if window.duration_minutes is not None
        and 270 <= window.duration_minutes <= 330
    ]
    if not candidates:
        return FiveHourSelection(
            status="absent",
            window=None,
            reason="No window with a duration near 300 minutes is exposed.",
        )
    if len(candidates) == 1:
        if candidates[0].limit_id != limit_id:
            return FiveHourSelection("absent", None, "Only a separate model or feature has a five-hour window.")
        return FiveHourSelection("selected", candidates[0], "Selected by window duration.")

    matching = [window for window in candidates if window.limit_id == limit_id]
    if len(matching) == 1:
        return FiveHourSelection(
            "selected",
            matching[0],
            "Multiple candidates exist; selected the sole matching allowance bucket.",
        )
    return FiveHourSelection(
        "ambiguous",
        None,
        "Multiple approximately five-hour windows are exposed and cannot be distinguished safely.",
    )


def select_weekly(snapshot: QuotaSnapshot) -> QuotaWindow | None:
    """Return the sole official approximately seven-day Codex window.

    The dashboard and the trigger safety gate use the same conservative rule:
    an absent, duplicated, or differently identified bucket is not guessed at.
    """
    candidates = [
        window
        for window in snapshot.windows
        if window.duration_minutes is not None
        and 9000 <= window.duration_minutes <= 11100
        and window.limit_id == "codex"
    ]
    return candidates[0] if len(candidates) == 1 else None


def _safe_limit_id(value: Any) -> str | None:
    if isinstance(value, str) and _SAFE_LIMIT_ID.fullmatch(value):
        return value
    return None


def _blocked_reason(bucket: dict[str, Any]) -> str | None:
    reason = bucket.get("rateLimitReachedType")
    if isinstance(reason, str) and reason in _BLOCK_REASONS:
        return reason
    if reason is not None and reason != "":
        return "usage_restricted"
    if bucket.get("spendControlReached") is True:
        return "spend_control_reached"
    return None


def _normalize_window(
    value: Any,
    *,
    limit_id: str | None,
    slot: str,
    blocked_reason: str | None,
) -> QuotaWindow | None:
    if not isinstance(value, dict):
        return None
    used_percent = value.get("usedPercent")
    if not _is_int(used_percent) or not 0 <= used_percent <= 100:
        return None
    duration = value.get("windowDurationMins")
    if duration is not None and (not _is_int(duration) or duration <= 0):
        duration = None
    resets_at = value.get("resetsAt")
    if resets_at is not None and not _is_int(resets_at):
        resets_at = None
    return QuotaWindow(
        limit_id=limit_id,
        slot=slot,
        used_percent=used_percent,
        duration_minutes=duration,
        resets_at=resets_at,
        blocked_reason=blocked_reason,
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)

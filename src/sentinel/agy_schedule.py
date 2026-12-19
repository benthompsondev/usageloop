"""Antigravity schedule decisions, adapted from #14's scheduled first starts."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import re
from typing import Any

from .schedule import (CONTINUOUS, DAILY, WEEKLY, SCHEDULE_MODES, RESET_BUFFER_SECONDS,
                       next_weekly_start_after, normalize_weekly_times, schedule_summary,
                       tomorrow_first_start, FIVE_HOUR_WINDOW_SECONDS)


FIRST_START_GRACE = 10 * 60
# A previously established continuous routine can check after a missed
# period. Beyond one week require a new sync or scheduled first start.
RECOVERY_LIMIT = 7 * 86400


@dataclass(frozen=True)
class Opportunity:
    mode: str
    target: float | None
    boundary: int | None = None
    #: A time the person picked, not a follow-on to the last reset.
    first: bool = False

    def due(self, now: float) -> bool:
        return self.target is not None and self.target <= now <= self.target + FIRST_START_GRACE


@dataclass(frozen=True)
class AgySchedule:
    enabled: bool = False
    mode: str = DAILY
    daily: tuple[int, int] = (4, 0)
    weekly: tuple[tuple[int, int], ...] = ((4, 0),) * 7
    account_tag: str = ""
    paused_until: float | None = None

    @classmethod
    def load(cls, data: Any, *, integrated: bool):
        if not isinstance(data, dict):
            return cls()
        try:
            daily = normalize_weekly_times([data["daily"]] * 7)[0]
            weekly = normalize_weekly_times(data["weekly"])
            if data["mode"] not in SCHEDULE_MODES:
                return cls()
        except (KeyError, TypeError, ValueError):
            return cls()
        tag = data.get("account_tag")
        if not isinstance(tag, str) or not re.fullmatch("[0-9a-f]{64}", tag):
            tag = ""
        enabled = bool(tag) and integrated and data.get("enabled") is True
        pause = data.get("paused_until")
        if pause is not None and (type(pause) not in (float, int) or not 0 < pause < 253402300800
                                  or not math.isfinite(pause)):
            enabled = False
        return cls(enabled, data["mode"], daily, weekly, tag if enabled else "", pause if enabled else None)

    def paused(self):
        return replace(self, enabled=False, account_tag="", paused_until=None)

    def toggle_pause(self, now: float, *, timezone=None):
        if self.paused_until and now < self.paused_until:
            return replace(self, paused_until=None)
        # A schedule that follows every reset has no first start of its own, so it
        # rests until tomorrow at the daily time.
        target = tomorrow_first_start(DAILY if self.mode == CONTINUOUS else self.mode, now=now, hour=self.daily[0], minute=self.daily[1],
                                      weekly_times=self.weekly, timezone=timezone)
        return replace(self, paused_until=target)

    def opportunity(self, now: float, reset: int | None, *, timezone=None) -> Opportunity:
        if not self.enabled:
            return Opportunity("off", None)
        if self.paused_until and now < self.paused_until:
            return Opportunity("pause", self.paused_until, first=True)
        if reset is not None:
            summary = schedule_summary(
                self.mode, boundary_reset_at=reset, now=now, hour=self.daily[0],
                minute=self.daily[1], weekly_times=self.weekly, timezone=timezone,
            )
            target = summary.next_action_at
            if summary.phase == "overnight_pause":
                return Opportunity("pause", target, reset, first=True)
            if target is not None and now <= target + FIRST_START_GRACE and target - reset < 86400:
                return Opportunity("rollover", target, reset, first=summary.phase == "scheduled_first_start")
            if (self.mode == CONTINUOUS or summary.phase == "continuous_rollover"):
                # A recent miss may continue once. Older clocks need fresh
                # read-only evidence. Never queue one request per missed slot.
                limit = RECOVERY_LIMIT if self.mode == CONTINUOUS else FIVE_HOUR_WINDOW_SECONDS
                if RESET_BUFFER_SECONDS <= now - reset < limit:
                    return Opportunity("rollover", now, reset)
                if self.mode == CONTINUOUS:
                    return Opportunity("sync", None)
        if self.mode == CONTINUOUS:
            # Turning on continuation does not authorize an immediate first request.
            return Opportunity("sync", None)
        times = self.weekly if self.mode == WEEKLY else (self.daily,) * 7
        target = next_weekly_start_after(now - FIRST_START_GRACE - 1, times, timezone=timezone)
        if now > target + FIRST_START_GRACE or (reset is not None and target < reset):
            target = next_weekly_start_after(max(now, reset or now), times, timezone=timezone)
        return Opportunity("bootstrap", target, first=True)

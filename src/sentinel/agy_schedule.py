"""Antigravity schedule decisions, adapted from #14's scheduled first starts."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any

from .schedule import (CONTINUOUS, DAILY, WEEKLY, SCHEDULE_MODES, RESET_BUFFER_SECONDS,
                       next_weekly_start_after, normalize_weekly_times, schedule_summary)


FIRST_START_GRACE = 10 * 60


@dataclass(frozen=True)
class Opportunity:
    mode: str
    target: float | None
    boundary: int | None = None

    def due(self, now: float) -> bool:
        return self.target is not None and self.target <= now <= self.target + FIRST_START_GRACE


@dataclass(frozen=True)
class AgySchedule:
    enabled: bool = False
    mode: str = DAILY
    daily: tuple[int, int] = (4, 0)
    weekly: tuple[tuple[int, int], ...] = ((4, 0),) * 7
    account_tag: str = ""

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
        return cls(enabled, data["mode"], daily, weekly, tag if enabled else "")

    def paused(self):
        return replace(self, enabled=False, account_tag="")

    def opportunity(self, now: float, reset: int | None, *, timezone=None) -> Opportunity:
        if not self.enabled:
            return Opportunity("off", None)
        if reset is not None:
            summary = schedule_summary(
                self.mode, boundary_reset_at=reset, now=now, hour=self.daily[0],
                minute=self.daily[1], weekly_times=self.weekly, timezone=timezone,
            )
            target = summary.next_action_at
            if target is not None and now <= target + FIRST_START_GRACE and target - reset < 86400:
                return Opportunity("rollover", target, reset)
            if self.mode == CONTINUOUS:
                # Sleep cannot queue catch-up sends. One recent boundary may be checked.
                if RESET_BUFFER_SECONDS <= now - reset < 5 * 3600:
                    return Opportunity("rollover", now, reset)
                return Opportunity("sync", None)
        if self.mode == CONTINUOUS:
            # Turning on continuation does not authorize an immediate first request.
            return Opportunity("sync", None)
        times = self.weekly if self.mode == WEEKLY else (self.daily,) * 7
        target = next_weekly_start_after(now - FIRST_START_GRACE - 1, times, timezone=timezone)
        if now > target + FIRST_START_GRACE or (reset is not None and target < reset):
            target = next_weekly_start_after(max(now, reset or now), times, timezone=timezone)
        return Opportunity("bootstrap", target)

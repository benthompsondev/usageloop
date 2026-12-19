"""Is a Gemini window running? Judges what Google's reset times have done so far.

A full allowance comes with a reset time either way. With no window running it
is always five hours from the check. Once a window runs it holds still, even
while nothing is used, because Google sometimes renews one by itself. One
reading can't separate the two, so a full allowance only counts as running when
something else agrees. Display only: nothing here allows or blocks a start.
"""
from __future__ import annotations

from dataclasses import dataclass

from .agy import Bucket
from .agy_schedule import RECOVERY_LIMIT
from .schedule import FIVE_HOUR_WINDOW_SECONDS as PERIOD


# Reported resets can differ by a second or two between reads.
SAME_RESET = 5
# How long a reset time has to hold still, the same as for the schedule's own checks.
HELD_SECONDS = 30
# This close to a whole period, a moving time and a new window look the same.
NEW_WINDOW = 90


@dataclass(frozen=True)
class Clock:
    state: str = "idle"  # running, idle, or unclear until another reading
    reset_at: float | None = None
    #: One or more whole periods after a window that ended, so Google renewed it.
    renewed: bool = False


def same_reset(one: float | None, other: float | None) -> bool:
    return one is not None and other is not None and abs(one - other) <= SAME_RESET


def follows(ended: float | None, reset: float | None) -> bool:
    """Whether a reset time continues a known one by whole five-hour periods."""
    if ended is None or reset is None:
        return False
    periods = round((reset - ended) / PERIOD)
    return 0 < periods <= RECOVERY_LIMIT // PERIOD and same_reset(reset, ended + periods * PERIOD)


def judge(bucket: Bucket | None, checked: float, *, since: float, moved: bool = False,
          known: tuple[float | None, ...] = ()) -> Clock:
    """``since`` is when this reset time was first read, ``moved`` whether it has been
    moving with the clock, and ``known`` any reset times already confirmed as fixed."""
    if bucket is None or bucket.reset_at is None:
        return Clock()
    reset = bucket.reset_at
    renewed = any(follows(ended, reset) for ended in known)
    if bucket.remaining < 100 or checked - since >= HELD_SECONDS or any(same_reset(reset, at) for at in known):
        return Clock("running", reset, renewed)
    whole = reset >= checked + PERIOD - NEW_WINDOW
    if renewed:
        return Clock("unclear" if whole else "running", reset, not whole)
    return Clock("idle" if whole or moved else "unclear", reset)

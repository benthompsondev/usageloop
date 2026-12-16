"""Local allowance history and cautious estimates drawn from it.

Only the account-wide percentages Codex reports are kept. They cover ChatGPT
and Codex together and never say which app, model or message used them.
Readings and estimates stay separate: a reading is what was reported at a
time, and an estimate exists only when enough readings support it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Iterable

from .monitoring import MonitoringSnapshot


WINDOWS = ("five_hour", "weekly", "monthly")
RETENTION = 90 * 86_400
#: An unchanged reading is saved this often, so quiet time differs from a gap.
HEARTBEAT = 15 * 60
#: Codex can report the same reset a few seconds apart.
RESET_JITTER = 120
RECENT = 60 * 60
MAX_GAP = 45 * 60
MAX_AGE = 15 * 60
MIN_SPAN = 15 * 60
MIN_RISE = 3
_MAX_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class AllowanceReading:
    at: int
    account: str
    window: str
    used: int
    resets_at: int | None


@dataclass(frozen=True)
class Forecast:
    """`earliest` and `latest` bound when 100% would be reached at the observed pace."""

    status: str  # not_enough, quiet, lasts, may_run_out, runs_out or reached
    earliest: int | None = None
    latest: int | None = None
    rise: int = 0
    minutes: int = 0


def account_tag(account_id: str | None, salt: bytes) -> str:
    """Tell accounts apart without storing who they belong to."""
    return sha256(salt + account_id.encode("utf-8")).hexdigest()[:16] if account_id else ""


def load_salt(path: Path) -> bytes:
    """A random value that only exists on this PC, so a tag can't be matched elsewhere."""
    try:
        salt = path.read_bytes()
        if len(salt) == 32:
            return salt
    except FileNotFoundError:
        pass
    salt = os.urandom(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(salt)
    return salt


def readings_from(snapshot: MonitoringSnapshot, account: str = "") -> list[AllowanceReading]:
    found = ((name, snapshot.window(name)) for name in WINDOWS)
    return [AllowanceReading(int(snapshot.quota.observed_at), account, name, window.used_percent, window.resets_at)
            for name, window in found if window is not None]


def same_period(before: AllowanceReading, after: AllowanceReading) -> bool:
    """A new reset, a lower percentage or another account starts a new period."""
    if before.account != after.account or before.window != after.window or after.used < before.used:
        return False
    if before.resets_at is None or after.resets_at is None:
        return before.resets_at == after.resets_at
    return abs(after.resets_at - before.resets_at) <= RESET_JITTER


def current_period(readings: Iterable[AllowanceReading], account: str, window: str) -> list[AllowanceReading]:
    """Readings since the latest reset, or since the account changed."""
    ordered = sorted((r for r in readings if r.window == window), key=lambda r: r.at)
    period: list[AllowanceReading] = []
    for reading in reversed(ordered):
        if reading.account != account or (period and not same_period(reading, period[-1])):
            break
        period.append(reading)
    return period[::-1]


def forecast(period: list[AllowanceReading], now: float) -> Forecast:
    """Project the observed pace, as a range, up to the reported reset.

    Reported percentages are whole numbers, so a rise can be off by one. The
    range covers that and the difference between the last hour and the whole
    unbroken run. It assumes use continues as it has, which is why it is an
    estimate and is dropped when readings are old, sparse or barely moving.
    Longer windows get no estimate: one busy hour says little about a week.
    """
    if not period or period[-1].window != "five_hour" or now - period[-1].at > MAX_AGE:
        return Forecast("not_enough")
    last = period[-1]
    if last.used >= 100:
        return Forecast("reached")
    if last.resets_at is None or last.resets_at <= now:
        return Forecast("not_enough")
    run = [last]
    for reading in reversed(period[:-1]):
        if run[-1].at - reading.at > MAX_GAP:
            break
        run.append(reading)
    run.reverse()
    recent = [r for r in run if last.at - r.at <= RECENT]
    if last.at - recent[0].at >= 2 * MIN_SPAN and last.used == recent[0].used:
        return Forecast("quiet", minutes=(last.at - recent[0].at) // 60)
    rates = []
    for part in (recent, run):
        span, rise = last.at - part[0].at, last.used - part[0].used
        if span >= MIN_SPAN and rise >= MIN_RISE:
            rates += [(rise - 1) / span, (rise + 1) / span]
    if not rates:
        return Forecast("not_enough")
    left = 100 - last.used
    earliest, latest = (int(last.at + left / rate) for rate in (max(rates), min(rates)))
    status = ("lasts" if earliest >= last.resets_at
              else "runs_out" if latest < last.resets_at else "may_run_out")
    return Forecast(status, earliest, latest, last.used - run[0].used, (last.at - run[0].at) // 60)


class AllowanceHistory:
    """One small file on this PC. Damaged lines are skipped, never guessed."""

    def __init__(self, path: Path):
        self.path = path
        self.salt_path = path.with_suffix(".salt")
        self._latest: dict[tuple[str, str], AllowanceReading] = {}

    def load(self) -> list[AllowanceReading]:
        try:
            if self.path.stat().st_size > _MAX_BYTES:
                return []
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return [reading for reading in map(_parse, lines) if reading is not None]

    def add(self, snapshot: MonitoringSnapshot) -> bool:
        try:
            tag = account_tag(snapshot.account_id, load_salt(self.salt_path))
        except OSError:
            return False
        return self.record(readings_from(snapshot, tag))

    def record(self, readings: Iterable[AllowanceReading]) -> bool:
        """Save changes and an occasional heartbeat. False means nothing could be saved."""
        if not self._latest:
            for reading in self.load():
                self._latest[reading.account, reading.window] = reading
        fresh = []
        for reading in readings:
            before = self._latest.get((reading.account, reading.window))
            if (before is None or before.used != reading.used or not same_period(before, reading)
                    or reading.at - before.at >= HEARTBEAT):
                fresh.append(reading)
        if not fresh:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.writelines(json.dumps(asdict(r), separators=(",", ":")) + "\n" for r in fresh)
        except OSError:
            return False
        for reading in fresh:
            self._latest[reading.account, reading.window] = reading
        return True

    def prune(self, now: float) -> None:
        """Drop readings past the retention period, and anything unreadable."""
        kept = [r for r in self.load() if now - r.at <= RETENTION]
        try:
            if len(kept) == len(self.path.read_text(encoding="utf-8", errors="replace").splitlines()):
                return
            pending = self.path.with_suffix(".tmp")
            pending.write_text("".join(json.dumps(asdict(r), separators=(",", ":")) + "\n" for r in kept),
                               encoding="utf-8", newline="\n")
            os.replace(pending, self.path)
        except OSError:
            return

    def clear(self) -> bool:
        try:
            self.path.unlink(missing_ok=True)
            self.salt_path.unlink(missing_ok=True)
        except OSError:
            return False
        self._latest.clear()
        return True


def _parse(line: str) -> AllowanceReading | None:
    try:
        row = json.loads(line)
        reading = AllowanceReading(**row)
    except (ValueError, TypeError, RecursionError):
        return None
    valid = (type(reading.at) is int and reading.at > 0 and isinstance(reading.account, str)
             and reading.window in WINDOWS and type(reading.used) is int and 0 <= reading.used <= 100
             and (reading.resets_at is None or type(reading.resets_at) is int))
    return reading if valid else None

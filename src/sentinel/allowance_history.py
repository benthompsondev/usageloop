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


def recent_use(period: list[AllowanceReading], now: float) -> tuple[int, int] | None:
    """(percentage points used, since when) inside this period, from two real checks.

    Compares the newest check with the first one in the last hour, or the last
    day for longer windows. With none that recent, it uses the one before it.
    """
    if len(period) < 2 or (period[-1].resets_at is not None and period[-1].resets_at <= now):
        return None
    last = period[-1]
    reach = RECENT if last.window == "five_hour" else 86_400
    earlier = [r for r in period[:-1] if last.at - r.at >= 5 * 60]
    if not earlier:
        return None
    base = next((r for r in earlier if last.at - r.at <= reach), earlier[-1])
    return last.used - base.used, base.at


def used_between(before: MonitoringSnapshot, after: MonitoringSnapshot) -> dict[str, tuple[int, int] | None]:
    """(before, after) used percentages per window, or None where they can't be compared."""
    first = {r.window: r for r in readings_from(before, before.account_id or "")}
    found: dict[str, tuple[int, int] | None] = {}
    for later in readings_from(after, after.account_id or ""):
        earlier = first.get(later.window)
        if earlier is None:
            continue
        # An unused window hasn't started: its reset keeps sliding until the first use.
        started = (earlier.account == later.account and earlier.used == 0
                   and earlier.resets_at is not None and later.resets_at is not None
                   and 0 <= later.resets_at - earlier.resets_at <= later.at - earlier.at + RESET_JITTER)
        found[later.window] = (earlier.used, later.used) if started or same_period(earlier, later) else None
    return found


class AllowanceHistory:
    """Readings for this session, plus a file on this PC once history is turned on.

    Damaged lines are skipped, never guessed.
    """

    def __init__(self, path: Path):
        self.path = path
        self.salt_path = path.with_suffix(".salt")
        self.account = ""
        self.save_failed = False
        self._salt: bytes | None = None
        self._readings: list[AllowanceReading] | None = None
        self._live: dict[str, AllowanceReading] = {}

    @property
    def readings(self) -> list[AllowanceReading]:
        if self._readings is None:
            self._readings = self._load()
        return self._readings

    @property
    def saved(self) -> bool:
        return self.path.is_file()

    def add(self, snapshot: MonitoringSnapshot, *, keep: bool) -> None:
        self.account = account_tag(snapshot.account_id, self._account_salt())
        fresh = []
        for reading in readings_from(snapshot, self.account):
            self._live[reading.window] = reading
            before = next((r for r in reversed(self.readings)
                           if (r.account, r.window) == (reading.account, reading.window)), None)
            if (before is None or before.used != reading.used or not same_period(before, reading)
                    or reading.at - before.at >= HEARTBEAT):
                fresh.append(reading)
        self.readings.extend(fresh)
        if keep:
            self._save(fresh)

    def save_latest(self) -> None:
        """Start the file with what is on screen when history is turned on."""
        saved = set(self._load())
        self._save([reading for reading in self._live.values() if reading not in saved])

    def view(self, window: str) -> list[AllowanceReading]:
        """Readings for the account checked last, ending with the newest check."""
        return [r for r in self._with_latest(window) if r.account == self.account]

    def period(self, window: str) -> list[AllowanceReading]:
        return current_period(self._with_latest(window), self.account, window)

    def _with_latest(self, window: str) -> list[AllowanceReading]:
        found = [r for r in self.readings if r.window == window]
        live = self._live.get(window)
        if live is not None and (not found or live.at > found[-1].at):
            found.append(live)
        return found

    def prune(self, now: float) -> None:
        """Drop readings past the retention period, and anything unreadable."""
        kept = [r for r in self._load() if now - r.at <= RETENTION]
        try:
            if len(kept) == len(self.path.read_text(encoding="utf-8", errors="replace").splitlines()):
                return
            pending = self.path.with_suffix(".tmp")
            pending.write_text(_lines(kept), encoding="utf-8", newline="\n")
            os.replace(pending, self.path)
            self._readings = None
        except OSError:
            return

    def clear(self) -> bool:
        try:
            self.path.unlink(missing_ok=True)
            self.salt_path.unlink(missing_ok=True)
        except OSError:
            return False
        self._salt, self._readings, self.account, self.save_failed = None, None, "", False
        self._live.clear()
        return True

    def _account_salt(self) -> bytes:
        """A random value that only exists here, so a tag can't be matched elsewhere."""
        if self._salt is None:
            try:
                stored = self.salt_path.read_bytes()
            except OSError:
                stored = b""
            self._salt = stored if len(stored) == 32 else os.urandom(32)
        return self._salt

    def _save(self, fresh: list[AllowanceReading]) -> None:
        if not fresh:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.salt_path.is_file():
                self.salt_path.write_bytes(self._account_salt())
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(_lines(fresh))
            self.save_failed = False
        except OSError:
            self.save_failed = True

    def _load(self) -> list[AllowanceReading]:
        try:
            if self.path.stat().st_size > _MAX_BYTES:
                return []
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return [reading for reading in map(_parse, lines) if reading is not None]


def _lines(readings: Iterable[AllowanceReading]) -> str:
    return "".join(json.dumps(asdict(r), separators=(",", ":")) + "\n" for r in readings)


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

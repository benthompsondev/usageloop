"""Read-only usage data, advice, and notification rules for the desktop."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from .quota import QuotaSnapshot, QuotaWindow, normalize_rate_limits, select_five_hour, select_weekly


DAY = 86_400
WEEK = 7 * DAY
BACKGROUND_INTERVALS = (0, 5, 15, 30)
LOW_ALLOWANCE_THRESHOLDS = (0, 10, 20, 30)
_ACTIVITY_DAYS = 14
_MAX_EPOCH = 253402300799
_FULL_RESET = "codexRateLimits"

# Coverage is for full main-allowance resets. Offer-specific eligibility is
# never inferred from a plan label, quota percentage, or a credit's status.
_FULL_RESET_COVERAGE = {
    "go": ("monthly",),
    "plus": ("five_hour", "weekly"),
    "business": ("five_hour", "weekly"),
    "team": ("five_hour", "weekly"),
    "prolite": ("weekly",),
    "pro": ("weekly",),
    "promax": ("weekly",),
}


@dataclass(frozen=True)
class MonitoringSettings:
    interval_minutes: int = 0
    remind_week: bool = False
    remind_day: bool = False
    low_allowance: int = 0
    #: Off until chosen. Readings otherwise stay in memory.
    keep_history: bool = False

    @classmethod
    def from_data(cls, data: object) -> "MonitoringSettings":
        if not isinstance(data, dict):
            return cls()
        interval = data.get("interval_minutes")
        low = data.get("low_allowance")
        return cls(
            interval if type(interval) is int and interval in BACKGROUND_INTERVALS else 0,
            data.get("remind_week") is True,
            data.get("remind_day") is True,
            low if type(low) is int and low in LOW_ALLOWANCE_THRESHOLDS else 0,
            data.get("keep_history") is True,
        )


@dataclass(frozen=True)
class BankedReset:
    fingerprint: str = field(repr=False)
    expires_at: int | None
    granted_at: int | None
    full: bool


@dataclass(frozen=True)
class MonitoringSnapshot:
    quota: QuotaSnapshot
    plan: str | None = None
    resets: tuple[BankedReset, ...] | None = None
    #: Held in memory to keep accounts apart. Never shown, logged or saved as is.
    account_id: str | None = field(default=None, repr=False)

    def window(self, name: str) -> QuotaWindow | None:
        if name == "five_hour":
            chosen = select_five_hour(self.quota).window
            return chosen if chosen is not None and chosen.limit_id == "codex" else None
        if name == "weekly":
            return select_weekly(self.quota)
        monthly = [w for w in self.quota.windows if w.limit_id == "codex"
                   and w.duration_minutes is not None and 28 * 1440 <= w.duration_minutes <= 31 * 1440]
        return monthly[0] if len(monthly) == 1 else None

    def is_fresh(self, now: float, interval_minutes: int) -> bool:
        return 0 <= now - self.quota.observed_at <= (max(5, interval_minutes) + 1) * 60

    @property
    def weekly_only(self) -> bool:
        """The plan is known to have no five-hour window and none was reported."""
        return (_FULL_RESET_COVERAGE.get(self.plan) == ("weekly",) and self.window("five_hour") is None
                and self.window("weekly") is not None)

    def pace(self, name: str, *, now: float, interval_minutes: int) -> tuple[int, int] | None:
        """Compare reported usage with elapsed time at the same observation."""
        window = self.window(name)
        if (not self.is_fresh(now, interval_minutes) or window is None
                or window.resets_at is None or window.duration_minutes not in (300, 10_080)
                or window.used_percent == 0 or window.resets_at <= now):
            return None
        # A full or longer remaining time can be a sliding, unstarted window.
        duration = window.duration_minutes * 60
        remaining = window.resets_at - self.quota.observed_at
        if not 0 < remaining < duration:
            return None
        return window.used_percent, round(100 * (1 - remaining / duration))

    def daily_share(self, name: str, *, now: float, interval_minutes: int) -> int | None:
        """What is left, spread evenly over the days until the reset. Plain arithmetic, not a forecast."""
        window = self.window(name)
        if not self.is_fresh(now, interval_minutes) or window is None or window.resets_at is None:
            return None
        days = (window.resets_at - now) / DAY
        share = int((100 - window.used_percent) / days) if days >= 1.5 else 0
        return share or None


@dataclass(frozen=True)
class TokenActivity:
    observed_at: float
    days: tuple[tuple[date, int | None], ...] | None
    lifetime_tokens: int | None


def normalize_monitoring(payload: dict, observed_at: float) -> MonitoringSnapshot:
    quota = normalize_rate_limits(payload, observed_at)
    buckets = payload.get("rateLimitsByLimitId")
    canonical = buckets.get("codex") if isinstance(buckets, dict) else None
    legacy = payload.get("rateLimits")
    if isinstance(legacy, dict) and legacy.get("limitId") not in (None, "codex"):
        legacy = None
    plans = {bucket["planType"] for bucket in (canonical, legacy)
             if isinstance(bucket, dict) and isinstance(bucket.get("planType"), str)}
    plan = next(iter(plans)) if len(plans) == 1 else None
    if plan not in _FULL_RESET_COVERAGE:
        plan = None
    account = payload.get("accountId")
    account = account if isinstance(account, str) and 0 < len(account) <= 256 else None
    summary = payload.get("rateLimitResetCredits")
    details = summary.get("credits") if isinstance(summary, dict) else None
    if not isinstance(details, list) or quota.reset_credit_count is None:
        return MonitoringSnapshot(quota, plan, account_id=account)

    resets: dict[str, BankedReset] = {}
    conflicting = set()
    for row in details:
        if not isinstance(row, dict) or row.get("status") != "available":
            continue
        identifier = row.get("id")
        if not isinstance(identifier, str) or not 0 < len(identifier) <= 1024:
            continue
        fingerprint = _digest("credit:" + identifier)
        credit = BankedReset(fingerprint, _epoch(row.get("expiresAt")),
                             _epoch(row.get("grantedAt")), row.get("resetType") == _FULL_RESET)
        if fingerprint in resets and resets[fingerprint] != credit:
            conflicting.add(fingerprint)
        resets[fingerprint] = credit
    ordered = sorted((reset for key, reset in resets.items() if key not in conflicting),
                     key=lambda reset: (reset.expires_at is None, reset.expires_at or 0, reset.fingerprint))
    return MonitoringSnapshot(quota, plan, tuple(ordered[:quota.reset_credit_count]), account)


def normalize_activity(payload: dict, observed_at: float) -> TokenActivity:
    summary = payload.get("summary")
    lifetime = _count(summary.get("lifetimeTokens")) if isinstance(summary, dict) else None
    buckets = payload.get("dailyUsageBuckets")
    if not isinstance(buckets, list):
        return TokenActivity(observed_at, None, lifetime)

    today = datetime.fromtimestamp(observed_at, timezone.utc).date()
    days = {today - timedelta(days=i): None for i in range(_ACTIVITY_DAYS - 1, -1, -1)}
    seen = set()
    for row in buckets:
        if not isinstance(row, dict):
            continue
        value = row.get("startDate")
        if not isinstance(value, str) or len(value) != 10:
            continue
        try:
            day = date.fromisoformat(value)
        except ValueError:
            continue
        if day in days:
            tokens = _count(row.get("tokens"))
            if day not in seen or days[day] == tokens:
                days[day] = tokens
            else:
                days[day] = None
            seen.add(day)
    return TokenActivity(observed_at, tuple(days.items()), lifetime)


def reset_advice(snapshot: MonitoringSnapshot, reset: BankedReset, *, now: float,
                 interval_minutes: int) -> tuple[str, str | None]:
    expires = reset.expires_at
    if (expires is None or expires <= now or not snapshot.is_fresh(now, interval_minutes)
            or not reset.full or snapshot.quota.spend_control_reached is True
            or snapshot.quota.ordinary_usage_allowed is False):
        return "check", None
    coverage = _FULL_RESET_COVERAGE.get(snapshot.plan, ())
    waiting = None
    for name in coverage:
        window = snapshot.window(name)
        if window is None or window.resets_at is None or not now < window.resets_at:
            continue
        if window.used_percent >= 80:
            if window.resets_at >= expires and expires - now <= DAY:
                return "consider", name
            if window.resets_at < expires:
                waiting = name
    return ("wait", waiting) if waiting else ("check", None)


@dataclass(frozen=True)
class Notice:
    kind: str
    keys: tuple[str, ...]
    retain_until: int
    reset: BankedReset | None = None
    window: str | None = None
    remaining: float | None = None
    group: str = ""


def bucket_notices(provider: str, buckets, settings: MonitoringSettings, *, now: float) -> list[Notice]:
    """The same low-allowance alert for a subscription read through its own CLI."""
    notices = []
    for bucket in buckets:
        if not settings.low_allowance or bucket.remaining > settings.low_allowance or (bucket.reset_at or 0) <= now:
            continue
        # A provider can report one reset a few seconds apart on each read, so
        # claim the neighbouring slots too and alert once per window.
        slot = round(bucket.reset_at / 600)
        keys = tuple(_digest(f"low:{provider}:{bucket.group}:{bucket.window}:{slot + step}") for step in (0, -1, 1))
        notices.append(Notice("low", keys, int(bucket.reset_at), remaining=bucket.remaining, group=bucket.group,
                              window={"5h": "five_hour"}.get(bucket.window, bucket.window)))
    return notices


def monitor_notices(snapshot: MonitoringSnapshot, settings: MonitoringSettings, *, now: float) -> list[Notice]:
    if not snapshot.is_fresh(now, settings.interval_minutes):
        return []
    notices = []
    for reset in snapshot.resets or ():
        expires = reset.expires_at
        if expires is None or expires <= now:
            continue
        weekly = _digest(f"{reset.fingerprint}:{expires}:week")
        daily = _digest(f"{reset.fingerprint}:{expires}:day")
        if settings.remind_day and expires - now <= DAY:
            notices.append(Notice("expiry", (daily, weekly), expires, reset=reset))
        elif settings.remind_week and expires - now <= WEEK:
            notices.append(Notice("expiry", (weekly,), expires, reset=reset))

    if settings.low_allowance:
        for name in ("five_hour", "weekly", "monthly"):
            window = snapshot.window(name)
            if (window is None or _epoch(window.resets_at) is None or window.resets_at <= now
                    or 100 - window.used_percent > settings.low_allowance):
                continue
            key = _digest(f"low:{name}:{window.resets_at}")
            notices.append(Notice("low", (key,), window.resets_at, window=name,
                                  remaining=100 - window.used_percent))
    return notices


class MonitoringNoticeLog:
    """Keep a small local set of notification hashes, with no account or quota data."""

    def __init__(self, path: Path):
        self.path = path

    def claim(self, notices: list[Notice], *, now: float) -> list[Notice]:
        if not notices:
            return []
        try:
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                stored = {}
            if not isinstance(stored, dict):
                return []
            keys = {key: stamp for key, stamp in stored.items()
                    if re.fullmatch(r"[0-9a-f]{64}", key) and _epoch(stamp) is not None and stamp > now}
            added = []
            for notice in notices:
                if notice.keys[0] in keys:
                    continue
                if len(keys) + len(notice.keys) > 512:
                    break
                for key in notice.keys:
                    keys[key] = notice.retain_until
                added.append(notice)
            if added:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                pending = self.path.with_suffix(".tmp")
                pending.write_text(json.dumps(keys), encoding="utf-8")
                pending.replace(self.path)
            return added
        except (OSError, ValueError):
            # If local deduplication cannot be saved, do not repeat alerts.
            return []


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8", errors="surrogatepass")).hexdigest()


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _epoch(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= _MAX_EPOCH else None

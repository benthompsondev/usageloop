"""What every optional provider's usage reader has in common.

A reader asks an installed command-line tool for limits and keeps the last
answer. A failed or late refresh keeps the older numbers and marks them old, so
the dashboard never goes blank because one check did not work.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from .agy import Bucket
from .i18n import tr
from .provider_view import ProviderView, WindowView


REFRESH_SECONDS = 600
STALE_SECONDS = 900


@dataclass(frozen=True)
class Problem:
    """Why a check gave no reading, and what the person can do about it."""

    title: str
    detail: str = ""
    action: str = ""
    kind: str = "retry"  # retry, install or sign_in


class ReadingCache:
    """The last numbers each provider gave, so a restart isn't a blank card.

    Percentages and reset times only. No account details reach this file.
    """

    def __init__(self, path: Path):
        self.path = path

    def _all(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def load(self, key: str, now: float) -> tuple[tuple[Bucket, ...], float]:
        try:
            row = self._all()[key]
            checked = float(row["checked_at"])
            buckets = tuple(
                Bucket(str(window), float(remaining), None if reset is None else float(reset), str(group))
                for window, remaining, reset, group in row["buckets"]
                if window in {"5h", "weekly"} and 0 <= float(remaining) <= 100)
            if not 0 <= now - checked < 8 * 86400:
                return (), 0.0
            return buckets, checked
        except (KeyError, TypeError, ValueError):
            return (), 0.0

    def save(self, key: str, buckets: tuple[Bucket, ...], checked: float) -> None:
        data = self._all()
        if buckets:
            data[key] = {"checked_at": checked,
                         "buckets": [[b.window, b.remaining, b.reset_at, b.group] for b in buckets]}
        elif data.pop(key, None) is None:
            return
        temporary = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(data), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            pass  # Only a convenience. The next check fills the card again.


class UsageReader(QObject):
    updated = Signal()
    #: Only after a successful check, never for a saved reading.
    read = Signal()
    key = ""

    def __init__(self, enabled: bool, background: bool = False, *, cache: Path | None = None):
        super().__init__()
        self.cache = ReadingCache(cache) if cache is not None else None
        self.buckets: tuple[Bucket, ...] = ()
        self.checked = 0.0
        self.problem: Problem | None = None
        self.busy = False
        self.enabled = self.background = self.automatic_read = False
        self.next_read = 0.0
        QApplication.instance().aboutToQuit.connect(self.cancel)
        self.set_enabled(enabled, background)

    # Subclasses start and stop the actual read.
    def _begin(self) -> None:
        raise NotImplementedError

    def _stop(self) -> None:
        raise NotImplementedError

    def set_enabled(self, enabled: bool, background: bool = False) -> None:
        self.cancel()
        self.enabled = enabled
        self.background = enabled and background
        self.next_read = 0.0
        self.problem = None
        self.buckets, self.checked = (), 0.0
        if self.cache is not None:
            if enabled:
                self.buckets, self.checked = self.cache.load(self.key, time.time())
            else:
                self.cache.save(self.key, (), 0.0)
        self.updated.emit()

    def set_background(self, enabled: bool) -> None:
        self.background = self.enabled and enabled
        if self.background:
            self.next_read = 0.0
        elif self.busy and self.automatic_read:
            self.cancel()
        self.updated.emit()

    def cancel(self) -> None:
        if self.busy:
            self.busy = False
            self._stop()

    def check(self, *, automatic: bool = False) -> None:
        """Read the limits once. Never sends a message."""
        if not self.enabled or self.busy:
            return
        self.automatic_read = automatic
        self.next_read = time.monotonic() + REFRESH_SECONDS
        self.busy = True
        self._begin()
        self.updated.emit()

    def fail(self, problem: Problem, *, forget: bool = False) -> None:
        """``forget`` drops numbers that may belong to another sign-in."""
        self.cancel()
        self.problem = problem
        if forget:
            self._keep((), 0.0)
        self.updated.emit()

    def ready_again(self) -> None:
        """The person went to fix the problem. Offer a check instead of repeating it."""
        self.problem = None
        self.updated.emit()

    def present(self, buckets: tuple[Bucket, ...], now: float) -> None:
        self.cancel()
        if not self.enabled:
            return
        self.problem = None
        self._keep(buckets, now)
        self.updated.emit()
        self.read.emit()

    def _keep(self, buckets: tuple[Bucket, ...], now: float) -> None:
        self.buckets, self.checked = buckets, now
        if self.cache is not None:
            self.cache.save(self.key, buckets, now)

    def is_stale(self, now: float) -> bool:
        return not 0 <= now - self.checked < STALE_SECONDS

    def tick(self, now: float) -> None:
        if self.background and not self.busy and time.monotonic() >= self.next_read:
            self.check(automatic=True)

    def _view(self, windows: tuple[WindowView, ...], now: float, *, ready: tuple[str, str],
              checking: str) -> ProviderView:
        """Wrap one group's windows with the state they were read in."""
        problem = self.problem
        pill, tone = ("Checking…", "info") if self.busy else ("", "neutral")
        if windows:
            return ProviderView(
                windows, checked_at=self.checked, stale=self.is_stale(now), pill=pill, tone=tone, busy=self.busy,
                note=tr("The last refresh didn’t work. {0}").format(problem.detail) if problem and not self.busy else "")
        if self.busy:
            return ProviderView(pill=pill, tone=tone, busy=True, empty_title=checking)
        if problem is not None:
            return ProviderView(empty_title=problem.title, empty_detail=problem.detail,
                                action=problem.action or tr("Try again"),
                                pill="Setup needed" if problem.kind != "retry" else "", tone="warning")
        return ProviderView(empty_title=ready[0], empty_detail=ready[1], action=tr("Check now"))

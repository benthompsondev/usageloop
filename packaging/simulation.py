"""Try the whole preview without sending anything: `UsageLoop Preview.exe --simulate`.

The real window, scheduler and start history run against pretend services, and
time runs 60 times faster, so a five-hour window passes in five minutes. Claude
schedules work end to end. Codex and Gemini show pretend usage and their starts
stay held, as in the normal preview. Nothing here starts a program, reads an
account or touches the network, and everything is saved to a temporary folder
that goes away when the window closes.

The pretend Claude follows what was measured: the first message starts a window
that ends five hours after its ten-minute mark, the reply names that reset
straight away, and the free report takes about a minute to show it.
"""

from __future__ import annotations

import datetime as _datetime
import threading
import time as _time

HOUR, DAY = 3600, 86400
ACCOUNT = "5" * 64
_real_time = _time.time


class Clock:
    """Simulated seconds since the epoch, moving `speed` times faster than real ones."""

    def __init__(self, speed: float = 60):
        self._lock = threading.Lock()
        self._real = _real_time()
        self._base = self._real
        self.speed = speed

    def __call__(self) -> float:
        with self._lock:
            return self._base + (_real_time() - self._real) * self.speed

    def set_speed(self, speed: float) -> None:
        with self._lock:
            self._base += (_real_time() - self._real) * self.speed
            self._real, self.speed = _real_time(), speed

    def skip(self, seconds: float) -> None:
        with self._lock:
            self._base += seconds


CLOCK = Clock()


def install() -> None:
    """Swap in the fast clock. Run it before any sentinel import: some bind time.time early."""
    _time.time = CLOCK

    class SimulatedDateTime(_datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(CLOCK(), tz)

    _datetime.datetime = SimulatedDateTime


class ClaudeService:
    """A pretend Claude account. It keeps its own record of every message."""

    lag = 66

    def __init__(self):
        now = CLOCK()
        self.windows: list[list[float]] = []   # [opened, reset, used percent]
        self.events: list[tuple[float, str]] = []
        self.week_used, self.week_ends = 12.0, now + 5 * DAY + 7 * HOUR
        self.next_start, self.offline = "reply", False
        self.switch_on = True   # The project's switch for every copy, as GitHub would serve it.

    def _window(self, at: float):
        window = self.windows[-1] if self.windows else None
        return window if window and window[0] <= at < window[1] else None

    def message(self, who: str, used: float) -> float:
        now = CLOCK()
        while now >= self.week_ends:
            self.week_ends, self.week_used = self.week_ends + 7 * DAY, 0.0
        window = self._window(now)
        if window is None:
            window = [now, now // 600 * 600 + 5 * HOUR, 0.0]
            self.windows.append(window)
            self.events.append((now, f"{who} started a window until {_clock_text(window[1])}"))
        else:
            self.events.append((now, f"{who} used the window that ends {_clock_text(window[1])}"))
        window[2] = min(100.0, window[2] + used)
        self.week_used = min(100.0, self.week_used + used / 8)
        return window[1]

    def report(self):
        """What the free usage report shows, a minute behind."""
        now = CLOCK()
        window = self._window(now)
        if window is None or now - window[0] < self.lag:
            return None, 0.0
        return window[1], window[2]


class SimulatedCli:
    """Stands in for ClaudeCli: the same calls, answered by the pretend service."""

    version = "2.1.348"

    def __init__(self, service: ClaudeService, account_tag: str = "", cancelled=None):
        self.service, self.account_tag, self.last_reading = service, ACCOUNT, None

    def check_publisher(self) -> None:
        return None

    def read(self):
        from sentinel.agy import Bucket
        from sentinel.agy_trigger import AgyBlocked
        from sentinel.claude_cli import ClaudeReading
        if self.service.offline:
            raise AgyBlocked("usage_unavailable")
        reset, used = self.service.report()
        five = Bucket("5h", 100.0 - used, reset, "Claude")
        weekly = Bucket("weekly", 100.0 - self.service.week_used, self.service.week_ends, "Claude")
        self.last_reading = ClaudeReading((five, weekly), CLOCK(), "pro", ACCOUNT, False)
        return self.last_reading

    def start(self, on_request_starting):
        from sentinel.agy_trigger import AgyBlocked
        from sentinel.claude_cli import StartResult
        on_request_starting()
        submitted = CLOCK()
        behaviour, self.service.next_start = self.service.next_start, "reply"
        if self.service.offline:
            raise AgyBlocked("timed_out")
        if behaviour == "refused":
            self.service.events.append((submitted, "Claude turned UsageLoop's message away"))
            return StartResult(False, submitted, refused="start_refused")
        reset = self.service.message("UsageLoop", 1.0)
        if behaviour == "unclear":
            self.service.events.append((submitted, "UsageLoop never heard back"))
            raise AgyBlocked("timed_out")
        return StartResult(True, submitted, float(reset))


def _clock_text(stamp: float) -> str:
    return _datetime.datetime.fromtimestamp(stamp).strftime("%a %I:%M %p").replace(" 0", " ")


def _codex_provider(start: float):
    from sentinel.app_state import ProviderViewState
    from sentinel.monitoring import normalize_monitoring
    from sentinel.diagnostics import ConnectionStatus
    from sentinel.providers import CompatibilityResult

    state = ProviderViewState(
        "codex", "Codex", True, True, "Ready", "Fixed reset verified.", "codex-simulated", "0.96.0",
        int(start + 102 * 60), start, "Anchor verified", 28, start, 17, int(start + 4 * DAY + 6 * HOUR))

    class Provider:
        provider_id = "codex"
        connection_status = ConnectionStatus.CONNECTED

        def detect(self):
            return state

        def check_connection(self, _identity):
            return ConnectionStatus.CONNECTED

        def read_usage_snapshot(self, _identity=None):
            now = CLOCK()
            rolls = max(0, int((now - (start + 102 * 60)) // (5 * HOUR) + 1))
            reset = start + 102 * 60 + rolls * 5 * HOUR
            used = 28 if rolls == 0 else min(95, int((now - (reset - 5 * HOUR)) / 600) * 2)
            return normalize_monitoring({"accountId": "simulated", "rateLimits": {
                "limitId": "codex", "planType": "plus",
                "primary": {"usedPercent": used, "windowDurationMins": 300, "resetsAt": int(reset)},
                "secondary": {"usedPercent": 17, "windowDurationMins": 10_080, "resetsAt": int(start + 4 * DAY + 6 * HOUR)},
            }}, now - 30)

        def read_token_activity(self, _identity):
            return None

        def probe(self):
            return CompatibilityResult(True, "Ready", "Compatibility confirmed.", state.runtime_identity)

    return Provider()


def _gemini_buckets(start: float):
    from sentinel.agy import Bucket
    now = CLOCK()
    reset = start + 4 * HOUR + 11 * 60
    while reset <= now:
        reset += 5 * HOUR
    return (Bucket("5h", 99.9, reset, "Gemini"), Bucket("weekly", 91.4, start + 5 * DAY, "Gemini"),
            Bucket("5h", 100.0, None, "Claude / GPT"), Bucket("weekly", 97.0, start + 6 * DAY, "Claude / GPT"))


def build():
    """The simulated app, its control panel and the pretend Claude, ready to show."""
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout,
                                   QWidget)
    from sentinel import claude_controls, claude_runtime, claude_usage
    from sentinel.agy_controls import AgyControls
    from sentinel.app_controller import ApplicationController
    from sentinel.app_state import AppStateStore
    from sentinel.desktop import MainWindow
    from sentinel.providers import CompatibilityResult

    claude_controls.ClaudeControls.offered = True  # Only ever in a preview.
    app = QApplication.instance() or QApplication([])
    folder = tempfile.TemporaryDirectory(prefix="UsageLoop-simulation-")
    service, start = ClaudeService(), CLOCK()
    cli = lambda *_args, **options: SimulatedCli(service, **options)  # noqa: E731
    for target in (patch.object(claude_controls, "ClaudeCli", cli), patch.object(claude_usage, "ClaudeCli", cli),
                   patch.object(claude_runtime, "starts_switch", lambda: service.switch_on),
                   patch.object(claude_controls, "installed_builds", lambda: ("simulated",)),
                   patch.object(claude_usage, "installed_builds", lambda: ("simulated",)),
                   patch.object(MainWindow, "_start_operation", lambda *_args, **_options: None),
                   patch.object(AgyControls, "run", lambda self, *_args, **_options: None)):
        target.start()

    class Startup:
        def is_enabled(self):
            return False

        def set_enabled(self, _enabled):
            return None

    class Updater:
        def check(self):
            return None

    provider = _codex_provider(start)
    controller = ApplicationController([provider], AppStateStore(Path(folder.name) / "state.json"))
    controller.start()
    controller.set_antigravity(True)
    controller.set_claude(True)
    window = MainWindow(controller, {"codex": provider}, Startup(), updater=Updater(),
                        confirm_enable=lambda: False, confirm_bootstrap=lambda: False,
                        confirm_install=lambda _version: False, platform_name="Windows")
    window.setWindowTitle("UsageLoop Preview (simulation)")
    controller.apply_compatibility("codex", CompatibilityResult(True, "Ready", "Compatibility confirmed.",
                                                                 "codex-simulated"))
    window.monitor_identity = "codex-simulated"
    window.antigravity.check = lambda **_options: None
    window.automation_timer.setInterval(1000)

    panel = QWidget(None, Qt.WindowType.Tool)
    panel.setWindowTitle("Simulation")
    layout = QVBoxLayout(panel)
    when = QLabel()
    layout.addWidget(when)

    def row(*buttons):
        line = QHBoxLayout()
        for text, action in buttons:
            button = QPushButton(text)
            button.clicked.connect(action)
            line.addWidget(button)
        layout.addLayout(line)

    def set_next(behaviour):
        service.next_start = behaviour

    def toggle_offline():
        service.offline = not service.offline

    def toggle_switch():
        service.switch_on = not service.switch_on

    row(("60× speed", lambda: CLOCK.set_speed(60)), ("600× speed", lambda: CLOCK.set_speed(600)),
        ("Stop time", lambda: CLOCK.set_speed(0)), ("Skip 1 hour", lambda: CLOCK.skip(HOUR)))
    row(("Use Claude myself", lambda: service.message("You", 8.0)), ("Go offline / online", toggle_offline))
    row(("Project switch off / on", toggle_switch),)
    row(("Next start goes unanswered", lambda: set_next("unclear")),
        ("Next start is turned away", lambda: set_next("refused")))
    events = QListWidget()
    layout.addWidget(events)
    layout.addWidget(QLabel("Nothing here sends a request. Codex and Gemini starts stay held."))
    last_check = [0.0]

    def tick():
        now = CLOCK()
        state = "offline" if service.offline else "online"
        # The scheduler checks once per tick, so a tick never covers more than a simulated minute.
        window.automation_timer.setInterval(int(max(100, 60_000 / max(CLOCK.speed, 1))))
        upcoming = {"reply": "answered normally", "unclear": "goes unanswered", "refused": "turned away"}[service.next_start]
        switch = "starts allowed" if service.switch_on else "starts stopped"
        when.setText(f"{_clock_text(now)}  ·  {CLOCK.speed:g}× speed  ·  {state}  ·  {switch}  ·  next start: {upcoming}")
        window.monitor_snapshot = provider.read_usage_snapshot()
        window.antigravity.present(_gemini_buckets(start), now - 30)
        if now - last_check[0] >= 600:
            # The dashboard reads Claude about every ten simulated minutes.
            last_check[0] = now
            window.claude.check()
        window.refresh_view()
        if events.count() != len(service.events):
            events.clear()
            events.addItems([f"{_clock_text(at)}  {text}" for at, text in reversed(service.events)])

    timer = QTimer(panel)
    timer.timeout.connect(tick)
    timer.start(500)
    tick()
    panel.resize(560, 360)
    return app, window, panel, service, folder


def run() -> int:
    """Open the simulated app and its control panel."""
    from unittest.mock import patch
    app, window, panel, _service, folder = build()
    window.show()
    panel.show()
    try:
        return app.exec()
    finally:
        patch.stopall()
        folder.cleanup()

"""Weeks of Codex scheduling in seconds, against a pretend Codex.

The window, controller, history and saved settings are the real ones. Only the
clock and Codex itself are made up. The pretend Codex fails the test if it gets
a request while a window is running, or twice within five hours.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from sentinel.app_controller import ApplicationController
from sentinel.app_state import AppStateStore, next_start
from sentinel.desktop import MainWindow
from sentinel.history import SafeHistory
from sentinel.presentation import operational_presentation
from sentinel.protocol import AuthenticationUnavailableError
from sentinel.provider_runtime import CodexOperationRunner
from sentinel.providers import CodexProvider
from sentinel.schedule import CONTINUOUS, DAILY, WEEKLY
from sentinel.startup import StartupState
from sentinel.transport import AppServerUnavailableError, TransportTimeoutError


HOUR = 3600
WINDOW = 5 * HOUR
MODEL = {"id": "gpt-5.6-luna", "isDefault": True, "hidden": False, "upgrade": None,
         "supportedReasoningEfforts": [{"reasoningEffort": "low"}], "defaultReasoningEffort": "low"}


def at(day: int, hour: int = 0, minute: int = 0) -> float:
    return datetime(2026, 10, day, hour, minute).timestamp()


class Codex:
    """One account's window, the way Codex reports it: an idle one always ends five hours from now."""

    def __init__(self, now: float):
        self.now = now
        self.reset = 0.0
        self.used = 0
        self.weekly = 20
        self.week_ends = int(now) + 3 * 86400
        self.week_only = lambda _now: False
        self.requests: list[float] = []
        self.offline = lambda _now: False
        self.signed_out = False
        self.lose_reply = lambda: None  # "before" or "after" the request counts
        self.broken: list[str] = []
        self.version = 1

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    @property
    def running(self) -> bool:
        return self.now < self.reset

    def open(self, used: int = 5) -> None:
        """The person uses Codex."""
        if not self.running:
            self.reset = float(int(self.now) + WINDOW)
            self.used = 0
        self.used = min(100, self.used + used)

    # ---- what the app-server answers ------------------------------------------
    codex_version = "codex-cli 1.0.0"

    @property
    def client(self):
        return self

    def connect(self):
        self.sleep(0.4)
        if self.offline(self.now):
            raise AppServerUnavailableError()
        if self.signed_out:
            raise AuthenticationUnavailableError()
        return self

    def close(self) -> None:
        pass

    def read_rate_limits(self) -> dict:
        if self.offline(self.now):
            raise TransportTimeoutError()
        reset = int(self.reset) if self.running else int(self.now) + WINDOW
        used = self.used if self.running else 0
        while self.week_ends <= self.now:
            self.week_ends += 7 * 86400
        if self.week_only(self.now):
            return {"rateLimitsByLimitId": {"codex": {"limitId": "codex", "secondary": None, "primary": {
                "usedPercent": self.weekly, "windowDurationMins": 10080, "resetsAt": self.week_ends}}}}
        return {"rateLimitsByLimitId": {"codex": {
            "limitId": "codex",
            "primary": {"usedPercent": used, "windowDurationMins": 300, "resetsAt": reset},
            "secondary": {"usedPercent": self.weekly, "windowDurationMins": 10080,
                          "resetsAt": self.week_ends}}}}

    def drain_rate_limit_notifications(self) -> list:
        return []

    def list_models(self) -> list[dict]:
        return [MODEL]

    def start_thread(self, _params) -> str:
        if self.offline(self.now):
            raise TransportTimeoutError()
        return "thread"

    def start_turn(self, _params) -> None:
        lost = self.lose_reply()
        if lost == "before":
            raise TransportTimeoutError()
        self.sleep(0.5)
        if self.running:
            self.broken.append(f"sent at {self.when()} while a window was running")
        if self.requests and self.now - self.requests[-1] < WINDOW - 5:
            self.broken.append(f"sent twice within five hours, at {self.when()}")
        self.requests.append(self.now)
        self.open(1)
        if lost == "after":
            raise TransportTimeoutError()

    def await_turn_end(self, *, timeout: float) -> str:
        self.sleep(3)
        return "turn_completed"

    def when(self) -> str:
        return datetime.fromtimestamp(self.now).strftime("%a %H:%M:%S")


class SameThread:
    """Runs each background check on the spot, in order."""

    def start(self, worker) -> None:
        worker.run()


class Startup:
    def is_enabled(self) -> bool:
        return False

    def state(self) -> StartupState:
        return StartupState.OFF

    def set_enabled(self, _enabled: bool) -> None:
        pass


class SimulatedApp(unittest.TestCase):
    """The real window and controller, with the pretend Codex and its clock."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.window = None
        self.addCleanup(lambda: self.window and self.close_app())
        self.begin(at(5, 21))

    def begin(self, now: float) -> None:
        for old in self.folder.glob("*.json*"):
            old.unlink()
        self.codex = Codex(now)
        for name in ("sentinel.desktop.time.time", "sentinel.app_controller.time.time"):
            patcher = patch(name, lambda: self.codex.now)
            patcher.start()
            self.addCleanup(patcher.stop)

    def open_app(self) -> None:
        self.history = SafeHistory(self.folder / "history.jsonl")
        self.history.repair(now=self.codex.now)  # the app does this first
        runner = CodexOperationRunner(self.history, session_factory=self.codex.connect,
                                      clock=lambda: self.codex.now, sleep=self.codex.sleep)
        provider = CodexProvider(history=self.history, executable_finder=lambda: Path("codex.exe"),
                                 identity_reader=lambda _path: f"codex:{self.codex.version}", version_reader=lambda _path: "1.0.0",
                                 operation_runner=runner, now=lambda: self.codex.now)
        self.controller = ApplicationController([provider], AppStateStore(self.folder / "app-state.json"),
                                                error_history=self.history)
        self.controller.start()
        # Drawing is tested elsewhere, and is most of the time a tick takes.
        with patch.object(MainWindow, "refresh_clock"):
            self.window = MainWindow(self.controller, {"codex": provider}, Startup(),
                                     confirm_enable=lambda: True, confirm_bootstrap=lambda: True)
        self.window.refresh_clock = lambda **_kwargs: None
        self.window.clock_timer.stop()
        self.window.automation_timer.stop()
        self.window.thread_pool = SameThread()

    def close_app(self) -> None:
        self.window.force_close = True
        self.window.close()
        self.window.deleteLater()
        self.window = None

    def schedule(self, mode: str, hour: int = 6) -> None:
        self.controller.set_schedule_mode(mode)
        self.controller.set_daily_start_time(hour, 0)
        if mode == WEEKLY:
            self.controller.set_weekly_start_times(((hour, 0),) * 7)
        self.window._automation_toggled(True)

    def until(self, end: float, step: float = 60) -> None:
        while self.codex.now < end:
            if self.window is not None:
                self.window.evaluate_automation()
            self.codex.now += step

    def starts(self) -> list[str]:
        return [datetime.fromtimestamp(sent).strftime("%d %H") for sent in self.codex.requests]


class Weeks(SimulatedApp):
    # ---- a new person ------------------------------------------------------------
    def test_a_new_person_gets_the_first_start_they_scheduled(self):
        """No window has ever been seen. They pick 6:00 and go to bed."""
        for mode in (DAILY, WEEKLY):
            with self.subTest(mode=mode):
                self.begin(at(5, 21))
                self.open_app()
                self.schedule(mode)
                self.until(at(6, 5, 59))
                self.assertEqual([], self.starts())
                self.until(at(6, 8))
                self.assertEqual(["06 06"], self.starts())
                self.until(at(7, 8))
                self.assertIn("07 06", self.starts())
                self.assertEqual([], self.codex.broken)
                self.close_app()

    def test_following_every_reset_still_asks_before_the_first_start(self):
        self.open_app()
        self.schedule(CONTINUOUS)
        self.until(at(7, 12), step=300)
        self.assertEqual([], self.starts())

    def test_an_idle_window_is_never_promised_as_a_start_time(self):
        """Idle windows always read as ending in five hours. No screen may count on that."""
        self.open_app()
        self.schedule(CONTINUOUS)
        self.until(at(5, 21, 10))
        state = self.controller.states["codex"]
        self.assertEqual("UNANCHORED", state.quota_state)
        self.assertIsNone(next_start(self.controller.settings, state, now=self.codex.now))

    def test_turning_it_on_after_todays_time_waits_for_tomorrow(self):
        for mode in (DAILY, WEEKLY):
            with self.subTest(mode=mode):
                self.begin(at(5, 10))
                self.open_app()
                self.schedule(mode)
                self.until(at(6, 5, 59), step=300)
                self.assertEqual([], self.starts())
                self.until(at(6, 6, 5))
                self.assertEqual(1, len(self.codex.requests))
                self.close_app()

    def test_moving_the_time_never_sends_for_a_time_already_gone(self):
        self.begin(at(5, 7))
        self.open_app()
        self.schedule(DAILY, hour=9)
        self.until(at(5, 8))
        self.controller.set_daily_start_time(6, 0)
        self.until(at(6, 5, 59), step=300)
        self.assertEqual([], self.starts())
        self.until(at(6, 6, 5))
        self.assertEqual(["06 06"], self.starts())

    # ---- things that go wrong ------------------------------------------------------
    def test_one_lost_request_does_not_end_the_schedule(self):
        """Codex may or may not have got it, so nothing more goes out while its window could be running."""
        for lost, starts in (("before", ["06 11", "07 06", "08 06"]), ("after", ["06 06", "07 06", "08 06"])):
            with self.subTest(lost=lost):
                self.begin(at(5, 21))
                self.codex.open()
                self.open_app()
                self.schedule(DAILY)
                self.codex.lose_reply = lambda: lost if self.codex.now < at(6, 7) else None
                self.until(at(6, 11, 10))
                self.assertEqual(1, len(self.history.trigger_attempts()))
                self.until(at(8, 8))
                self.assertEqual(starts, self.starts())
                self.assertEqual([], self.codex.broken)
                self.close_app()

    def test_a_lost_request_keeps_following_resets_later(self):
        self.codex.open()
        self.open_app()
        self.schedule(CONTINUOUS)
        self.codex.lose_reply = lambda: "before" if self.codex.now < at(6, 4) else None
        self.until(at(7, 12))
        self.assertGreaterEqual(len(self.codex.requests), 5)
        self.assertEqual([], self.codex.broken)

    def test_an_outage_over_the_chosen_time_only_delays_the_start(self):
        for known in (True, False):
            with self.subTest(known=known):
                self.begin(at(5, 21))
                if known:
                    self.codex.open()
                self.open_app()
                self.schedule(DAILY)
                self.codex.offline = lambda now: at(6, 5) < now < at(6, 9)
                self.until(at(6, 11))
                self.assertEqual(1, len(self.codex.requests))
                self.close_app()

    def test_an_outage_while_setting_up_heals_without_a_click(self):
        self.codex.offline = lambda now: now < at(5, 23, 30)
        self.open_app()
        self.schedule(DAILY)
        self.until(at(6, 8))
        self.assertEqual(["06 06"], self.starts())

    def test_signing_back_in_is_enough(self):
        self.codex.open()
        self.open_app()
        self.schedule(DAILY)
        self.until(at(5, 22))
        self.codex.signed_out = True
        self.until(at(7, 20))
        self.assertEqual([], self.starts())
        self.codex.signed_out = False
        self.until(at(8, 8))
        self.assertEqual(["08 06"], self.starts()[-1:])

    def test_days_without_a_five_hour_limit_pause_the_schedule_and_its_return_resumes_it(self):
        """OpenAI took the limit away in July 2026 and brought it back in August."""
        for mode, starts in ((DAILY, 1), (WEEKLY, 3), (CONTINUOUS, 3)):
            with self.subTest(mode=mode):
                self.begin(at(5, 21))
                self.codex.open()
                self.open_app()
                self.schedule(mode)
                self.until(at(7, 12), step=120)
                gone = len(self.codex.requests)
                self.codex.week_only = lambda now: now < at(11, 12)
                self.codex.reset = 0.0
                self.until(at(11, 12), step=300)
                self.assertEqual(gone, len(self.codex.requests))
                shown = operational_presentation(
                    self.controller.settings, self.controller.states["codex"], now=self.codex.now)
                self.assertEqual("no_five_hour", shown.kind)
                self.close_app()
                self.open_app()
                self.until(at(13, 8), step=120)
                self.assertGreaterEqual(len(self.codex.requests) - gone, starts, self.starts())
                self.assertEqual([], self.codex.broken)
                self.close_app()

    def test_a_codex_update_neither_loses_nor_moves_the_start(self):
        """Codex updates itself often, and an idle window then looks like it ends in five hours."""
        for mode in (DAILY, WEEKLY):
            for updated in (at(6, 21), at(7, 2, 30)):
                with self.subTest(mode=mode, updated=updated):
                    self.begin(at(5, 21))
                    self.codex.open()
                    self.open_app()
                    self.schedule(mode)
                    self.until(updated)
                    before = self.starts()
                    self.codex.version += 1
                    self.until(at(7, 5, 59))
                    if mode == DAILY:
                        self.assertEqual(before, self.starts())
                    self.until(at(7, 8))
                    self.assertEqual("07 06", self.starts()[-1])
                    self.close_app()

    def test_one_locked_save_does_not_stop_the_schedule(self):
        self.codex.open()
        self.open_app()
        self.schedule(DAILY)
        self.until(at(5, 22))
        with patch("sentinel.app_state.os.replace", side_effect=PermissionError("in use")):
            self.controller.update_provider_state(self.controller.states["codex"])
        self.assertIsNotNone(self.controller.persistence_error)
        self.until(at(6, 8))
        self.assertEqual(["06 06"], self.starts())

    def test_a_power_cut_keeps_the_schedule(self):
        """Windows can leave a file that was being written full of zeros."""
        for name in ("app-state.json", "history.jsonl"):
            with self.subTest(name=name):
                self.begin(at(5, 21))
                self.codex.open()
                self.open_app()
                self.schedule(DAILY)
                self.until(at(5, 22))
                self.close_app()
                path = self.folder / name
                if name == "app-state.json":
                    path.write_bytes(b"\0" * path.stat().st_size)
                else:
                    with path.open("ab") as stream:
                        stream.write(b'{"event":"observ' + b"\0" * 64)
                self.open_app()
                self.assertTrue(self.controller.settings.automation_enabled)
                self.until(at(7, 8))
                self.assertIn("07 06", self.starts())
                self.assertEqual([], self.codex.broken)
                self.close_app()

    # ---- everything at once ----------------------------------------------------------
    def test_random_weeks_never_send_twice_and_never_get_stuck(self):
        for seed in range(int(os.environ.get("USAGELOOP_SOAK", "12"))):
            with self.subTest(seed=seed):
                self.soak(random.Random(seed))

    def soak(self, dice: random.Random) -> None:
        """Sleep, restarts, outages, lost replies, sign-outs, damaged saves and the person's own use."""
        self.begin(at(5, 12))
        codex, end = self.codex, at(12, 12)
        outages = [(start, start + dice.choice((120, 1200, 3 * HOUR)))
                   for start in (at(5, 12) + dice.uniform(0, 6 * 24 * HOUR) for _ in range(8))]
        codex.offline = lambda now: any(start < now < stop for start, stop in outages)
        unclear = dice.choice((0, 0.2, 0.5))
        codex.lose_reply = lambda: dice.choice(("before", "after")) if dice.random() < unclear else None
        mode = dice.choice((DAILY, DAILY, WEEKLY, CONTINUOUS))
        if mode == CONTINUOUS or dice.random() < 0.5:
            codex.open()
        self.open_app()
        self.schedule(mode, hour=dice.choice((4, 6, 9)))
        while codex.now < end:
            self.until(codex.now + dice.uniform(0.2, 5) * HOUR, step=dice.choice((60, 240)))
            event = dice.random()
            if event < 0.2:
                codex.now += dice.uniform(0.1, 9) * HOUR  # the PC sleeps
            elif event < 0.4 and not codex.offline(codex.now):
                codex.open(dice.choice((2, 30)))
            elif event < 0.5:
                self.close_app()
                if dice.random() < 0.3:
                    with (self.folder / "history.jsonl").open("ab") as stream:
                        stream.write(b'{"event":"trig')
                codex.now += dice.uniform(0, 3) * HOUR
                self.open_app()
            elif event < 0.55:
                with patch("sentinel.app_state.os.replace", side_effect=PermissionError("in use")):
                    self.controller.update_provider_state(self.controller.states["codex"])
        # Two quiet days at the end. Whatever happened before, the routine has to be working again.
        codex.lose_reply = lambda: None
        codex.offline = lambda _now: False
        before = len(codex.requests)
        self.until(end + 48 * HOUR, step=120)
        self.assertEqual([], codex.broken)
        self.assertGreaterEqual(len(codex.requests) - before, {DAILY: 1, WEEKLY: 4, CONTINUOUS: 6}[mode],
                                (mode, self.controller.states["codex"]))
        self.close_app()


if __name__ == "__main__":
    unittest.main()

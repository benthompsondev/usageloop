"""Days of Gemini scheduling against a simulated Google with its own clock.

The real controls, history file, guard and runner are used. Only the CLI, the
clock and the waiting are simulated, so a missed day, a lost confirmation or a
second request shows up the way a person would meet it.
"""
from datetime import datetime
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from sentinel.agy import Bucket
from sentinel.agy_runtime import AgyBlocked, AgyHistory, AgyOperationRunner
from sentinel.agy_schedule import AgySchedule
from sentinel.agy_trigger import AGY_MODEL
from sentinel.app_controller import ApplicationController
from sentinel.app_state import AppSettings, AppStateStore
from sentinel.schedule import CONTINUOUS, DAILY, WEEKLY
from sentinel.single_instance import SingleInstanceGuard
from sentinel.trigger import TriggerRunResult


HOUR = 3600
TAG = "a" * 64


def at(day, hour, minute=0, second=0):
    """Local time in a December week: the 14th is a Monday."""
    return datetime(2026, 12, day, hour, minute, second).timestamp()


class Google:
    """One account. ``now`` is this PC's clock; Google's runs ``fast`` seconds behind it."""

    def __init__(self, now):
        self.now, self.fast, self.delay = float(now), 0.0, 1.0
        self.account_tag, self.model, self.version = TAG, AGY_MODEL, "1.5.32"
        self.reset, self.full, self.week = None, False, 94.0
        self.renews = False
        self.lapses = 40 * 60  # a renewed window nobody uses goes away again
        self.faults = []      # raised by the next reads, oldest first
        self.offline = lambda now: False
        self.week_only = lambda now: False
        self.result = "headless_success"
        #: Whether an unclear request still reached Google and opened a window.
        self.accepts = False
        self.request_takes = 3
        self.starts, self.reads = [], 0
        self.taken_until = 0  # when any window the last request could be in is over

    def true(self):
        return self.now - self.fast

    def open(self, hours=5.0):
        """The person uses Gemini themselves."""
        self.reset, self.full = int(self.true() + hours * HOUR), False

    def _settle(self):
        while self.reset is not None and self.reset <= self.true():
            self.reset, self.full = (
                (self.reset + 5 * HOUR, True) if self.renews and not self.full else (None, False))
        if self.full and self.true() > self.reset - 5 * HOUR + self.lapses:
            self.reset, self.full = None, False

    def sleep(self, seconds):
        self.now += seconds

    def preflight(self):
        self.now += 9
        if self.faults:
            fault = self.faults.pop(0)
            if fault is not None:
                raise fault
        if self.offline(self.now):
            raise AgyBlocked("usage_unavailable")

    def check_account(self):
        pass

    def read_usage(self):
        self.reads += 1
        self.now += self.delay
        if self.offline(self.now):
            raise AgyBlocked("usage_unavailable")
        if self.week_only(self.now):
            raise AgyBlocked("weekly_only")
        self._settle()
        reset = int(self.true() + 5 * HOUR) if self.reset is None else self.reset
        idle = self.reset is None or self.full
        return (Bucket("5h", 100 if idle else 99.2, reset), Bucket("weekly", self.week, int(self.true() + 400000)))

    def run(self, *, on_request_starting):
        self.now += 1
        on_request_starting()
        submitted = self.now
        self._settle()
        assert self.reset is None or self.full, "sent while a window was running"
        # A request can join a window Google already opened, so two can be closer than
        # five hours. They still need a window each, even if the first one got lost.
        assert self.true() >= self.taken_until - 5, "two requests in one window"
        self.taken_until = self.reset or self.true() + 5 * HOUR
        self.starts.append(self.now)
        self.now += self.request_takes
        if self.result == "headless_success" or self.accepts:
            # A renewed window keeps the end Google already gave it.
            self.reset, self.full = self.reset or int(self.true() + 5 * HOUR - 2), False
        return TriggerRunResult(self.result, True, submitted)


@unittest.skipUnless(os.name == "nt", "Windows desktop scheduler")
class Scheduling(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch("sentinel.agy_runtime.SingleInstanceGuard",
                                lambda name: SingleInstanceGuard(name + "-" + self.root.name, lock_root=self.root)))
        self.google = Google(at(14, 12))
        self.enterContext(patch("sentinel.schedule_controls.time", Mock(time=lambda: self.google.now)))
        self.enterContext(patch("sentinel.agy_controls.AgyHeadlessRunner", side_effect=lambda *a, **k: self.google))
        self.enterContext(patch("sentinel.agy_controls.AgyOperationRunner", side_effect=lambda cli, history, **k: (
            AgyOperationRunner(cli, history, clock=lambda: cli.now, sleep=cli.sleep, cancelled=k["cancelled"]))))
        self.history = AgyHistory(self.root / "agy-gemini.jsonl")
        self.panel = None

    def open_app(self, **plan):
        """Launch the desktop app's Gemini controls. The saved schedule and history persist."""
        from PySide6.QtWidgets import QWidget
        from sentinel.agy_controls import AgyControls
        if self.panel is not None:
            self.close_app()
        window = QWidget()
        self.addCleanup(window.close)
        window.controller = ApplicationController([], AppStateStore(self.root / "state.json"))
        window.controller.start()
        if plan:
            window.controller.settings = AppSettings(
                antigravity_enabled=True, agy_schedule=AgySchedule(True, account_tag=TAG, **plan))
            window.controller.store.save(window.controller.settings, {})
        window.antigravity = Mock()
        self.panel = AgyControls(window)
        self.row = self.panel.make_row()
        return self.panel

    def close_app(self):
        self.panel.cancel()
        self.panel = None

    def tick(self):
        from PySide6.QtCore import QThreadPool
        self.panel.evaluate()
        for _ in range(3):  # a saved or finished check can start the next one
            # Only a stuck check should fail this. Each start is flushed to disk, which a busy machine can hold up for seconds.
            self.assertTrue(QThreadPool.globalInstance().waitForDone(60_000))
            self.app.processEvents()

    def until(self, when):
        while self.google.now < when:
            self.tick()
            self.google.now += 15

    def asleep_until(self, when):
        self.google.now = float(when)

    def clock(self, stamp):
        return datetime.fromtimestamp(stamp).strftime("%d %H:%M")

    def started(self):
        return [self.clock(stamp) for stamp in self.google.starts]

    def states(self):
        return [attempt.state for attempt in self.history.trigger_attempts()]

    def shown(self):
        return " | ".join(label.text() for label in self.row.findChildren(type(self.row.text)) if label.text())

    def listed(self):
        from sentinel.history_page import provider_rows
        self.history.account_tag = TAG
        return [(self.clock(row.at), row.title, row.pill, row.detail)
                for row in provider_rows("agy", self.history.recent_events(limit=40))]

    # ---- the ordinary day ------------------------------------------------
    def test_daily_start_every_morning_and_history_calls_it_scheduled(self):
        self.open_app(mode=DAILY)
        self.until(at(17, 12))
        self.assertEqual(["15 04:00", "16 04:00", "17 04:00"], self.started())
        self.assertEqual(["verified"] * 3, self.states())
        self.assertEqual({"Scheduled start"}, {row[1] for row in self.listed()})

    def test_row_says_what_the_last_start_did_after_its_window_ended(self):
        self.open_app(mode=DAILY)
        self.until(at(15, 23))
        self.assertIn("Next start: Tomorrow at 4:00 AM", self.shown())
        self.assertIn("Last start: Today at 4:00 AM", self.shown())
        self.assertIn("Window confirmed until 9:00 AM", self.shown())
        self.open_app()  # and after a restart
        self.assertIn("Window confirmed until 9:00 AM", self.shown())

    def test_a_schedule_stuck_on_sign_in_alerts_once_until_it_works_again(self):
        self.open_app(mode=DAILY)
        alerts = []
        self.panel.window.notification_requested = Mock(emit=lambda title, text: alerts.append((title, text)))
        self.google.faults = [AgyBlocked("sign_in_required")] * 2
        self.until(at(16, 12))
        self.assertEqual(["Gemini schedule needs attention"], [title for title, _text in alerts])
        self.assertIn("Sign in", alerts[0][1])
        self.until(at(17, 12))
        self.assertEqual(["17 04:00"], self.started())
        self.google.faults = [AgyBlocked("sign_in_required")]
        self.until(at(18, 12))
        self.assertEqual(2, len(alerts))

    def test_a_passing_failure_does_not_alert(self):
        self.open_app(mode=DAILY)
        self.panel.window.notification_requested = Mock()
        self.google.faults = [AgyBlocked("usage_unavailable")] * 5
        self.until(at(16, 12))
        self.panel.window.notification_requested.emit.assert_not_called()

    def test_a_confirmed_start_refreshes_the_dashboard_reading_once(self):
        self.open_app(mode=DAILY)
        self.until(at(15, 3, 59))
        self.panel.window.antigravity.check.assert_not_called()
        self.until(at(15, 4, 30))
        self.panel.window.antigravity.check.assert_called_once()

    def test_continuous_and_weekly_keep_going(self):
        self.google.open(2)
        self.open_app(mode=CONTINUOUS)
        self.until(at(15, 12))
        self.assertEqual(["14 14:01", "14 19:03", "15 00:05", "15 05:07", "15 10:09"], self.started())
        self.assertEqual({"Start after a reset", "Window already running"}, {row[1] for row in self.listed()})

    def test_days_without_a_five_hour_limit_pause_the_schedule_and_its_return_resumes_it(self):
        for mode, starts in ((DAILY, 1), (WEEKLY, 3), (CONTINUOUS, 3)):
            with self.subTest(mode=mode):
                self.google = Google(at(14, 12))
                self.google.open(2)
                self.history.path.unlink(missing_ok=True)
                self.open_app(mode=mode)
                self.until(at(15, 12))
                before = len(self.google.starts)
                self.google.week_only = lambda now: now < at(18, 12)
                self.google.reset = None
                self.until(at(18, 12))
                self.assertEqual(before, len(self.google.starts))
                self.assertIn("Only a weekly limit is available", self.shown())
                self.until(at(20, 8))
                self.assertGreaterEqual(len(self.google.starts) - before, starts, self.started())

    def test_weekly_rests_overnight_then_takes_the_first_start(self):
        self.google.now = at(15, 3, 30)
        self.open_app(mode=WEEKLY)
        self.until(at(16, 5))
        self.assertEqual(["15 04:00", "15 09:02", "15 14:04", "15 19:06", "16 04:00"], self.started())
        self.assertEqual("Scheduled start", self.listed()[0][1])

    def test_a_window_google_renewed_is_kept_with_one_start(self):
        """Left alone, a renewed window goes away within the hour, and the next four hours have none."""
        self.google.renews = True
        self.google.open(2)
        self.open_app(mode=CONTINUOUS)
        self.until(at(15, 9))
        self.assertEqual(["14 14:01", "14 19:01", "15 00:01", "15 05:01"], self.started())
        self.assertEqual(["verified"] * 4, self.states())
        self.assertEqual((at(15, 10), False), (self.google.reset, self.google.full))  # Google's own times
        self.assertEqual({"Start after a reset", "Window already running"}, {row[1] for row in self.listed()})

    def test_a_renewed_window_nobody_uses_does_not_cost_the_chosen_start(self):
        for ended in (at(15, 3, 25), at(15, 2)):
            with self.subTest(ended=ended):
                self.google = Google(at(14, 12))
                self.history.path.unlink(missing_ok=True)
                self.google.renews = True
                self.google.reset = int(ended)
                self.open_app(mode=DAILY)
                self.until(at(15, 5))
                self.assertEqual((["15 04:00"], ["verified"]), (self.started(), self.states()))
                self.assertGreater(self.google.reset, at(15, 8))
                self.assertFalse(self.google.full)

    def test_a_renewed_window_in_use_is_left_alone(self):
        self.google.renews = True
        self.google.reset = int(at(15, 3, 25))
        self.open_app(mode=DAILY)
        self.until(at(15, 3, 40))
        self.google._settle()
        self.google.full = False  # the person uses Gemini
        self.until(at(15, 5))
        self.assertEqual([], self.started())
        self.assertIn("Skipped: Today at 4:00 AM · A window was already running, so nothing was sent.", self.shown())

    def test_an_unused_window_from_elsewhere_is_called_running_not_a_fault(self):
        # Fixed by four readings, but on no clock this schedule ever confirmed.
        self.google.reset, self.google.full = int(at(15, 6, 7, 11)), True
        self.google.lapses = 5 * HOUR
        self.open_app(mode=DAILY)
        self.until(at(15, 5))
        self.assertEqual([], self.started())
        self.assertIn("Skipped: Today at 4:00 AM · A window was already running, so nothing was sent.", self.shown())
        self.assertNotIn("Needs attention", self.shown())
        self.assertIsNone(self.history.latest_reset())
        self.until(at(16, 5))
        self.assertEqual(["16 04:00"], self.started())

    # ---- a day that did not start says so ---------------------------------
    def test_asleep_through_the_start_is_recorded_and_the_next_day_runs(self):
        self.open_app(mode=DAILY)
        self.until(at(15, 1))
        self.asleep_until(at(15, 7))
        self.tick()
        self.assertEqual([], self.started())
        self.assertEqual([("15 04:00", "Scheduled start", "Skipped", "This PC was asleep, so nothing was sent.")],
                         self.listed())
        self.assertIn("This PC was asleep", self.shown())
        self.until(at(16, 5))
        self.assertEqual(["16 04:00"], self.started())
        self.assertEqual(2, len(self.listed()))

    def test_app_closed_through_the_start_is_recorded_after_reopening(self):
        self.open_app(mode=DAILY)
        self.until(at(15, 1))
        self.close_app()
        self.asleep_until(at(15, 7))
        self.open_app()
        self.tick()
        self.assertEqual([("15 04:00", "Scheduled start", "Skipped", "UsageLoop wasn’t running, so nothing was sent.")],
                         self.listed())
        self.open_app()
        self.tick()
        self.assertEqual(1, len(self.listed()))

    def test_waking_or_reopening_inside_the_grace_period_still_starts(self):
        for resume in (lambda: None, self.open_app):
            with self.subTest(resume=resume):
                day = 15 + len(self.google.starts)
                if self.panel is None:
                    self.open_app(mode=DAILY)
                self.until(at(day, 1))
                self.asleep_until(at(day, 4, 8))
                resume()
                self.tick()
                self.assertEqual("%d 04:08" % day, self.started()[-1])

    def test_a_window_already_running_at_the_chosen_time_is_explained(self):
        self.open_app(mode=DAILY)
        self.until(at(15, 0, 40))
        self.google.open(5)
        self.until(at(15, 12))
        self.assertEqual([], self.started())
        self.assertEqual([("15 04:00", "Scheduled start", "Skipped", "A window was already running, so nothing was sent.")],
                         self.listed())

    def test_a_full_fixed_clock_nobody_vouched_for_sends_nothing_and_keeps_its_readings(self):
        self.google.reset, self.google.full, self.google.lapses = int(at(15, 7)), True, 5 * HOUR
        self.open_app(mode=DAILY)
        self.until(at(15, 5))
        self.assertEqual([], self.started())
        self.assertEqual([("15 04:00", "Skipped")], [(row[0], row[2]) for row in self.listed()])
        self.assertIsNone(self.history.latest_reset())
        self.assertIn('"ANCHORED"', self.history.path.read_text())

    def test_low_weekly_allowance_is_recorded(self):
        self.google.week = 0.4
        self.open_app(mode=DAILY)
        self.until(at(15, 5))
        self.assertEqual([], self.started())
        self.assertEqual([("15 04:00", "Scheduled start", "Skipped", "Weekly allowance too low. Starts are on hold.")],
                         self.listed())

    def test_turning_on_editing_or_pausing_never_invents_a_missed_start(self):
        self.google.now = at(15, 10)
        panel = self.open_app(mode=DAILY)
        self.until(at(15, 11))
        panel.toggle_pause()
        self.until(at(16, 3))
        panel.disable()
        self.until(at(16, 12))
        self.open_app()
        self.tick()
        self.assertEqual(([], []), (self.started(), self.listed()))

    # ---- trouble before anything is sent ----------------------------------
    def test_a_brief_problem_at_the_chosen_time_does_not_cost_the_day(self):
        for fault in (subprocess.TimeoutExpired("agy", 25), AgyBlocked("preflight_failed"), OSError("busy file"),
                      AgyBlocked("runtime_changed"), AgyBlocked("usage_unavailable")):
            with self.subTest(fault=repr(fault)):
                self.google = Google(at(14, 12))
                self.history.path.unlink(missing_ok=True)
                self.open_app(mode=DAILY)
                self.google.faults = [fault]
                self.until(at(15, 5))
                self.assertEqual(1, len(self.started()))
                self.assertEqual(["verified"], self.states())

    def test_another_copy_holding_the_lock_is_not_a_lost_day(self):
        self.open_app(mode=DAILY)
        self.until(at(15, 3, 59))
        other = SingleInstanceGuard("UsageLoop-Antigravity-Gemini-" + self.root.name, lock_root=self.root)
        self.assertTrue(other.acquire())
        self.until(at(15, 4, 1))
        other.close()
        self.until(at(15, 5))
        self.assertEqual(["15 04:02"], self.started())

    def test_every_retry_failing_records_the_reason_once(self):
        self.open_app(mode=DAILY)
        self.google.offline = lambda now: at(15, 3) < now < at(15, 6)
        self.until(at(15, 12))
        self.assertEqual([], self.started())
        self.assertEqual([("15 04:00", "Skipped")], [(row[0], row[2]) for row in self.listed()])
        self.assertIn("Couldn’t read Antigravity limits", self.listed()[0][3])

    def test_a_lost_morning_does_not_use_up_the_next_mornings_retries(self):
        self.open_app(mode=DAILY)
        self.google.offline = lambda now: at(15, 3) < now < at(15, 6) or at(16, 3, 59) < now < at(16, 4, 1)
        self.until(at(16, 5))
        self.assertEqual(1, len(self.started()), self.listed())
        self.assertTrue(at(16, 4) < self.google.starts[0] < at(16, 4, 10), self.started())

    def test_hours_offline_do_not_end_a_continuous_schedule(self):
        self.google.open(2)
        self.open_app(mode=CONTINUOUS)
        self.google.offline = lambda now: at(14, 13, 50) < now < at(14, 17)
        self.until(at(15, 1))
        self.assertEqual(2, len(self.started()), self.started())
        self.assertTrue(at(14, 17) < self.google.starts[0] < at(14, 18, 15), self.started())

    def test_continuous_notices_a_window_opened_later(self):
        self.open_app(mode=CONTINUOUS)
        self.until(at(14, 13))
        self.google.open(5)
        opened = self.google.reset
        self.until(at(14, 20))
        self.assertEqual(1, len(self.started()))
        self.assertTrue(opened + 60 <= self.google.starts[0] <= opened + 180, self.started())

    # ---- clocks ------------------------------------------------------------
    def test_a_pc_clock_that_drifted_still_confirms_the_start(self):
        for fast in (-25, -12, 12, 25):
            with self.subTest(fast=fast):
                self.google = Google(at(14, 12))
                self.google.fast = fast
                self.history.path.unlink(missing_ok=True)
                self.open_app(mode=DAILY)
                self.until(at(16, 5))
                self.assertEqual(["verified"] * 2, self.states())

    def test_a_clock_too_far_off_sends_nothing_and_says_why(self):
        for fast in (-600, -90, 45, 600):
            with self.subTest(fast=fast):
                self.google = Google(at(14, 12))
                self.google.fast = fast
                self.history.path.unlink(missing_ok=True)
                self.open_app(mode=DAILY)
                self.until(at(15, 5))
                self.assertEqual([], self.started())
                self.assertIn("clock", self.listed()[0][3])

    def test_a_time_zone_change_is_picked_up_without_a_restart(self):
        code = ("import os\nfrom datetime import datetime\nfrom sentinel.schedule import refresh_timezone\n"
                "datetime.fromtimestamp(0)\nos.environ['TZ'] = 'XXX-9'\n"
                "stale = datetime.fromtimestamp(0).hour\nrefresh_timezone()\n"
                "print(stale, datetime.fromtimestamp(0).hour)")
        shown = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                               env={**os.environ, "TZ": "XXX+3"}).stdout.split()
        self.assertEqual(["21", "9"], shown)

    @unittest.skipUnless(os.environ.get("GITHUB_ACTIONS"), "Changes the whole PC's time zone")
    def test_a_real_windows_time_zone_change_needs_the_refresh(self):
        before = subprocess.run(["tzutil", "/g"], capture_output=True, text=True, check=True).stdout.strip()
        self.addCleanup(subprocess.run, ["tzutil", "/s", before], check=True)
        subprocess.run(["tzutil", "/s", "UTC"], check=True)
        code = ("import subprocess\nfrom datetime import datetime\nfrom sentinel.schedule import refresh_timezone\n"
                "datetime.fromtimestamp(0)\nsubprocess.run(['tzutil', '/s', 'Tokyo Standard Time'], check=True)\n"
                "stale = datetime.fromtimestamp(86400).hour\nrefresh_timezone()\n"
                "print(stale, datetime.fromtimestamp(86400).hour)")
        shown = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout.split()
        self.assertEqual(["0", "9"], shown)

    def test_daylight_saving_days_have_exactly_one_start(self):
        from zoneinfo import ZoneInfo
        zone = ZoneInfo("America/Toronto")
        for day, hour in (((2027, 3, 14), 4), ((2027, 3, 14), 2), ((2026, 11, 1), 4), ((2026, 11, 1), 1)):
            for known in (False, True):
                with self.subTest(day=day, hour=hour, known=known):
                    plan = AgySchedule(True, DAILY, (hour, 30), account_tag=TAG)
                    begin = datetime(*day, tzinfo=zone).timestamp()
                    reset = int(begin - 14 * HOUR) if known else None
                    starts, handled, now = [], None, begin
                    while now < begin + 23 * HOUR:
                        chosen = plan.opportunity(now, reset, timezone=zone)
                        key = (chosen.mode, chosen.boundary or chosen.target)
                        if chosen.due(now) and key != handled:
                            starts.append(datetime.fromtimestamp(now, zone))
                            handled, reset = key, int(now + 5 * HOUR)
                        now += 15
                    self.assertEqual([day], [(s.year, s.month, s.day) for s in starts])
                    self.assertEqual((3 if hour == 2 else hour, 30), (starts[0].hour, starts[0].minute))

    # ---- the dashboard's own reading -----------------------------------------
    def view(self, *, reads_at, remaining=100.0, reset=None):
        from PySide6.QtWidgets import QApplication
        from sentinel.agy_usage import AntigravityReader
        reader = AntigravityReader(True)
        self.assertIsNotNone(QApplication.instance())
        reader.buckets = (Bucket("5h", remaining, reset), Bucket("weekly", 88.0, reads_at + 400000))
        reader.checked = reads_at
        reader.check = Mock()  # Only the simulated Google answers here.
        self.panel.window.antigravity = reader
        return self.panel.explain(reader.view(self.google.now), self.google.now)

    def test_card_and_schedule_agree_about_the_running_window(self):
        from sentinel.provider_view import countdown_text, date_text, window_state
        self.open_app(mode=DAILY)
        self.until(at(15, 4, 30))
        now, reset = self.google.now, self.google.reset
        older = self.view(reads_at=at(14, 20), reset=at(15, 1)).windows[0]
        self.assertEqual(("running", None, reset), (window_state(older, now), older.remaining, older.reset_at))
        same = self.view(reads_at=now - 60, remaining=99.2, reset=reset)
        self.assertEqual(("running", ""), (window_state(same.windows[0], now), same.note))
        renewed = self.view(reads_at=now - 60, reset=reset + 1).windows[0]
        self.assertEqual(("running", 100.0), (window_state(renewed, now), renewed.remaining))
        other = self.view(reads_at=now - 60, reset=now + 5 * HOUR - 60)
        self.assertEqual("idle", window_state(other.windows[0], now))
        self.assertIn("same Google account", other.note)
        # Hours later nothing is running, which is right for one start a day.
        self.google.now = at(15, 23)
        idle = self.view(reads_at=at(15, 22, 59), reset=at(16, 3, 59))
        self.assertEqual("No window running", countdown_text(idle.windows[0], self.google.now))
        self.assertEqual("Next start: Tomorrow at 4:00 AM", date_text(idle.windows[0], self.google.now))
        self.assertEqual("", idle.note)

    def test_card_follows_a_renewal_the_daily_schedule_did_not_look_for(self):
        from sentinel.provider_view import countdown_text, date_text, window_state
        self.open_app(mode=DAILY)
        self.until(at(15, 4, 30))
        ended, reads = self.google.reset, self.google.reads
        renewed = ended + 5 * HOUR
        self.google.now = ended + 1200
        card = self.view(reads_at=self.google.now - 60, reset=renewed)
        window = card.windows[0]
        self.assertEqual(("running", 100.0, renewed),
                         (window_state(window, self.google.now), window.remaining, window.reset_at))
        self.assertIn("Resets in 4h", countdown_text(window, self.google.now))
        self.assertEqual("Google opened this window by itself. It goes away within the hour unless Gemini is used.", card.note)
        self.assertIn("Window confirmed until 9:00 AM", self.shown())
        self.panel.render()
        self.assertEqual(("A window is already running", False),
                         (self.panel.start.text(), self.panel.start.isEnabled()))
        # Once it is used it stays, so there is nothing left to say about it.
        used = self.view(reads_at=self.google.now - 60, remaining=99.7, reset=renewed)
        self.assertEqual("", used.note)
        # The same full allowance on a moving clock is still no window.
        moving = self.view(reads_at=self.google.now - 60, reset=self.google.now - 60 + 5 * HOUR)
        self.assertEqual(("No window running", "Next start: Tomorrow at 4:00 AM", ""), (
            countdown_text(moving.windows[0], self.google.now), date_text(moving.windows[0], self.google.now), moving.note))
        self.panel.render()
        self.assertTrue(self.panel.start.isEnabled())
        # One fixed-looking time that fits nothing known is left open.
        odd = self.view(reads_at=self.google.now - 60, reset=self.google.now + 3 * HOUR)
        self.assertEqual("unclear", window_state(odd.windows[0], self.google.now))
        self.assertTrue(self.panel.start.isEnabled())
        self.assertEqual((reads, 1), (self.google.reads, len(self.google.starts)))

    def test_card_says_so_when_it_shows_another_clock_than_the_schedule(self):
        self.open_app(mode=DAILY)
        self.until(at(15, 4, 30))
        now = self.google.now
        for remaining in (100.0, 71.0):
            with self.subTest(remaining=remaining):
                other = self.view(reads_at=now - 60, remaining=remaining, reset=now + 2 * HOUR)
                self.assertIn("same Google account", other.note)

    # ---- everything at once ----------------------------------------------------
    def test_random_weeks_never_double_send_and_explain_every_day(self):
        for seed in range(int(os.environ.get("USAGELOOP_SOAK", "12"))):
            with self.subTest(seed=seed):
                self.soak(random.Random(seed))

    def soak(self, dice):
        """Sleep, restarts, outages, drift and the person's own use, in any order.

        The simulated Google fails the test on any request sent while a window
        is running, or before any window from the last one must be over.
        """
        self.google = Google(at(14, 12))
        self.google.fast = dice.uniform(-20, 20)
        self.google.renews = dice.random() < 0.25
        self.history.path.unlink(missing_ok=True)
        mode = dice.choice((DAILY, DAILY, WEEKLY, CONTINUOUS))
        unclear = dice.choice((0, 0.3, 0.8))
        outages = [(begin, begin + dice.choice((120, 900, 3 * HOUR)))
                   for begin in (at(14, 12) + dice.uniform(0, 4 * 24 * HOUR) for _ in range(6))]
        self.google.offline = lambda now: any(begin < now < end for begin, end in outages)
        if dice.random() < 0.5:
            self.google.open(dice.uniform(0.1, 5))
        self.open_app(mode=mode)
        while self.google.now < at(18, 12):
            self.until(self.google.now + dice.uniform(0.2, 5) * HOUR)
            event = dice.random()
            if event < 0.25:
                self.asleep_until(self.google.now + dice.uniform(0.1, 9) * HOUR)
            elif event < 0.45:
                self.close_app()
                self.asleep_until(self.google.now + dice.uniform(0, 6) * HOUR)
                self.open_app()
            elif event < 0.65:
                self.google._settle()
                if self.google.reset is None or self.google.full:
                    self.google.open(5)
            elif event < 0.75:
                self.google.faults = [dice.choice((OSError("x"), AgyBlocked("preflight_failed")))]
            self.google.result = "headless_timeout" if dice.random() < unclear else "headless_success"
            self.google.accepts = dice.random() < 0.5
        self.tick()
        # "Possibly sent" is final when the connection dropped before anyone could check.
        self.assertLessEqual(set(self.states()), {
            "verified", "failed_recoverable", "failed_guarded", "request_possibly_sent"})
        attempts = self.history.trigger_attempts()
        if attempts and self.google.now - attempts[-1].created_at > 5.5 * HOUR:
            self.assertNotIn("the result is unclear", self.shown())
        self.assertEqual(len(self.google.starts), len(self.states()) - self.states().count("failed_recoverable"))
        if mode == DAILY:
            days = [row[0][:2] for row in self.listed() if row[1] == "Scheduled start" and row[2] != "Not sent"]
            self.assertEqual(len(days), len(set(days)), self.listed())
            self.assertEqual({"15", "16", "17", "18"}, set(days), self.listed())

    # ---- an unclear result --------------------------------------------------
    def unclear_morning(self, *, accepts, mode=DAILY, hour=4):
        """One start on the 15th whose result never became clear."""
        self.google.now = at(15, hour) - HOUR
        self.google.result, self.google.accepts = "headless_timeout", accepts
        self.open_app(mode=mode)
        self.until(at(15, hour, 5))
        self.assertEqual(["15 %02d:00" % hour], self.started())
        self.google.result, self.google.accepts = "headless_success", False
        return self.history.trigger_attempts()[0]

    def test_an_unclear_start_stays_visible_then_clears_for_the_next_morning(self):
        for accepts in (False, True):
            with self.subTest(accepts=accepts):
                self.google = Google(at(14, 12))
                self.history.path.unlink(missing_ok=True)
                before = self.unclear_morning(accepts=accepts)
                for _ in range(2):
                    self.assertIn("the result is unclear", self.shown())
                    self.assertIn("Checks again: Today at 9:0", self.shown())
                    self.assertIn("Not confirmed", self.shown())
                    self.open_app()  # a restart keeps saying it
                self.until(at(15, 8, 55))
                self.assertIn("the result is unclear", self.shown())
                self.until(at(15, 9, 15))
                self.assertNotIn("the result is unclear", self.shown())
                self.assertIn("Next start: Tomorrow at 4:00 AM", self.shown())
                self.until(at(17, 5))
                self.assertEqual(["15 04:00", "16 04:00", "17 04:00"], self.started())
                # What happened on the 15th is never rewritten.
                self.assertEqual(before, self.history.trigger_attempts()[0])
                self.assertIn(("15 04:00", "Scheduled start", "Not confirmed"), [row[:3] for row in self.listed()])
                self.assertIn("Starts back on", [row[1] for row in self.listed()])

    def test_a_look_that_runs_across_the_end_of_those_five_hours_goes_again(self):
        self.unclear_morning(accepts=False)
        ends = self.panel.waiting_on.until
        self.until(ends - 35)
        self.panel.recheck_at = ends - 35  # an hourly look can land here
        self.until(ends + 180)
        self.assertNotIn("the result is unclear", self.shown())
        self.assertIn("Next start: Tomorrow at 4:00 AM", self.shown())

    def test_a_renewed_window_on_the_known_clock_ends_the_hold_when_the_five_hours_do(self):
        """Google renews the window the unclear start opened. Seen before or after the hold
        ends, that window fits the schedule's own clock, so the next look clears it."""
        for seen in ("before", "after"):
            with self.subTest(seen=seen):
                self.google = Google(at(14, 12))
                self.google.renews = True
                self.history.path.unlink(missing_ok=True)
                self.unclear_morning(accepts=True)
                ends = self.panel.waiting_on.until
                renewal = self.google.reset + self.google.fast
                self.until(renewal - 60)
                self.panel.recheck_at = renewal + 30 if seen == "before" else ends + 20
                self.until(ends + 180)
                self.assertNotIn("the result is unclear", self.shown())
                self.assertIsNone(self.history.hold(TAG))
                self.assertEqual(1, len(self.google.starts))

    def test_a_window_renewed_while_an_unclear_start_held_things_up_still_gets_its_start(self):
        """Left alone, Google takes that window back within the hour and the next four hours have none."""
        for mode, look in ((CONTINUOUS, False), (CONTINUOUS, True), (WEEKLY, False), (WEEKLY, True)):
            with self.subTest(mode=mode, look=look):
                self.google = Google(at(15, 3, 30) if mode == CONTINUOUS else at(14, 12))
                self.history.path.unlink(missing_ok=True)
                if mode == CONTINUOUS:
                    self.google.open(1)
                    self.google.renews = True
                    self.google.result, self.google.accepts = "headless_timeout", True
                    self.open_app(mode=mode)
                    self.until(at(15, 4, 45))
                    self.google.result, self.google.accepts = "headless_success", False
                else:
                    self.google.renews = True
                    self.unclear_morning(accepts=True, mode=mode)
                renewal, ends = self.google.reset + self.google.fast, self.panel.waiting_on.until
                if look:
                    self.until(renewal - 60)
                    self.panel.recheck_at = renewal + 120  # an hourly look sees the renewal first
                self.until(renewal + HOUR)
                self.assertEqual(2, len(self.google.starts), self.started())
                self.assertLess(ends, self.google.starts[1], self.started())
                self.assertLess(self.google.starts[1], ends + 5 * 60, self.started())
                self.assertEqual(["failed_guarded", "verified"], self.states())
                self.assertEqual((int(renewal - self.google.fast + 5 * HOUR), False),
                                 (self.google.reset, self.google.full))  # Google's own end, now in use

    def test_a_look_at_a_renewed_window_does_not_cost_the_chosen_start(self):
        """The person's own window ended just before the chosen time and Google renewed it.
        Checking in between must not turn that renewal into a reason to skip."""
        for mode, look in ((DAILY, "review"), (DAILY, "sync"), (WEEKLY, "review")):
            with self.subTest(mode=mode, look=look):
                self.google = Google(at(14, 12))
                self.history.path.unlink(missing_ok=True)
                self.google.renews, self.google.reset = True, int(at(15, 3, 25))
                self.open_app(mode=mode)
                self.until(at(15, 2))
                self.panel.run("review")  # the schedule sees the person's window
                self.tick()
                self.until(at(15, 3, 40))
                self.panel.run(look)
                self.tick()
                self.until(at(15, 5))
                self.assertEqual((["15 04:00"], ["verified"]), (self.started(), self.states()))
                self.assertEqual((int(at(15, 8, 25)), False), (self.google.reset, self.google.full))

    def test_cancelling_after_the_request_went_out_still_gets_the_check_it_promises(self):
        self.google.now = at(15, 3)
        self.open_app(mode=DAILY)
        send = self.google.run

        def then_cancel(**options):
            result = send(**options)
            self.panel.cancel()
            return result
        with patch.object(self.google, "run", then_cancel):
            self.until(at(15, 4, 5))
        self.assertIn("the result is unclear", self.shown())
        self.assertIn("Checks again: Today at 9:0", self.shown())
        self.until(at(15, 9, 15))
        self.assertIn("Next start: Tomorrow at 4:00 AM", self.shown())
        self.assertEqual(["request_possibly_sent"], self.states())

    def test_the_next_chosen_time_clears_it_even_if_the_app_was_closed_all_day(self):
        self.unclear_morning(accepts=True)
        self.close_app()
        self.asleep_until(at(16, 4))
        self.open_app()
        self.tick()
        self.assertEqual(["15 04:00", "16 04:00"], self.started())
        self.assertEqual(["failed_guarded", "verified"], self.states())

    def test_a_new_time_inside_those_five_hours_is_skipped_and_explained(self):
        self.unclear_morning(accepts=False)
        self.open_app(mode=DAILY, daily=(8, 0))
        self.until(at(15, 12))
        self.assertEqual(1, len(self.google.starts))
        self.assertIn(("15 08:00", "Scheduled start", "Skipped", "The last start was still unclear, so nothing was sent."),
                      self.listed())

    def test_schedules_that_follow_resets_pick_up_again_after_an_unclear_start(self):
        for mode, accepts in ((CONTINUOUS, False), (CONTINUOUS, True), (WEEKLY, True)):
            with self.subTest(mode=mode, accepts=accepts):
                self.google = Google(at(15, 3, 30))
                self.history.path.unlink(missing_ok=True)
                if mode == CONTINUOUS:
                    self.google.open(1)
                self.google.result, self.google.accepts = "headless_timeout", accepts
                self.open_app(mode=mode)
                self.until(at(15, 4, 45))
                self.assertEqual(1, len(self.google.starts))
                self.google.result, self.google.accepts = "headless_success", False
                self.until(at(15, 14))
                self.assertEqual(2, len(self.google.starts), self.started())
                self.assertLess(self.google.starts[1], self.google.starts[0] + 5 * HOUR + 15 * 60)
                self.assertEqual(["failed_guarded", "verified"], self.states())

    def test_trouble_when_the_five_hours_end_keeps_the_hold_and_says_why(self):
        def far_off():
            self.google.fast = 600
        def low():
            self.google.week = 0.4
        def offline():
            self.google.offline = lambda now: True
        def renewed():
            self.google.reset, self.google.full, self.google.renews = int(self.google.true() + 4 * HOUR), True, True
            self.google.lapses = 5 * HOUR
        for trouble, words in ((far_off, "clock doesn’t match"), (low, "Weekly allowance too low"),
                               (offline, "Couldn’t read Antigravity limits"), (renewed, "the result is unclear")):
            with self.subTest(trouble=trouble.__name__):
                self.google = Google(at(14, 12))
                self.history.path.unlink(missing_ok=True)
                self.unclear_morning(accepts=False)
                self.until(self.history.hold(TAG).until - 20)
                trouble()
                self.until(at(15, 11))
                self.assertIn(words, self.shown())
                self.assertIsNotNone(self.history.hold(TAG))
                self.assertEqual(1, len(self.google.starts))

    def test_it_clears_after_trouble_passes(self):
        self.unclear_morning(accepts=False)
        self.google.offline = lambda now: at(15, 8) < now < at(15, 13)
        self.until(at(15, 14, 30))
        self.assertIsNone(self.history.hold(TAG))
        self.assertNotIn("unclear", self.shown())
        self.assertEqual(1, len(self.google.starts))

    def test_another_google_account_cannot_clear_it(self):
        self.unclear_morning(accepts=False)
        other = "b" * 64
        self.google.account_tag = other
        self.panel.window.controller.settings = AppSettings(
            antigravity_enabled=True, agy_schedule=AgySchedule(True, account_tag=other))
        self.panel.window.controller.store.save(self.panel.window.controller.settings, {})
        self.open_app()
        self.until(at(16, 5))
        self.assertEqual(1, len(self.google.starts))
        self.assertIn("different Google account", self.shown())
        self.assertNotIn("Checks again", self.shown())
        self.assertEqual("other_account", self.history.hold(other).status)
        self.assertEqual("needs_review", self.history.hold(TAG).status)
        self.assertEqual("unanchored", self.runner().run("review").status)
        self.assertIsNotNone(self.history.hold(TAG))

    def runner(self):
        return AgyOperationRunner(self.google, AgyHistory(self.history.path), clock=lambda: self.google.now,
                                  sleep=self.google.sleep)

    def test_nothing_is_sent_a_moment_before_the_last_possible_window_ends(self):
        self.google.result = "headless_timeout"
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        ends = self.history.hold(TAG).until
        self.assertGreaterEqual(ends, self.google.now + 5 * HOUR)
        self.google.result, reads = "headless_success", self.google.reads
        for early in (4 * HOUR, HOUR, 90, 1):
            self.google.now = ends - early
            self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual(reads, self.google.reads)  # it doesn't even ask
        self.google.now = ends - 30  # a look that begins early and finishes late proves nothing
        self.assertEqual("unanchored", self.runner().run("review").status)
        self.assertGreater(self.google.now, ends)
        self.assertIsNotNone(self.history.hold(TAG))
        self.assertNotIn("agy_hold_released", self.history.path.read_text())
        self.google.now = ends
        self.assertEqual("verified", self.runner().run("bootstrap").status)
        self.assertEqual(2, len(self.google.starts))

    def test_a_request_that_slept_is_timed_from_when_it_really_ended(self):
        self.google.result, self.google.request_takes = "headless_timeout", 6 * HOUR
        self.runner().run("bootstrap")
        self.assertGreaterEqual(self.history.hold(TAG).until, self.google.starts[0] + 11 * HOUR)

    def crash_mid_start(self):
        class Killed(BaseException):
            pass

        def die(*, on_request_starting):
            on_request_starting()
            raise Killed
        with patch.object(self.google, "run", die), self.assertRaises(Killed):
            self.runner().run("bootstrap")
        self.assertEqual(["launch_attempted"], self.states())

    def test_reopening_after_a_crash_looks_at_once_and_keeps_the_hold(self):
        self.google.now = at(15, 4)
        self.crash_mid_start()
        self.asleep_until(at(15, 4, 20))
        self.open_app(mode=DAILY)
        self.tick()
        self.assertEqual(["failed_guarded"], self.states())
        self.assertIn("the result is unclear", self.shown())
        self.assertIn("Checks again: Today at 9:25 AM", self.shown())
        self.until(at(16, 5))
        self.assertEqual(["16 04:00"], self.started())

    def test_a_start_cut_off_by_a_crash_is_timed_from_the_next_look(self):
        self.crash_mid_start()
        self.google.now += 8 * HOUR
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual(["failed_guarded"], self.states())
        self.google.now += 4 * HOUR
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.google.now += HOUR + 300
        self.assertEqual("verified", self.runner().run("bootstrap").status)

    def test_a_start_cut_off_before_launch_was_never_sent(self):
        self.history.account_tag = TAG
        self.history.reserve_trigger(mode="bootstrap", idempotency_key="agy:gemini:bootstrap:1", boundary_reset_at=None,
                                     model=AGY_MODEL, reasoning_effort="medium", now=self.google.now)
        self.google.now += 60
        self.assertEqual("verified", self.runner().run("bootstrap").status)
        self.assertEqual(["failed_recoverable", "verified"], self.states())

    def test_a_forged_or_early_release_is_ignored(self):
        self.google.result = "headless_timeout"
        self.runner().run("bootstrap")
        attempt, = self.history.trigger_attempts()
        for stamp in (self.google.now, self.google.now + 5 * HOUR - 1, True, "late", None):
            self.history._append({"event": "agy_hold_released", "attempt_id": attempt.attempt_id, "observed_at": stamp})
        self.assertIsNotNone(self.history.hold(TAG))

    def test_a_manual_start_without_a_schedule_works_again_too(self):
        self.google.result = "headless_timeout"
        self.runner().run("bootstrap")
        self.google.result = "headless_success"
        self.google.now += 5 * HOUR + 600
        tag = self.google.account_tag
        self.google.account_tag = ""  # not known until the check has read the sign-in
        with patch.object(self.google, "preflight", lambda: setattr(self.google, "account_tag", tag)):
            self.assertEqual("verified", self.runner().run("bootstrap").status)

    def test_the_person_can_still_clear_it_sooner_with_a_running_window(self):
        self.unclear_morning(accepts=True)
        self.panel.run("review")
        self.tick()
        self.assertIsNone(self.history.hold(TAG))
        self.until(at(16, 5))
        self.assertEqual(["15 04:00", "16 04:00"], self.started())


if __name__ == "__main__":
    unittest.main()

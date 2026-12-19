"""Claude scheduling against a pretend service that keeps its own books.

Expected times here are written out by hand or come from the recorded window in
tests/data. None of them are worked out with UsageLoop's own schedule code.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from claude_world import Computer, HOUR, Service
from sentinel.agy_schedule import AgySchedule
from sentinel.claude_runtime import ClaudeHistory, ClaudeOperationRunner
from sentinel.schedule import CONTINUOUS, DAILY, WEEKLY

TORONTO = ZoneInfo("America/Toronto")
OBSERVED = json.loads((Path(__file__).parent / "data" / "claude-window-observed.json").read_text(encoding="utf-8"))
MINUTE = 60
DAY = 24 * HOUR


def at(text, zone=TORONTO):
    return datetime.fromisoformat(text).replace(tzinfo=zone).timestamp()


def clock(stamp, zone=TORONTO):
    return datetime.fromtimestamp(stamp, zone).strftime("%a %H:%M")


class RunnerCase(unittest.TestCase):
    """One start at a time, with the real runner and a real history file."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "claude.jsonl"
        self.service = Service(at("2026-12-08T20:45:00"))
        self.pc = Computer(self.service)

    @property
    def history(self):
        history = ClaudeHistory(self.path)
        history.account_tag = self.pc.account_tag
        return history

    def run_mode(self, mode="bootstrap", pc=None, path=None, **options):
        pc = pc or self.pc
        return ClaudeOperationRunner(pc, ClaudeHistory(path or self.path), clock=pc.clock, sleep=pc.sleep,
                                     cancelled=options.pop("cancelled", lambda: False),
                                     switch=options.pop("switch", lambda: True)).run(mode, **options)

    def sends(self):
        return len(self.service.sent_by("usageloop"))


class RecordedWindowTests(RunnerCase):
    """What Claude really did. Dates and hours are shifted; the minutes are as recorded."""

    def test_the_pretend_service_behaves_like_the_recording(self):
        old_reset = at("2026-12-08T20:40:00")
        self.service.time = old_reset - 100
        self.service.windows = [(old_reset - 5 * HOUR, old_reset)]
        sent = False
        for read in OBSERVED["reads"]:
            if not sent and read["at"] > OBSERVED["message"]["at"]:
                self.service.time = old_reset + OBSERVED["message"]["at"]
                self.assertEqual(old_reset + OBSERVED["message"]["reply_reset"], self.service.message("test"))
                sent = True
            self.service.time = old_reset + read["at"]
            expected = None if read["reset"] is None else old_reset + read["reset"]
            self.assertEqual(expected, self.service.report(), read)

    def test_a_window_is_counted_from_the_ten_minute_mark_not_the_last_reset(self):
        for message, reset in (("2026-12-08T15:42:00", "2026-12-08T20:40:00"),
                               ("2026-12-08T20:45:05", "2026-12-09T01:40:00"),
                               ("2026-12-09T04:03:22", "2026-12-09T09:00:00")):
            self.assertEqual(at(reset), Service(at(message)).message("test"))

    def test_a_lagging_report_neither_loses_the_window_nor_sends_again(self):
        outcome = self.run_mode()
        self.assertEqual(("verified", at("2026-12-09T01:40:00"), True), (outcome.status, outcome.reset_at, outcome.sent))
        # A report from before it caught up arrives late, for example from the dashboard.
        stale = Computer(Service(self.service.time)).read()
        self.assertEqual(at("2026-12-09T01:40:00"), self.history.observe(stale))
        for mode in ("sync", "bootstrap", "bootstrap"):
            self.run_mode(mode)
        self.assertEqual(1, self.sends())

    def test_a_report_that_never_catches_up_still_leaves_one_start(self):
        self.service.lag = 10 * HOUR
        self.assertEqual("verified", self.run_mode().status)
        reset = self.history.latest_reset()
        self.assertEqual(at("2026-12-09T01:40:00"), reset)
        while self.service.time < reset:
            self.run_mode("bootstrap")
            self.run_mode("rollover", boundary=reset)
            self.service.time += 10 * MINUTE
        self.assertEqual(1, self.sends())

    def test_a_reply_without_a_reset_waits_for_the_report(self):
        self.pc.behaviour = "silent"
        outcome = self.run_mode()
        self.assertEqual(("verified", at("2026-12-09T01:40:00")), (outcome.status, outcome.reset_at))
        # The same silence with a report that stays empty can't be confirmed.
        self.path.unlink()
        self.service.windows.clear()
        self.service.lag = 10 * HOUR
        outcome = self.run_mode()
        self.assertEqual(("needs_review", True), (outcome.status, outcome.sent))


class UncertainTests(RunnerCase):
    def test_accepted_then_timed_out_is_never_repeated_in_that_window(self):
        self.pc.behaviour = "timeout"
        outcome = self.run_mode()
        self.assertEqual(("needs_review", True), (outcome.status, outcome.sent))
        self.pc.behaviour = "reply"
        self.assertEqual("needs_review", self.run_mode().status)
        self.service.time += 5 * MINUTE
        # The report finds the window, so the clock is right again without a second message.
        self.assertEqual("already_anchored", self.run_mode("sync").status)
        boundary = self.history.latest_reset()
        self.assertEqual(at("2026-12-09T01:40:00"), boundary)
        self.service.time = boundary + 61
        self.assertEqual("verified", self.run_mode("rollover", boundary=boundary).status)
        self.assertEqual(2, self.sends())

    def test_power_cut_after_sending_blocks_until_the_window_is_over(self):
        self.pc.behaviour = "crash_after_send"
        with self.assertRaises(SystemExit):
            self.run_mode()
        self.pc.behaviour, self.service.lag = "reply", 10 * HOUR
        start = self.service.time
        while self.service.time < start + 5 * HOUR - 2 * MINUTE:
            self.assertEqual("needs_review", self.run_mode().status)
            self.service.time += 20 * MINUTE
        self.assertEqual(1, self.sends())

    def test_a_message_that_vanished_is_replaced_only_after_five_hours(self):
        self.pc.behaviour = "lost"
        outcome = self.run_mode()
        self.assertEqual("needs_review", outcome.status)
        self.assertGreaterEqual(outcome.recheck_at, self.service.time + 5 * HOUR - MINUTE)
        self.pc.behaviour = "reply"
        self.service.time += 4 * HOUR
        self.assertEqual("needs_review", self.run_mode().status)
        self.assertEqual(0, self.sends())
        self.service.time += HOUR
        self.assertEqual("verified", self.run_mode().status)

    def test_a_clear_refusal_is_not_treated_as_a_start(self):
        self.pc.behaviour = "refused"
        outcome = self.run_mode()
        self.assertEqual(("start_refused", False), (outcome.status, outcome.sent))
        self.pc.behaviour = "reply"
        self.assertEqual("verified", self.run_mode().status)

    def test_refusals_stop_after_three(self):
        self.pc.behaviour, attempts = "refused", 0
        real = self.pc.start

        def start(callback):
            nonlocal attempts
            attempts += 1
            return real(callback)
        self.pc.start = start
        for _ in range(12):
            self.assertEqual("start_refused", self.run_mode().status)
            self.service.time += 15 * MINUTE
        self.assertEqual(3, attempts)

    def test_a_program_that_never_ran_leaves_nothing_behind(self):
        self.pc.behaviour = "not_started"
        outcome = self.run_mode()
        self.assertEqual(("runtime_missing", False), (outcome.status, outcome.sent))
        self.pc.behaviour = "reply"
        self.assertEqual("verified", self.run_mode().status)


class MoneyTests(RunnerCase):
    def test_paid_credits_on_or_unknown_means_no_start(self):
        for seen in (True, None):
            with self.subTest(seen=seen):
                self.service.credits = seen
                self.assertEqual(("credits_on", False), (self.run_mode().status, self.run_mode().sent))
        self.service.credits = False
        self.assertEqual("verified", self.run_mode().status)
        self.assertEqual(0, self.service.charged)

    def test_the_end_of_the_week_is_left_alone(self):
        self.service.week_used = 95.5
        outcome = self.run_mode()
        self.assertEqual("weekly_exhausted", outcome.status)
        self.assertEqual(self.service.week_ends + 60, outcome.recheck_at)
        self.service.time = self.service.week_ends + 61
        self.assertEqual("verified", self.run_mode().status)

    def test_credits_switched_on_but_empty_stop_the_routine_after_one_free_message(self):
        # The report says credits can't pay. Only the reply, near a limit, says they're on.
        self.service.switch, self.service.warns = True, True
        outcome = self.run_mode()
        self.assertEqual(("credits_seen", True), (outcome.status, outcome.sent))
        self.assertEqual(0, self.service.charged)

    def test_worst_case_billing_change_costs_one_message_at_most(self):
        # Not Anthropic's published rule: tool messages billed to credits that
        # auto-reload, while the report still says they can't pay. The budget flag
        # can't stop this, so the reply is the only safeguard left.
        self.service.switch, self.service.reload, self.service.bill_tools = True, True, True
        outcome = self.run_mode()
        self.assertEqual(("extra_usage", 1), (outcome.status, self.service.charged))

    def test_an_overnight_switch_to_paid_credits_cannot_be_reached(self):
        self.service.credits, self.pc.credits_seen, self.service.week_used = True, False, 99.0
        self.run_mode()
        self.assertEqual((0, 0), (self.sends(), self.service.charged))


class SharedComputerTests(RunnerCase):
    def test_two_copies_at_the_same_moment_send_once(self):
        # Each copy has its own records, as an installed app and a preview do.
        results, barrier = [], threading.Barrier(2)

        def copy(index):
            barrier.wait()
            results.append(self.run_mode(pc=Computer(self.service), path=self.path.with_name(f"{index}.jsonl")).status)
        threads = [threading.Thread(target=copy, args=(n,)) for n in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(1, self.sends(), results)

    def test_a_second_copy_waits_for_the_report_to_catch_up(self):
        statuses, original = [], self.pc.sleep

        def sleep(seconds):
            original(seconds)
            statuses.append(self.run_mode(pc=Computer(self.service), path=self.path.with_name("other.jsonl")).status)
        self.pc.sleep = sleep
        self.run_mode()
        self.assertEqual({"busy"}, set(statuses))
        self.assertEqual("already_anchored",
                         self.run_mode(pc=Computer(self.service), path=self.path.with_name("other.jsonl")).status)
        self.assertEqual(1, self.sends())

    def test_someone_already_working_is_left_alone(self):
        self.service.message("person")
        self.service.time += 2 * MINUTE
        self.assertEqual("already_anchored", self.run_mode().status)
        self.assertEqual(0, self.sends())

    def test_a_message_at_the_same_second_joins_the_open_window(self):
        # The report can't show a window opened moments ago. The start then lands
        # inside it, which wastes one small message but never opens another.
        self.service.message("person")
        self.service.time += 10
        self.assertEqual("verified", self.run_mode().status)
        self.assertEqual(1, len(self.service.windows))


class ClockTests(RunnerCase):
    def test_a_clock_far_ahead_never_starts_inside_a_running_window(self):
        self.assertEqual("verified", self.run_mode().status)
        boundary = self.history.latest_reset()
        for ahead in (20 * MINUTE, 3 * HOUR, 6 * HOUR, 30 * DAY):
            self.pc.drift = ahead
            for mode, options in (("bootstrap", {}), ("rollover", {"boundary": boundary})):
                with self.subTest(ahead=ahead, mode=mode):
                    self.run_mode(mode, **options)
                    self.assertEqual(1, self.sends())

    def test_small_drift_still_confirms(self):
        for drift in (-10 * MINUTE, -3 * MINUTE, 4 * MINUTE):
            with self.subTest(drift=drift):
                self.service.windows.clear()
                self.path.unlink(missing_ok=True)
                self.pc.drift = drift
                self.assertEqual("verified", self.run_mode().status)

    def test_a_clock_hours_behind_is_named(self):
        self.service.message("person")
        self.service.time += 2 * MINUTE
        self.pc.drift = -2 * HOUR
        self.assertEqual("clock_mismatch", self.run_mode().status)


@unittest.skipUnless(os.name == "nt", "Windows desktop scheduler")
class LongRunTests(unittest.TestCase):
    """The real scheduler, ticking through days with a person, outages and calendar changes."""

    zone = TORONTO

    def setUp(self):
        from PySide6.QtCore import QThreadPool
        from PySide6.QtWidgets import QApplication, QWidget
        from sentinel.app_controller import ApplicationController
        from sentinel.app_state import AppSettings, AppStateStore
        from sentinel.claude_controls import ClaudeControls
        from sentinel.claude_usage import ClaudeReader
        self.app = QApplication.instance() or QApplication([])
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.service = Service(at("2026-12-01T00:00:00"))
        self.pc = Computer(self.service)
        self.window = QWidget()
        self.addCleanup(self.window.close)
        self.window.controller = ApplicationController([], AppStateStore(self.folder / "state.json"))
        self.window.controller.start()
        self.window.controller.settings = AppSettings(claude_enabled=True)
        opportunity, toggle = AgySchedule.opportunity, AgySchedule.toggle_pause
        pool = QThreadPool.globalInstance()

        def connected(account_tag="", cancelled=None):
            self.pc.expected_account = account_tag
            return self.pc
        real = ClaudeOperationRunner
        for target in (
            patch.object(ClaudeControls, "offered", True),
            patch.object(AgySchedule, "opportunity", lambda plan, now, reset: opportunity(plan, now, reset, timezone=self.zone)),
            patch.object(AgySchedule, "toggle_pause", lambda plan, now: toggle(plan, now, timezone=self.zone)),
            patch("sentinel.schedule_controls.time.time", lambda: self.pc.clock()),
            patch("sentinel.schedule_controls.QThreadPool.globalInstance",
                  lambda: type("Now", (), {"start": staticmethod(lambda work: work())})),
            patch("sentinel.claude_controls.ClaudeCli", side_effect=connected),
            patch("sentinel.claude_controls.installed_builds", return_value="build"),
            patch("sentinel.claude_controls.ClaudeOperationRunner", side_effect=lambda cli, history, **options: real(
                cli, history, clock=self.pc.clock, sleep=self.pc.sleep, cancelled=options["cancelled"],
                switch=lambda: True)),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.assertIsNotNone(pool)
        self.ClaudeControls, self.ClaudeReader = ClaudeControls, ClaudeReader
        self.open_app()

    def open_app(self):
        self.reader = self.ClaudeReader(True)
        self.controls = self.ClaudeControls(self.window, self.reader)
        self.controls.changed()

    def schedule(self, mode, **options):
        self.controls._save(AgySchedule(True, mode, account_tag=self.pc.account_tag, **options))

    def live(self, until, *, step=MINUTE, events=()):
        """Tick like the app does: the scheduler each step, the dashboard every ten minutes."""
        events, checked = sorted(events, key=lambda event: event[0]), 0.0
        while self.service.time < until:
            while events and self.service.time >= events[0][0]:
                events.pop(0)[1]()
            if self.service.time - checked >= 10 * MINUTE:
                checked = self.service.time
                self.pc.expected_account = ""  # The dashboard reads whoever is signed in.
                try:
                    self.reader.deliver(self.pc.read())
                except Exception:
                    pass
            self.controls.evaluate()
            self.app.processEvents()
            self.service.time += step
        self.check_books()

    def check_books(self):
        """What must hold whatever happened."""
        sent = self.service.sent_by("usageloop")
        for opened, reset in self.service.windows:
            self.assertLessEqual(len([s for s in sent if opened <= s < reset]), 1, f"two starts in the window from {clock(opened)}")
        self.assertEqual(0, self.service.charged)

    def assertTimes(self, expected, got):
        """Local times, allowing two minutes for the scheduler's own ticking."""
        self.assertEqual(len(expected), len(got), got)
        for want, have in zip(expected, got):
            late = (int(have[4:6]) * 60 + int(have[7:])) - (int(want[4:6]) * 60 + int(want[7:]))
            self.assertTrue(want[:3] == have[:3] and 0 <= late <= 2, (want, have))

    def starts(self):
        return [clock(when, self.zone) for when in self.service.sent_by("usageloop")]

    def test_continuous_keeps_windows_rolling_for_a_month(self):
        self.service.message("person")
        self.schedule(CONTINUOUS)
        self.live(self.service.time + 30 * DAY, step=4 * MINUTE)
        # Each window lasts five hours and the next opens within minutes: 144 of them in 30 days.
        self.assertGreaterEqual(len(self.service.windows), 142)
        self.assertLessEqual(len(self.service.windows), 145)
        gaps = [later - reset for (_, reset), (later, _) in zip(self.service.windows, self.service.windows[1:])]
        self.assertLess(max(gaps), 10 * MINUTE)
        self.assertGreaterEqual(min(gaps), MINUTE)

    def test_continuous_never_sends_the_first_message(self):
        self.schedule(CONTINUOUS)
        self.live(self.service.time + 2 * DAY, step=5 * MINUTE)
        self.assertEqual([], self.starts())

    def test_weekdays_have_their_own_times_and_nights_are_quiet(self):
        # Tuesday December 1, 2026. Weekday mornings at 7:00, weekends at 10:00.
        self.schedule(WEEKLY, weekly=((7, 0),) * 5 + ((10, 0),) * 2)
        self.live(at("2026-12-07T06:00:00"))
        weekday = ["07:00", "12:01", "17:01", "22:01"]
        got = self.starts()
        self.assertTimes([f"Tue {t}" for t in weekday], got[:4])
        self.assertTimes([f"Thu {t}" for t in weekday], got[8:12])
        friday = got.index("Fri 07:00")
        # Friday has room for one more window before Saturday's later start.
        self.assertTimes(["Fri 07:00", "Fri 12:01", "Fri 17:01", "Fri 22:01", "Sat 03:01", "Sat 10:00", "Sat 15:01", "Sat 20:01"],
                         got[friday:friday + 8])
        self.assertIn("Sun 10:00", got)

    def test_once_a_day_means_once_a_day_through_both_clock_changes(self):
        for first, last, expected in (
            # Clocks went back on November 1, 2026 and go forward on March 14, 2027.
            ("2026-10-30T12:00:00", "2026-11-03T12:00:00", ["2026-10-31T11:00:00", "2026-11-01T12:00:00", "2026-11-02T12:00:00", "2026-11-03T12:00:00"]),
            ("2027-03-12T12:00:00", "2027-03-16T12:00:00", ["2027-03-13T12:00:00", "2027-03-14T11:00:00", "2027-03-15T11:00:00", "2027-03-16T11:00:00"]),
        ):
            with self.subTest(first=first):
                self.service.time, self.service.windows, self.service.ledger = at(first), [], []
                self.service.week_ends = self.service.time + 7 * DAY
                self.schedule(DAILY, daily=(7, 0))
                self.live(at(last))
                got = self.service.sent_by("usageloop")
                self.assertEqual(4, len(got))
                for when, utc in zip(got, expected):
                    self.assertLess(abs(when - at(utc, ZoneInfo("UTC"))), 2 * MINUTE)

    def test_travelling_moves_the_next_start_to_local_time(self):
        self.schedule(DAILY, daily=(7, 0))

        def land():
            self.zone = ZoneInfo("Europe/London")
        self.live(at("2026-12-03T20:00:00"), events=[(at("2026-12-01T20:00:00"), land)])
        sent = self.service.sent_by("usageloop")
        self.assertEqual("Tue 07:00", clock(sent[0]))
        self.assertEqual(["Wed 07:00", "Thu 07:00"], [clock(s, ZoneInfo("Europe/London")) for s in sent[1:]])

    def test_a_person_working_all_day_costs_no_extra_starts(self):
        self.schedule(WEEKLY, weekly=((7, 0),) * 7)
        start, work = self.service.time, []
        for day in range(5):
            for minute in range(6 * 60 + 30, 18 * 60, 11):
                work.append((start + day * DAY + minute * MINUTE, lambda: self.service.message("person")))
        self.live(start + 5 * DAY, events=work)
        # Someone else opened each morning's window, so nothing was due at 7:00.
        self.assertNotIn("Wed 07:00", self.starts())
        opened_by_us = {reset for opened, reset in self.service.windows if opened in self.service.sent_by("usageloop")}
        self.assertGreaterEqual(len(self.service.sent_by("usageloop")), len(opened_by_us))

    def test_offline_then_back_carries_on(self):
        self.service.message("person")
        self.schedule(CONTINUOUS)
        start = self.service.time
        self.live(start + 12 * HOUR, events=[
            (start + 4 * HOUR, lambda: setattr(self.pc, "offline", True)),
            (start + 8 * HOUR, lambda: setattr(self.pc, "offline", False))])
        sent = self.service.sent_by("usageloop")
        self.assertEqual(1, len(sent))
        self.assertLess(sent[0] - (start + 8 * HOUR), 15 * MINUTE)

    def test_asleep_through_a_start_skips_it(self):
        self.schedule(DAILY, daily=(7, 0))

        def sleep():
            self.service.time += 6 * HOUR
        self.live(at("2026-12-02T12:00:00"), events=[(at("2026-12-01T05:00:00"), sleep)])
        self.assertEqual(["Wed 07:00"], self.starts())

    def test_restarting_the_app_does_not_repeat_a_start(self):
        self.schedule(DAILY, daily=(7, 0))
        events = [(at(f"2026-12-01T07:{minute:02}:00"), self.open_app) for minute in range(1, 40, 3)]
        self.live(at("2026-12-01T13:00:00"), events=events)
        self.assertEqual(["Tue 07:00"], self.starts())

    def test_signing_out_or_switching_account_holds_the_schedule(self):
        self.service.message("person")
        self.schedule(CONTINUOUS)
        start = self.service.time
        self.live(start + 11 * HOUR, events=[
            (start + 4 * HOUR, lambda: setattr(self.pc, "signed_out", True)),
            (start + 6 * HOUR, lambda: (setattr(self.pc, "signed_out", False), setattr(self.pc, "account_tag", "b" * 64))),
        ])
        self.assertEqual([], self.starts())
        self.assertEqual("account_changed", self.controls.status)
        self.pc.account_tag = "a" * 64
        self.live(self.service.time + HOUR)
        self.assertEqual(1, len(self.starts()))

    def test_the_week_runs_out_and_comes_back(self):
        self.service.message("person")
        self.service.week_used, self.service.week_ends = 96.0, self.service.time + 2 * DAY
        self.schedule(CONTINUOUS)
        ends = self.service.week_ends
        self.live(ends + 12 * HOUR)
        sent = self.service.sent_by("usageloop")
        self.assertTrue(sent)
        self.assertGreater(min(sent), ends)
        self.assertLess(min(sent) - ends, HOUR)

    def test_an_uncertain_start_does_not_end_the_routine(self):
        self.service.message("person")
        self.schedule(CONTINUOUS)
        start = self.service.time
        self.live(start + 2 * DAY, events=[
            (start + HOUR, lambda: setattr(self.pc, "behaviour", "lost")),
            (start + 7 * HOUR, lambda: setattr(self.pc, "behaviour", "reply"))])
        sent = self.service.sent_by("usageloop")
        self.assertGreaterEqual(sent[0], start + 10 * HOUR - 15 * MINUTE)
        self.assertGreaterEqual(len(sent), 7)

    def test_turning_it_off_or_pausing_stops_everything(self):
        self.schedule(DAILY, daily=(7, 0))
        self.controls.toggle_pause()
        self.live(at("2026-12-01T12:00:00"))
        self.assertEqual([], self.starts())
        self.controls.toggle_pause()
        self.controls.disable()
        self.live(at("2026-12-03T12:00:00"), step=5 * MINUTE)
        self.assertEqual([], self.starts())

    def test_a_saved_schedule_does_nothing_where_starts_are_not_offered(self):
        with patch.object(self.ClaudeControls, "offered", False):
            self.schedule(WEEKLY, weekly=((7, 0),) * 7)
            self.open_app()
            self.assertTrue(self.controls.plan().enabled)
            self.live(at("2026-12-03T12:00:00"), step=5 * MINUTE)
        self.assertEqual([], self.service.ledger)


    def test_turning_starts_on_asks_first_and_no_leaves_them_off(self):
        from PySide6.QtWidgets import QMessageBox
        plan = AgySchedule(True, CONTINUOUS)
        dialog = type("Dialog", (), {"exec": lambda _self: 1, "plan": lambda _self: plan,
                                     "windowTitle": lambda _self: "", "deleteLater": lambda _self: None})()
        runs = []
        answer = QMessageBox.StandardButton.No
        with patch.object(self.controls, "dialog", lambda _plan: dialog), \
                patch.object(self.controls, "run", lambda mode, *_args, **_options: runs.append(mode)), \
                patch("sentinel.claude_controls.QMessageBox.question", side_effect=lambda *_a: answer) as asked:
            self.controls.configure()
            self.assertEqual([], runs)
            self.assertFalse(self.controls.plan().enabled)
            self.assertIn("Anthropic", asked.call_args.args[2])
            self.assertIn("GitHub", asked.call_args.args[2])
            answer = QMessageBox.StandardButton.Yes
            self.controls.configure()
            self.assertEqual(["authorize"], runs)
            # Changing a schedule that is already on doesn't ask again.
            self.schedule(CONTINUOUS)
            self.controls.configure()
            self.assertEqual(2, asked.call_count)
            self.assertEqual(2, runs.count("authorize"))
        self.assertEqual(0, len(self.service.sent_by("usageloop")))

class SettingsTests(unittest.TestCase):
    def test_settings_from_1_7_1_keep_their_schedule_and_the_others(self):
        from sentinel.app_state import AppSettings, AppStateStore
        with tempfile.TemporaryDirectory() as folder:
            store = AppStateStore(Path(folder) / "state.json")
            claude = AgySchedule(True, WEEKLY, weekly=((6, 30),) * 7, account_tag="a" * 64)
            gemini = AgySchedule(False, DAILY, daily=(5, 0))
            store.save(AppSettings(claude_enabled=True, claude_schedule=claude, agy_schedule=gemini), {})
            saved = json.loads(store.path.read_text(encoding="utf-8"))
            loaded = store.load()
            self.assertEqual((claude, gemini), (loaded.claude_schedule, loaded.agy_schedule))
            self.assertFalse(loaded.automation_enabled)
            # Older files have no Claude entries at all.
            for holder in (saved, saved.get("settings", {})):
                for key in ("claude_schedule", "claude_enabled"):
                    holder.pop(key, None)
            store.path.write_text(json.dumps(saved), encoding="utf-8")
            loaded = store.load()
            self.assertEqual((False, False), (loaded.claude_enabled, loaded.claude_schedule.enabled))


if __name__ == "__main__":
    unittest.main()


class ProjectSwitchTests(RunnerCase):
    """The project can stop every copy's starts without a release, and nothing else depends on it."""

    def test_a_stopped_switch_sends_nothing_and_reserves_nothing(self):
        outcome = self.run_mode(switch=lambda: False)
        self.assertEqual("starts_stopped", outcome.status)
        self.assertEqual(0, self.sends())
        self.assertEqual([], self.history.trigger_attempts())
        self.assertEqual(int(self.pc.clock()) + HOUR, outcome.recheck_at)

    def test_an_unreachable_switch_sends_nothing_and_tries_again_soon(self):
        def offline():
            raise OSError("no network")
        outcome = self.run_mode(switch=offline)
        self.assertEqual("switch_unreachable", outcome.status)
        self.assertEqual(0, self.sends())
        self.assertEqual(int(self.pc.clock()) + 15 * MINUTE, outcome.recheck_at)

    def test_the_switch_is_only_asked_when_a_start_would_go_out(self):
        asked = []

        def switch():
            asked.append(True)
            return True
        self.assertEqual("unanchored", self.run_mode("sync", switch=switch).status)
        self.assertEqual([], asked)
        self.assertEqual("verified", self.run_mode(switch=switch).status)
        self.assertEqual(1, len(asked))
        self.assertEqual(1, self.sends())
        self.assertEqual("cooldown", self.run_mode(switch=switch).status)
        self.assertEqual(1, len(asked))

    def test_only_a_clear_yes_from_github_allows_starts(self):
        from http.client import BadStatusLine
        from io import BytesIO
        from urllib.error import HTTPError, URLError
        from sentinel import claude_runtime

        def served(body):
            return patch.object(claude_runtime, "urlopen", lambda request, timeout: BytesIO(body))
        with served(b'{"claude_starts": true}'):
            self.assertTrue(claude_runtime.starts_switch())
        for body in (b'{"claude_starts": false}', b'{"claude_starts": "true"}', b'{"claude_starts": 1}',
                     b'[true]', b'not json', b'\xff\xfe'):
            with served(body):
                self.assertFalse(claude_runtime.starts_switch(), body)

        def missing(request, timeout):
            raise HTTPError(request.full_url, 404, "Not Found", {}, None)
        with patch.object(claude_runtime, "urlopen", missing):
            self.assertFalse(claude_runtime.starts_switch())

        def unreachable(request, timeout):
            raise URLError("offline")

        def garbled(request, timeout):
            raise BadStatusLine("")

        def refused(code):
            def answer(request, timeout):
                raise HTTPError(request.full_url, code, "No", {}, None)
            return answer
        # Only GitHub saying the file isn't there is an answer. A proxy, a rate limit
        # or an outage says nothing about the project's choice.
        for failing in (unreachable, garbled, *map(refused, (403, 407, 408, 429, 500, 503))):
            with patch.object(claude_runtime, "urlopen", failing), self.assertRaises(OSError):
                claude_runtime.starts_switch()
        self.assertTrue(claude_runtime.SWITCH_URL.startswith(
            "https://raw.githubusercontent.com/benthompsondev/usageloop/main/"))

    def test_the_project_file_is_a_switch_the_app_can_read(self):
        data = json.loads((Path(__file__).parents[1] / "switches.json").read_text(encoding="utf-8"))
        self.assertIsInstance(data["claude_starts"], bool)

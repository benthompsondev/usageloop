"""Telling a running Gemini window from a reset time that moves with every check.

The numbers follow readings from real accounts: a fixed reset repeats to the
second, a moving one is always five hours from the check, and a renewed window
ends exactly one period after the last.
"""
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from sentinel.agy import Bucket
from sentinel.agy_usage import AntigravityReader
from sentinel.provider_view import countdown_text, date_text, window_state

HOUR, PERIOD, T0 = 3600, 18000, 1_800_000_000


class Readings(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.reader = AntigravityReader(True)

    def take(self, at, reset, remaining=100.0, group="Gemini"):
        self.at = at
        self.reader.present((Bucket("5h", remaining, reset, group), Bucket("weekly", 88.0, at + 400000, group)), at)
        return self.reader.clock(group)

    def state(self, group="Gemini"):
        return window_state(self.reader.view(self.at, group).windows[0], self.at)

    def test_one_full_reading_never_becomes_a_running_window(self):
        for left in range(60, PERIOD + 60, 300):
            with self.subTest(left=left):
                reader = self.reader = AntigravityReader(True)
                self.take(T0, T0 + left)
                self.assertIn(reader.clock("Gemini").state, {"idle", "unclear"})
                self.assertNotEqual("running", self.state())

    def test_a_moving_reset_is_not_a_window_however_often_it_is_read(self):
        at = T0
        for gap in (2, 3, 2, 4, 15, 31, 600, 601, 7200):
            at += gap
            self.assertEqual("idle", self.take(at, at + PERIOD).state)
        self.assertEqual("No window running", countdown_text(self.reader.view(at).windows[0], at))

    def test_refreshing_every_few_seconds_does_not_hold_a_moving_reset_still(self):
        for step in range(40):
            at = T0 + step * 3
            self.take(at, at + PERIOD)
            self.assertNotEqual("running", self.state(), f"reading {step + 1}")

    def test_a_second_reading_settles_a_fixed_unused_window(self):
        reset = T0 + 3 * HOUR
        self.assertEqual("unclear", self.take(T0, reset).state)
        window = self.reader.view(T0).windows[0]
        self.assertEqual(("Reset time not confirmed yet", "The next check will settle it"),
                         (countdown_text(window, T0), date_text(window, T0)))
        # Two reads seconds apart could both come from one cached answer.
        self.assertEqual("unclear", self.take(T0 + 4, reset + 1).state)
        self.assertEqual("running", self.take(T0 + 35, reset).state)
        window = self.reader.view(self.at).windows[0]
        self.assertEqual((100.0, reset), (window.remaining, window.reset_at))
        self.assertIn("Resets in 3h", countdown_text(window, self.at))
        self.assertFalse(self.reader.clock("Gemini").renewed)

    def test_renewal_is_recognised_from_the_window_before_it(self):
        reset = T0 + HOUR
        self.assertEqual("running", self.take(T0, reset, 99.2).state)
        renewed = self.take(reset + 600, reset + PERIOD)
        self.assertEqual(("running", True, reset + PERIOD), (renewed.state, renewed.renewed, renewed.reset_at))
        # Using some of it doesn't move its end or change where it came from.
        used = self.take(reset + 4000, reset + PERIOD, 99.7)
        self.assertEqual(("running", True), (used.state, used.renewed))
        again = self.take(reset + PERIOD + 900, reset + 2 * PERIOD)
        self.assertEqual(("running", True), (again.state, again.renewed))

    def test_right_after_a_reset_a_moving_time_looks_the_same_so_nothing_is_claimed(self):
        reset = T0 + HOUR
        self.take(T0, reset, 99.2)
        self.assertEqual("unclear", self.take(reset + 1, reset + 1 + PERIOD).state)
        self.assertEqual("idle", self.take(reset + 601, reset + 601 + PERIOD).state)

    def test_renewal_stops_and_the_card_goes_back_to_no_window(self):
        reset = T0 + HOUR
        self.take(T0, reset, 99.2)
        self.take(reset + 600, reset + PERIOD)
        self.assertEqual("idle", self.take(reset + PERIOD + 5400, reset + 2 * PERIOD + 5400).state)

    def test_a_window_someone_started_is_not_called_a_renewal(self):
        reset = T0 + HOUR
        self.take(T0, reset, 99.2)
        for late in (30, 600, 5000):
            with self.subTest(late=late):
                clock = self.take(reset + late + 60, reset + late + PERIOD, 99.8)
                self.assertEqual(("running", False), (clock.state, clock.renewed))

    def test_a_wrong_pc_clock_settles_on_the_second_reading(self):
        for off in (-240, 240):
            with self.subTest(off=off):
                self.reader = AntigravityReader(True)
                self.take(T0, T0 + PERIOD + off)
                self.assertEqual("idle", self.take(T0 + 600, T0 + 600 + PERIOD + off).state)
                self.assertEqual("running", self.take(T0 + 1200, T0 + 900 + PERIOD + off, 99.0).state)

    def test_contradicting_readings_follow_the_newest_one(self):
        reset = T0 + 2 * HOUR
        self.take(T0, reset)
        self.assertEqual("running", self.take(T0 + 600, reset).state)
        self.assertEqual("idle", self.take(T0 + 1200, T0 + 1200 + PERIOD).state)
        self.assertEqual("unclear", self.take(T0 + 1800, reset + 1234).state)

    def test_groups_are_judged_apart_and_turning_off_forgets(self):
        buckets = lambda at: (Bucket("5h", 100.0, T0 + 2 * HOUR, "Claude / GPT"), Bucket("5h", 100.0, at + PERIOD, "Gemini"))
        for at in (T0, T0 + 600):
            self.reader.present(buckets(at), at)
        self.at = T0 + 600
        self.assertEqual(("running", "idle"), (self.state("Claude / GPT"), self.state()))
        self.reader.set_enabled(False)
        self.reader.set_enabled(True)
        self.assertEqual("idle", self.reader.clock("Gemini").state)
        self.reader.present(buckets(T0 + 1200), T0 + 1200)
        self.assertEqual("unclear", self.reader.clock("Claude / GPT").state)

    def test_missing_reset_time_stays_a_plain_full_allowance(self):
        self.assertEqual("idle", self.take(T0, None).state)
        self.assertEqual("idle", self.state())
        self.assertEqual("idle", self.take(T0 + 600, None).state)

    def test_judging_a_reading_never_asks_for_another(self):
        with patch.object(AntigravityReader, "_begin", Mock(side_effect=AssertionError("read"))):
            self.take(T0, T0 + 3 * HOUR)
            self.state()


if __name__ == "__main__":
    unittest.main()

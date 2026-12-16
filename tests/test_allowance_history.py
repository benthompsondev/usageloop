import json
from pathlib import Path
import tempfile
import unittest

from sentinel.allowance_history import (HEARTBEAT, RETENTION, AllowanceHistory, AllowanceReading, account_tag,
                                        current_period, forecast)
from sentinel.monitoring import normalize_monitoring


RESET = 1_800_018_000
START = RESET - 18_000


def reading(minute, used, *, account="a", window="five_hour", resets_at=RESET):
    return AllowanceReading(START + int(minute * 60), account, window, used, resets_at)


def steady(first, last, start, per_hour, step=10):
    return [reading(m, round(start + per_hour * (m - first) / 60)) for m in range(first, last + 1, step)]


class ForecastTests(unittest.TestCase):
    def estimate(self, readings, later=0):
        period = current_period(readings, readings[-1].account, readings[-1].window)
        return forecast(period, readings[-1].at + later)

    def test_fast_use_gives_a_range_before_the_reset(self):
        result = self.estimate(steady(10, 70, 20, 40))
        self.assertEqual("runs_out", result.status)
        self.assertLess(result.earliest, result.latest)
        self.assertLess(result.latest, RESET)
        exact = START + 70 * 60 + 40 / 40 * 3600
        self.assertTrue(result.earliest <= exact <= result.latest)

    def test_slow_use_lasts_and_borderline_use_stays_open(self):
        self.assertEqual("lasts", self.estimate(steady(10, 70, 5, 6)).status)
        self.assertEqual("may_run_out", self.estimate(steady(60, 120, 44, 14)).status)

    def test_no_estimate_without_enough_evidence(self):
        self.assertEqual("not_enough", forecast([], START).status)
        for readings in ([reading(10, 40)], [reading(10, 40), reading(15, 60)],
                         [reading(10, 40), reading(40, 42)], [reading(10, 10), reading(100, 60)],
                         steady(10, 70, 20, 40)[:-1] + [reading(70, 60, resets_at=None)]):
            with self.subTest(readings=readings):
                self.assertEqual("not_enough", self.estimate(readings).status)
        self.assertEqual("not_enough", self.estimate(steady(10, 70, 20, 40), later=16 * 60).status)
        weekly = [reading(m, 20 + m // 5, window="weekly", resets_at=RESET + 400_000) for m in range(10, 71, 10)]
        self.assertEqual("not_enough", self.estimate(weekly).status)

    def test_quiet_and_reached_are_not_projected(self):
        self.assertEqual("quiet", self.estimate([reading(m, 40) for m in range(10, 60, 10)]).status)
        self.assertEqual("reached", self.estimate([reading(10, 90), reading(40, 100)]).status)
        # A burst followed by a quiet hour is quiet now, whatever came before.
        self.assertEqual("quiet", self.estimate(steady(0, 30, 10, 60) + [reading(m, 40) for m in range(40, 101, 10)]).status)

    def test_resets_and_account_changes_start_again(self):
        old = steady(10, 70, 20, 40)
        for after in (reading(80, 2), reading(80, 70, resets_at=RESET + 18_000), reading(80, 70, account="b")):
            period = current_period([*old, after], after.account, "five_hour")
            self.assertEqual([after], period)
            self.assertEqual("not_enough", forecast(period, after.at).status)
        jitter = reading(80, 70, resets_at=RESET + 4)
        self.assertEqual(len(old) + 1, len(current_period([*old, jitter], "a", "five_hour")))
        # Coming back to the first account never joins up across the gap.
        self.assertEqual(1, len(current_period([*old, reading(75, 5, account="b"), reading(80, 70)], "a", "five_hour")))

    def test_a_gap_in_readings_is_not_smoothed_over(self):
        before, after = steady(10, 40, 10, 40), steady(120, 150, 60, 20)
        result = self.estimate(before + after)
        self.assertEqual((10, 30), (result.rise, result.minutes))


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state/allowance.jsonl"
        self.history = AllowanceHistory(self.path)

    def test_keeps_changes_and_heartbeats_only(self):
        for minute, used in ((0, 10), (1, 10), (5, 11), (6, 11), (5 + HEARTBEAT // 60, 11)):
            self.assertTrue(self.history.record([reading(minute, used)]))
        self.assertEqual([0, 5, 20], [(r.at - START) // 60 for r in self.history.load()])
        again = AllowanceHistory(self.path)
        again.record([reading(21, 11)])
        self.assertEqual(3, len(again.load()))

    def test_damage_is_skipped_and_old_readings_expire(self):
        self.history.record([reading(0, 10)])
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write('{"at": 1\n[]\n{"at":5,"account":"a","window":"five_hour","used":900,"resets_at":1}\n')
        self.history.record([reading(30, 20)])
        self.assertEqual([10, 20], [r.used for r in self.history.load()])
        self.history.prune(START + RETENTION + 60)
        self.assertEqual([20], [r.used for r in self.history.load()])
        self.assertEqual(1, len(self.path.read_text(encoding="utf-8").splitlines()))

    def test_clear_removes_everything(self):
        self.history.record([reading(0, 10)])
        self.assertTrue(self.history.clear())
        self.assertFalse(self.path.exists())
        self.assertEqual([], self.history.load())
        self.history.record([reading(1, 10)])
        self.assertEqual(1, len(self.history.load()))

    def test_only_percentages_times_and_a_salted_tag_are_saved(self):
        payload = {"accountId": "account-secret", "rateLimits": {
            "limitId": "codex", "planType": "plus",
            "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": RESET},
            "secondary": {"usedPercent": 40, "windowDurationMins": 10080, "resetsAt": RESET + 90_000}}}
        self.assertNotEqual(account_tag("account-secret", b"salt"), account_tag("account-secret", b"other"))
        self.assertEqual("", account_tag(None, b"salt"))
        snapshot = normalize_monitoring(payload, START + 5.5)
        self.assertNotIn("secret", repr(snapshot))
        self.assertTrue(self.history.add(snapshot))
        self.assertEqual(16, len(self.history.load()[0].account))
        self.assertTrue(AllowanceHistory(self.path).add(snapshot))
        self.assertEqual(1, len({r.account for r in self.history.load()}))
        text = self.path.read_text(encoding="utf-8")
        self.assertNotIn("secret", text)
        self.assertNotIn("plus", text)
        self.assertEqual([("five_hour", 12), ("weekly", 40)], [(r.window, r.used) for r in self.history.load()])
        self.assertEqual({"at", "account", "window", "used", "resets_at"}, set(json.loads(text.splitlines()[0])))


if __name__ == "__main__":
    unittest.main()

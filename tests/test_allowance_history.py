import json
from pathlib import Path
import tempfile
import unittest

from sentinel.allowance_history import (HEARTBEAT, RETENTION, AllowanceHistory, AllowanceReading, account_tag,
                                        current_period, forecast, recent_use)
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


def snapshot(minute, used, *, account="account-secret", resets_at=RESET):
    return normalize_monitoring({"accountId": account, "rateLimits": {
        "limitId": "codex", "planType": "plus",
        "primary": {"usedPercent": used, "windowDurationMins": 300, "resetsAt": resets_at},
        "secondary": {"usedPercent": 40, "windowDurationMins": 10080, "resetsAt": RESET + 90_000}}},
        START + minute * 60 + 0.5)


class RecentUseTests(unittest.TestCase):
    def since(self, readings, later=0):
        found = recent_use(current_period(readings, readings[-1].account, readings[-1].window), readings[-1].at + later)
        return found and (found[0], (found[1] - START) // 60)

    def test_compares_two_real_checks_in_the_same_period(self):
        self.assertEqual((20, 30), self.since([reading(0, 5), reading(30, 10), reading(60, 25), reading(90, 30)]))
        self.assertEqual((25, 0), self.since([reading(0, 5), reading(90, 30)]), "the check before, if none is recent")
        self.assertEqual((0, 10), self.since([reading(10, 40), reading(40, 40)]))

    def test_the_weekly_figure_looks_back_a_day(self):
        weekly = [reading(60 * hour, used, window="weekly", resets_at=RESET + 600_000)
                  for hour, used in ((0, 10), (20, 14), (30, 20))]
        self.assertEqual((6, 1_200), self.since(weekly))

    def test_nothing_is_claimed_without_two_comparable_checks(self):
        for readings in ([reading(10, 40)], [reading(10, 40), reading(12, 44)],
                         [reading(10, 40), reading(40, 5)],
                         [reading(10, 40), reading(40, 50, account="b")],
                         [reading(10, 40), reading(40, 50, resets_at=RESET + 18_000)]):
            with self.subTest(readings=readings):
                self.assertIsNone(self.since(readings))
        self.assertIsNone(self.since([reading(10, 40), reading(40, 50)], later=18_000), "that window has ended")


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state/allowance.jsonl"
        self.history = AllowanceHistory(self.path)

    def used(self, history=None, window="five_hour"):
        return [r.used for r in (history or self.history).view(window)]

    def test_nothing_is_written_until_history_is_kept(self):
        for minute, used in ((0, 10), (10, 20)):
            self.history.add(snapshot(minute, used), keep=False)
        self.assertEqual([10, 20], self.used())
        self.assertFalse(self.path.parent.exists())
        self.history.add(snapshot(20, 30), keep=True)
        self.assertTrue(self.history.saved)
        again = AllowanceHistory(self.path)
        again.add(snapshot(21, 30), keep=False)
        self.assertEqual([30, 30], self.used(again))

    def test_turning_history_on_keeps_the_check_on_screen(self):
        for minute, used in ((0, 10), (10, 20)):
            self.history.add(snapshot(minute, used), keep=False)
        self.history.save_latest()
        self.history.save_latest()
        self.assertEqual([20], [r.used for r in AllowanceHistory(self.path).readings if r.window == "five_hour"])

    def test_keeps_changes_and_heartbeats_only(self):
        for minute, used in ((0, 10), (1, 10), (5, 11), (6, 11), (5 + HEARTBEAT // 60, 11), (21, 11)):
            self.history.add(snapshot(minute, used), keep=True)
        saved = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([0, 5, 20], [(r["at"] - START) // 60 for r in saved if r["window"] == "five_hour"])
        # The newest check still closes the line, saved or not.
        self.assertEqual(21, (self.history.view("five_hour")[-1].at - START) // 60)

    def test_accounts_never_mix(self):
        self.history.add(snapshot(0, 80), keep=True)
        self.history.add(snapshot(10, 5, account="another"), keep=True)
        self.assertEqual([5], self.used())
        self.assertEqual(1, len(self.history.period("five_hour")))
        self.history.add(snapshot(20, 82), keep=True)
        self.assertEqual([80, 82], self.used())
        self.assertEqual(1, len(self.history.period("five_hour")), "use between the two checks is unknown")

    def test_damage_is_skipped_and_old_readings_expire(self):
        self.history.add(snapshot(0, 10), keep=True)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write('{"at": 1\n[]\n{"at":5,"account":"a","window":"five_hour","used":900,"resets_at":1}\n')
        self.history.add(snapshot(30, 20), keep=True)
        self.history.prune(START + RETENTION + 60)
        self.assertEqual([20], [r.used for r in self.history.readings if r.window == "five_hour"])
        self.assertEqual(2, len(self.path.read_text(encoding="utf-8").splitlines()))

    def test_clear_removes_everything(self):
        self.history.add(snapshot(0, 10), keep=True)
        tag = self.history.account
        self.assertTrue(self.history.clear())
        self.assertEqual([], list(self.path.parent.iterdir()))
        self.assertEqual([], self.used())
        self.history.add(snapshot(1, 10), keep=True)
        self.assertEqual([10], self.used())
        self.assertNotEqual(tag, self.history.account)

    def test_a_failed_save_is_reported_and_the_session_carries_on(self):
        self.path.parent.parent.joinpath("state").write_text("in the way", encoding="utf-8")
        self.history.add(snapshot(0, 10), keep=True)
        self.assertTrue(self.history.save_failed)
        self.assertEqual([10], self.used())

    def test_only_percentages_times_and_a_salted_tag_are_saved(self):
        self.assertNotEqual(account_tag("account-secret", b"salt"), account_tag("account-secret", b"other"))
        self.assertEqual("", account_tag(None, b"salt"))
        self.assertNotIn("secret", repr(snapshot(0, 12)))
        self.history.add(snapshot(0, 12), keep=True)
        AllowanceHistory(self.path).add(snapshot(30, 12), keep=True)
        rows = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(4, len(rows))
        self.assertEqual(1, len({row["account"] for row in rows}))
        self.assertEqual(16, len(rows[0]["account"]))
        self.assertEqual({"at", "account", "window", "used", "resets_at"}, set(rows[0]))
        text = self.path.read_text(encoding="utf-8")
        self.assertNotIn("secret", text)
        self.assertNotIn("plus", text)


if __name__ == "__main__":
    unittest.main()

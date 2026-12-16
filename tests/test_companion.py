"""History, the allowance guide and first-run setup. None of these may start a window."""

from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import test_desktop as desktop_fixtures
from sentinel.allowance_history import AllowanceReading, used_between
from sentinel.app_state import AppSettings, AppStateStore, ProviderViewState
from sentinel.diagnostics import ConnectionStatus
from sentinel.history_chart import HistoryChart, periods, time_ticks
from sentinel.monitoring import MonitoringSettings, normalize_monitoring
from sentinel.protocol import AuthenticationUnavailableError


NOW = int(time.time())
RESET = NOW + 7_200
WEEK_RESET = NOW + 3 * 86_400


def check(used, weekly=40, *, at=NOW, resets_at=RESET, week_resets_at=WEEK_RESET, account="one", plan="plus"):
    limits = {"limitId": "codex", "planType": plan, "secondary": {
        "usedPercent": weekly, "windowDurationMins": 10_080, "resetsAt": week_resets_at}}
    if used is not None:
        limits["primary"] = {"usedPercent": used, "windowDurationMins": 300, "resetsAt": resets_at}
    return normalize_monitoring({"accountId": account, "rateLimits": limits}, at)


class ComparisonTests(unittest.TestCase):
    def test_compares_only_the_same_account_and_period(self):
        self.assertEqual({"five_hour": (20, 25), "weekly": (40, 41)},
                         used_between(check(20, at=NOW - 600), check(25, 41)))
        self.assertEqual({"five_hour": None, "weekly": (40, 41)},
                         used_between(check(90, at=NOW - 600), check(3, 41, resets_at=RESET + 9_000)))
        self.assertEqual({"five_hour": None, "weekly": None},
                         used_between(check(20, at=NOW - 600), check(25, 41, account="two")))

    def test_an_unused_window_that_starts_while_measuring_still_counts(self):
        before = check(0, at=NOW - 600, resets_at=NOW - 600 + 18_000)
        self.assertEqual((0, 4), used_between(before, check(4, resets_at=NOW - 300 + 18_000))["five_hour"])
        self.assertIsNone(used_between(before, check(4, resets_at=NOW + 30_000))["five_hour"])


class PaceTests(unittest.TestCase):
    def test_weekly_pace_and_daily_share(self):
        snapshot = check(10, 60)
        self.assertEqual((60, 57), snapshot.pace("weekly", now=NOW, interval_minutes=5))
        self.assertEqual(13, snapshot.daily_share("weekly", now=NOW, interval_minutes=5))
        self.assertIsNone(snapshot.daily_share("five_hour", now=NOW, interval_minutes=5))
        self.assertIsNone(check(10, 100).daily_share("weekly", now=NOW, interval_minutes=5))
        self.assertIsNone(snapshot.daily_share("weekly", now=NOW + 3_600, interval_minutes=5))

    def test_weekly_only_needs_a_known_plan_and_no_five_hour_reading(self):
        self.assertTrue(check(None, plan="pro").weekly_only)
        self.assertFalse(check(None, plan="plus").weekly_only)
        self.assertFalse(check(None, plan="something-new").weekly_only)
        self.assertFalse(check(10, plan="pro").weekly_only)


class ChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_a_line_never_crosses_a_reset(self):
        rows = [AllowanceReading(NOW - 600 * i, "a", "five_hour", used, reset)
                for i, used, reset in ((4, 70, RESET - 18_000), (3, 80, RESET - 18_000), (2, 1, RESET), (1, 6, RESET))]
        self.assertEqual([2, 2], [len(part) for part in periods(rows)])

    def test_arrow_keys_read_each_check(self):
        chart = HistoryChart()
        self.addCleanup(chart.close)
        chart.set_data([AllowanceReading(NOW - 600, "a", "weekly", 20, RESET),
                        AllowanceReading(NOW, "a", "weekly", 25, RESET)], NOW - 3_600, RESET, even_pace=True)
        self.assertIn("75%", chart.accessibleDescription())
        QTest.keyClick(chart, Qt.Key.Key_Home)
        self.assertIn("80%", chart.accessibleDescription())
        QTest.keyClick(chart, Qt.Key.Key_Right)
        self.assertIn("75%", chart.accessibleDescription())
        chart.resize(560, 236)
        self.assertFalse(chart.grab().isNull())

    def test_ticks_fit_and_stay_inside_the_range(self):
        for days in (0.2, 1, 7, 30, 90):
            ticks = time_ticks(NOW - days * 86_400, NOW, 6)
            self.assertTrue(1 <= len(ticks) <= 8, (days, len(ticks)))
            self.assertTrue(all(NOW - days * 86_400 <= at <= NOW for at, _ in ticks))


class CompanionTests(unittest.TestCase):
    make_window = desktop_fixtures.DesktopTests.make_window

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def open(self, *, installed=True):
        state = ProviderViewState.waiting("codex", "Codex", installed=installed,
                                          runtime_identity="runtime:1" if installed else None)
        window, provider = self.make_window(state)
        window.thread_pool = desktop_fixtures.FakeThreadPool()
        self.addCleanup(lambda: [w.close() for w in (window.usage_snapshot, window.allowance_guide, window.welcome) if w])
        provider.next = check(20)
        provider.read_usage_snapshot = lambda identity: provider.snapshot_reads.append(identity) or provider.next
        return window, provider

    def assert_no_starts(self, window, provider):
        self.assertFalse(window.controller.settings.automation_enabled)
        self.assertEqual((0, 0, 0), (provider.probe_calls, provider.action_calls, provider.sync_calls))

    def refresh(self, window):
        window._start_monitor_read("snapshot")
        window.thread_pool.run_next()

    def test_history_is_opt_in_and_survives_other_choices(self):
        window, provider = self.open()
        saved = window.allowance_history.path
        self.refresh(window)
        self.assertFalse(saved.exists())
        window.show_usage_snapshot(tab=1, refresh=False)
        dialog = window.usage_snapshot
        self.assertEqual(dialog.HISTORY_TAB, dialog.tabs.currentIndex())
        self.assertFalse(dialog.keep_history.isChecked())
        dialog.keep_history.click()
        self.assertTrue(window.controller.store.load().monitoring.keep_history)
        provider.next = check(30)
        self.refresh(window)
        self.assertTrue(saved.exists())
        options = window.monitoring_options
        options.interval.setCurrentIndex(options.interval.findData(15))
        self.assertTrue(window.controller.store.load().monitoring.keep_history)
        self.assertTrue(dialog.keep_history.isChecked())
        self.assert_no_starts(window, provider)

    def test_an_empty_history_offers_to_start_one(self):
        window, provider = self.open()
        self.refresh(window)
        window.show_usage_snapshot(tab=1, refresh=False)
        dialog = window.usage_snapshot
        self.assertFalse(dialog.history_invite.isHidden())
        self.assertTrue(dialog.history_storage.isHidden())
        dialog.start_history.click()
        self.assertTrue(window.controller.store.load().monitoring.keep_history)
        self.assertTrue(window.monitoring_options.keep.isChecked())
        self.assertTrue(window.allowance_history.saved, "the check on screen starts the history")
        self.assertTrue(dialog.history_invite.isHidden())
        # Regular checks are a second choice, never bundled with the first.
        self.assertEqual(0, window.controller.store.load().monitoring.interval_minutes)
        self.assertFalse(dialog.check_regularly.isHidden())
        dialog.check_regularly.click()
        self.assertEqual(15, window.controller.store.load().monitoring.interval_minutes)
        dialog.redraw_history()
        self.assertTrue(dialog.check_regularly.isHidden())
        self.assert_no_starts(window, provider)

    def test_the_dashboard_says_what_was_used_recently(self):
        window, _ = self.open()
        for minutes, used in ((50, 30), (20, 35), (0, 42)):
            window.allowance_history.add(check(used, at=NOW - minutes * 60), keep=False)
        window.monitor_snapshot, window.monitor_identity = check(42), "runtime:1"
        window.refresh_clock(now=NOW)
        self.assertIn("Used 12% since", window.usage_cards.recent.text())
        window.allowance_history.clear()
        window.refresh_clock(now=NOW)
        self.assertTrue(window.usage_cards.recent.isHidden())

    def test_clearing_history_asks_first(self):
        window, provider = self.open()
        window.monitoring_options.keep.click()
        self.refresh(window)
        window.confirm_clear_history = lambda: False
        window.monitoring_options.clear_history.click()
        self.assertTrue(window.allowance_history.saved)
        window.confirm_clear_history = lambda: True
        window.monitoring_options.clear_history.click()
        self.assertFalse(window.allowance_history.saved)
        self.assertFalse(window.allowance_history.salt_path.exists())
        self.assertEqual([], window.allowance_history.view("five_hour"))

    def test_the_dashboard_estimate_replaces_the_pace_only_when_it_matters(self):
        window, _ = self.open()
        cards = window.usage_cards
        for minutes, used in ((60, 30), (40, 45), (20, 60), (0, 75)):
            window.allowance_history.add(check(used, at=NOW - minutes * 60), keep=False)
        window.monitor_snapshot, window.monitor_identity = check(75), "runtime:1"
        window.refresh_clock(now=NOW)
        self.assertFalse(cards.estimate_chip.isHidden())
        self.assertTrue(cards.pace_chip.isHidden())
        self.assertIn("if you keep going", cards.estimate.accessibleName())
        window.allowance_history.clear()
        window.refresh_clock(now=NOW)
        self.assertTrue(cards.estimate_chip.isHidden())
        self.assertFalse(cards.pace_chip.isHidden())

    def test_a_weekly_only_plan_has_no_empty_five_hour_card(self):
        window, _ = self.open()
        window.monitor_snapshot, window.monitor_identity = check(None, plan="pro"), "runtime:1"
        window.refresh_clock(now=NOW)
        self.assertTrue(window.usage_cards.metrics["five_hour"][0].isHidden())
        self.assertFalse(window.usage_cards.metrics["weekly"][0].isHidden())
        self.assertIn("Pro plan", window.dashboard_usage_summary.text())
        self.assertEqual("No five-hour start to schedule", window.schedule_card.mode_label.text())
        window.show_mini_usage()
        self.addCleanup(window.mini_usage_window.close)
        self.assertEqual("60% remaining", window.mini_usage_window.five_hour.accessibleName())
        self.assertEqual("Weekly allowance", window.mini_usage_window.weekly.text())
        window.show_usage_snapshot(tab=1, refresh=False)
        self.assertEqual("weekly", window.usage_snapshot.history_window.currentData())

    def test_measuring_compares_two_checks_the_person_asked_for(self):
        window, provider = self.open()
        window.guide_button.click()
        guide = window.allowance_guide
        self.refresh(window)
        self.assertIsNone(guide.before, "an ordinary check is not a measurement")
        guide.measure_button.click()
        self.assertFalse(guide.measure_button.isEnabled())
        window.thread_pool.run_next()
        self.assertIsNotNone(guide.before)
        provider.next = check(26, 41)
        self.refresh(window)
        self.assertTrue(guide.measure_result.isHidden())
        guide.measure_button.click()
        window.thread_pool.run_next()
        self.assertIn("6% used, from 80% to 74% remaining", guide.measure_result.text())
        self.assertIn("1% used", guide.measure_result.text())
        self.assert_no_starts(window, provider)

    def test_a_failed_or_blocked_measurement_can_be_tried_again(self):
        window, provider = self.open()
        window.show_allowance_guide()
        guide = window.allowance_guide

        def fail(_identity):
            raise AuthenticationUnavailableError()
        working, provider.read_usage_snapshot = provider.read_usage_snapshot, fail
        guide.measure_button.click()
        window.thread_pool.run_next()
        self.assertTrue(guide.measure_button.isEnabled())
        self.assertFalse(guide.measure_note.isHidden())
        provider.read_usage_snapshot = working
        window.active_operations["codex"] = "connection"
        guide.measure_button.click()
        self.assertTrue(guide.measure_button.isEnabled())
        self.assertFalse(window.thread_pool.workers)

    def test_welcome_appears_once_and_only_for_new_people(self):
        window, provider = self.open()
        self.assertIsNone(window.welcome)
        window.offer_welcome()
        self.assertTrue(window.welcome.isVisible())
        self.assertTrue(window.controller.store.load().welcome_seen)
        window.welcome.close()
        window.offer_welcome()
        self.assertFalse(window.welcome.isVisible())
        with tempfile.TemporaryDirectory() as folder:
            store = AppStateStore(Path(folder) / "state.json")
            self.assertFalse(store.load().welcome_seen)
            store.save(AppSettings(), {})
            self.assertFalse(store.load().welcome_seen)
            payload = json.loads(store.path.read_text(encoding="utf-8"))
            del payload["settings"]["welcome_seen"]
            store.path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertTrue(store.load().welcome_seen, "an upgrade is not a first run")

    def test_welcome_only_reads_and_each_choice_stands_alone(self):
        window, provider = self.open()
        window.offer_welcome()
        welcome = window.welcome
        self.assertEqual("connection", window.active_operations.get("codex"))
        window.thread_pool.run_next()
        self.assertEqual("Connected", welcome.sign_in_step.status.text())
        self.assertEqual([], provider.snapshot_reads)
        self.assertEqual(MonitoringSettings(), window.controller.settings.monitoring)
        for toggle, expected in ((welcome.low, MonitoringSettings(low_allowance=20)),
                                 (welcome.keep, MonitoringSettings(low_allowance=20, keep_history=True)),
                                 (welcome.low, MonitoringSettings(keep_history=True)),
                                 (welcome.background, MonitoringSettings(15, keep_history=True))):
            toggle.click()
            self.assertEqual(expected, window.controller.store.load().monitoring)
        self.assertEqual(15, window.monitoring_options.interval.currentData())
        welcome.finish.click()
        self.assertFalse(welcome.isVisible())
        window.thread_pool.run_next()
        self.assertEqual(["runtime:1"], provider.snapshot_reads)
        self.assert_no_starts(window, provider)

    def test_welcome_explains_a_missing_app_or_sign_in(self):
        window, provider = self.open(installed=False)
        self.assertTrue(window.refresh_usage_button.isHidden())
        self.assertEqual("Set up", window.connection_dashboard_button.text())
        window.connection_dashboard_button.click()
        welcome = window.welcome
        self.assertEqual("Not found", welcome.app_step.status.text())
        self.assertFalse(welcome.get_app.isHidden())
        self.assertFalse(welcome.finish.isEnabled())
        self.assertEqual([], provider.connection_reads)
        provider.state = replace(provider.state, installed=True, runtime_identity="runtime:1")
        provider.connection_result = ConnectionStatus.SIGN_IN_REQUIRED
        welcome.look.click()
        self.assertEqual("Looking…", welcome.app_step.status.text())
        while window.thread_pool.workers:
            window.thread_pool.run_next()
        self.assertEqual("Found", welcome.app_step.status.text())
        self.assertEqual("Sign-in needed", welcome.sign_in_step.status.text())
        self.assertFalse(welcome.finish.isEnabled())
        self.assertFalse(window.refresh_usage_button.isHidden())
        provider.connection_result = ConnectionStatus.CONNECTED
        welcome.check.click()
        while window.thread_pool.workers:
            window.thread_pool.run_next()
        self.assertTrue(welcome.finish.isEnabled())
        self.assert_no_starts(window, provider)


if __name__ == "__main__":
    unittest.main()

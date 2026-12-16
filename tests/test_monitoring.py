"""Regression contracts for banked resets and monitoring outside the scheduler."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from sentinel.app_state import AppSettings, AppStateStore
from sentinel.monitoring import (
    DAY, WEEK, MonitoringNoticeLog, MonitoringSettings, monitor_notices,
    normalize_activity, normalize_monitoring, reset_advice,
)


NOW = 1_800_000_000


def reading(*, expires=NOW + 800, weekly_reset=NOW + 1200, weekly_used=93, plan="plus",
            reset_type="codexRateLimits", count=1, status="available"):
    details = [{"id": "unpublished-credit-id", "status": status, "resetType": reset_type,
                "expiresAt": expires, "grantedAt": NOW - DAY, "title": "ignored private label"}]
    return {
        "rateLimits": {"limitId": "codex", "planType": plan,
                       "secondary": {"usedPercent": weekly_used, "windowDurationMins": 10080,
                                     "resetsAt": weekly_reset}},
        "rateLimitResetCredits": {"availableCount": count, "credits": details},
    }


class MonitoringTests(unittest.TestCase):
    def test_even_use_comparison_stays_at_read_time_and_omits_uncertain_windows(self):
        for used, duration, reset, expected in (
            (60, 300, NOW + 9000, (60, 50)),
            (0, 300, NOW + 9000, None),
            (60, 300, NOW + 18_000, None),
            (60, 300, NOW + 18_001, None),
            (60, 300, NOW + 30, None),
            (60, 300, None, None),
            (60, None, NOW + 9000, None),
        ):
            with self.subTest(used=used, duration=duration, reset=reset):
                payload = reading()
                payload["rateLimits"]["primary"] = {
                    "usedPercent": used, "windowDurationMins": duration, "resetsAt": reset,
                }
                snapshot = normalize_monitoring(payload, NOW)
                self.assertEqual(expected, snapshot.pace("five_hour", now=NOW + 60, interval_minutes=5))
                self.assertIsNone(snapshot.pace("five_hour", now=NOW + 361, interval_minutes=5))

    def test_missing_zero_capped_and_nonavailable_reset_details(self):
        old = normalize_monitoring({"rateLimits": {}}, NOW)
        self.assertIsNone(old.quota.reset_credit_count)
        self.assertIsNone(old.resets)
        zero = normalize_monitoring(reading(count=0), NOW)
        self.assertEqual(0, zero.quota.reset_credit_count)
        self.assertEqual((), zero.resets)
        capped = normalize_monitoring(reading(count=4, expires=None), NOW)
        self.assertEqual(4, capped.quota.reset_credit_count)
        self.assertEqual(1, len(capped.resets))
        self.assertIsNone(capped.resets[0].expires_at)
        self.assertEqual(NOW - DAY, capped.resets[0].granted_at)
        self.assertNotIn("unpublished-credit-id", repr(capped))
        self.assertNotIn("ignored private label", repr(capped))
        self.assertEqual((), normalize_monitoring(reading(status="redeemed"), NOW).resets)
        self.assertEqual((), normalize_monitoring(reading(status="redeeming"), NOW).resets)

    def test_invalid_and_conflicting_credit_rows_do_not_invent_deadlines(self):
        payload = reading(count=2, expires=False)
        self.assertIsNone(normalize_monitoring(payload, NOW).resets[0].expires_at)
        details = payload["rateLimitResetCredits"]["credits"]
        details.append(dict(details[0], expiresAt=NOW + 60))
        self.assertEqual((), normalize_monitoring(payload, NOW).resets)
        self.assertEqual([], monitor_notices(normalize_monitoring(reading(expires=NOW), NOW),
                                            MonitoringSettings(remind_day=True), now=NOW))

    def test_advice_weighs_coverage_allowance_expiry_and_reported_refresh(self):
        for kwargs, expected in (
            ({}, ("consider", "weekly")),
            ({"weekly_reset": NOW + 600}, ("wait", "weekly")),
            ({"weekly_used": 19}, ("check", None)),
            ({"plan": "prolite"}, ("consider", "weekly")),
            ({"plan": "unknown"}, ("check", None)),
            ({"reset_type": "unknown"}, ("check", None)),
            ({"expires": NOW - 1}, ("check", None)),
            ({"expires": None}, ("check", None)),
            ({"expires": NOW + 2 * DAY, "weekly_reset": NOW + 3 * DAY}, ("check", None)),
        ):
            with self.subTest(kwargs=kwargs):
                snapshot = normalize_monitoring(reading(**kwargs), NOW)
                self.assertEqual(expected, reset_advice(snapshot, snapshot.resets[0], now=NOW, interval_minutes=5))
        snapshot = normalize_monitoring(reading(expires=NOW + DAY), NOW)
        self.assertEqual(("check", None), reset_advice(snapshot, snapshot.resets[0],
                         now=NOW + 361, interval_minutes=5))

    def test_alerts_dedupe_across_restart_and_skip_missed_week_stage_on_resume(self):
        with tempfile.TemporaryDirectory() as root:
            log_path = Path(root) / "reminders.json"
            settings = MonitoringSettings(interval_minutes=5, remind_week=True, remind_day=True)
            expiry = NOW + 6 * DAY
            early = normalize_monitoring(reading(expires=expiry), NOW)
            weekly = monitor_notices(early, settings, now=NOW)
            self.assertEqual(1, len(weekly))
            self.assertEqual(weekly, MonitoringNoticeLog(log_path).claim(weekly, now=NOW))
            self.assertEqual([], MonitoringNoticeLog(log_path).claim(weekly, now=NOW))

            wake = NOW + 5 * DAY
            close = normalize_monitoring(reading(expires=expiry), wake)
            daily = monitor_notices(close, settings, now=wake)
            self.assertEqual(1, len(daily))
            self.assertEqual(daily, MonitoringNoticeLog(log_path).claim(daily, now=wake))
            self.assertEqual([], MonitoringNoticeLog(log_path).claim(daily, now=wake))
            self.assertIn(daily[0].keys[0], log_path.read_text())
            self.assertNotIn("unpublished-credit-id", log_path.read_text())

            missed = MonitoringNoticeLog(Path(root) / "after-sleep.json")
            self.assertEqual(daily, missed.claim(daily, now=wake))
            self.assertEqual([], missed.claim(weekly, now=wake))
            self.assertEqual([], monitor_notices(close, settings, now=expiry))

    def test_low_alerts_only_for_current_reads_and_each_reset_boundary(self):
        settings = MonitoringSettings(interval_minutes=5, low_allowance=20)
        snapshot = normalize_monitoring(reading(), NOW)
        notice, = monitor_notices(snapshot, settings, now=NOW)
        self.assertEqual(("low", "weekly", 7), (notice.kind, notice.window, notice.remaining))
        self.assertEqual([], monitor_notices(snapshot, settings, now=NOW + 361))
        refreshed = normalize_monitoring(reading(weekly_reset=NOW + WEEK), NOW)
        new, = monitor_notices(refreshed, settings, now=NOW)
        self.assertNotEqual(notice.keys, new.keys)
        with tempfile.TemporaryDirectory() as root:
            log = MonitoringNoticeLog(Path(root) / "monitor.json")
            self.assertEqual([notice], log.claim([notice], now=NOW))
            self.assertEqual([], log.claim([notice], now=NOW))
            self.assertEqual([new], log.claim([new], now=NOW))

    def test_token_activity_keeps_zero_and_gaps_distinct_and_never_uses_monthly_quota(self):
        now = datetime(2026, 12, 6, tzinfo=timezone.utc).timestamp()
        activity = normalize_activity({
            "summary": {"lifetimeTokens": 150, "accountId": "ignored"},
            "dailyUsageBuckets": [{"startDate": "2026-12-06", "tokens": 130},
                                  {"startDate": "2026-12-05", "tokens": 0},
                                  {"startDate": "2026-12-03", "tokens": False},
                                  {"startDate": "2025-12-06", "tokens": 5}],
        }, now)
        self.assertEqual(14, len(activity.days))
        self.assertEqual([None, None, 0, 130], [n for _, n in activity.days][-4:])
        self.assertEqual(150, activity.lifetime_tokens)
        self.assertNotIn("ignored", repr(activity))
        self.assertIsNone(normalize_activity({"dailyUsageBuckets": None}, now).days)

    def test_activity_window_rolls_at_utc_midnight_without_inventing_zeroes(self):
        midnight = datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()
        data = {"dailyUsageBuckets": [
            {"startDate": "2026-11-23", "tokens": 5},
            {"startDate": "2026-12-05", "tokens": 0},
            {"startDate": "2026-12-06", "tokens": 42},
        ]}
        before = normalize_activity(data, midnight - 1).days
        after = normalize_activity(data, midnight).days
        self.assertEqual("2026-11-23", before[0][0].isoformat())
        self.assertEqual("2026-11-24", after[0][0].isoformat())
        self.assertEqual([None, 0, 42], [value for _, value in before[-3:]])
        self.assertEqual([None, 0, 42, None], [value for _, value in after[-4:]])
        self.assertEqual("2026-12-07", after[-1][0].isoformat())

    def test_monitor_preferences_upgrade_and_validate_without_affecting_scheduling(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "state.json"
            path.write_text('{"settings": {"automation_enabled": true, "schedule_mode": "daily"}}')
            store = AppStateStore(path)
            previous = store.load()
            self.assertEqual(MonitoringSettings(), previous.monitoring)
            changed = replace(previous, monitoring=MonitoringSettings(15, True, False, 20))
            store.save(changed, {})
            self.assertEqual(changed, store.load())
            self.assertTrue(store.load().automation_enabled)
            self.assertEqual("daily", store.load().schedule_mode)
            self.assertEqual(MonitoringSettings(), MonitoringSettings.from_data(
                {"interval_minutes": True, "remind_week": "true", "low_allowance": 22}))

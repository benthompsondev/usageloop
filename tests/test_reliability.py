"""Focused release regressions; all providers and state roots here are synthetic."""

from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from sentinel.app_controller import ApplicationController
from sentinel.app_state import AppStateStore, ProviderViewState
from sentinel.classifier import Classification
from sentinel.history import SafeHistory
from sentinel.presentation import operational_presentation
from sentinel.providers import CodexProvider, CompatibilityResult
from sentinel.provider_runtime import ProviderOperationResult
from sentinel.quota import QuotaSnapshot, QuotaWindow
from sentinel.desktop import MainWindow
from sentinel.transport import TransportTimeoutError
from test_desktop import FakeStartup, FakeThreadPool


class StaticProvider:
    provider_id = "codex"

    def __init__(self, state):
        self.state = state
        self.probe_calls = 0

    def detect(self):
        return self.state

    def probe(self):
        self.probe_calls += 1
        return CompatibilityResult(True, "Waiting", "Compatible.", self.state.runtime_identity)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.history = SafeHistory(Path(self.root.name) / "history.jsonl")
        self.provider = StaticProvider(ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ))
        self.store = AppStateStore(Path(self.root.name) / "state.json")
        self.controller = self.start_controller()
        self.assertTrue(self.controller.set_automation_enabled(True))

    def start_controller(self):
        controller = ApplicationController(
            [self.provider], self.store, error_history=self.history
        )
        controller.start()
        return controller

    def failure(self, category="app_server_unavailable", identity="runtime:1"):
        return CompatibilityResult(
            False, "Reconnecting", "The Codex connection is temporarily unavailable.",
            identity, failure_category=category,
        )

    def success(self, identity="runtime:1"):
        return CompatibilityResult(True, "Waiting", "Compatibility confirmed.", identity)

    def test_transient_retry_timing_survives_restart_and_success_only_restores_eligibility(self):
        c = self.controller
        self.assertTrue(c.apply_compatibility("codex", self.failure(), now=100))
        self.assertEqual(1, c.states["codex"].compatibility_attempts)
        self.assertEqual(160, c.states["codex"].compatibility_next_retry_at)
        self.assertEqual("WAIT", c.decisions(now=159)["codex"].action)
        self.assertEqual("PROBE", c.decisions(now=160)["codex"].action)
        c = self.start_controller()
        self.assertEqual(1, c.states["codex"].compatibility_attempts)
        self.assertEqual("WAIT", c.decisions(now=159)["codex"].action)
        self.assertTrue(c.apply_compatibility("codex", self.failure(), now=160))
        self.assertEqual(280, c.states["codex"].compatibility_next_retry_at)
        self.assertTrue(c.apply_compatibility("codex", self.success(), now=280))
        self.assertIsNone(c.states["codex"].compatibility_next_retry_at)
        self.assertEqual("runtime:1", c.settings.compatible_runtime_identities["codex"])
        self.assertNotEqual("ROLLOVER", c.decisions(now=280)["codex"].action)

    def test_exhaustion_caps_episode_and_does_not_reset_on_ticks_or_restart(self):
        c = self.controller
        for now, next_retry in ((100, 160), (160, 280), (280, 580),
                                (580, 1180), (1180, 2080), (2080, None)):
            self.assertTrue(c.apply_compatibility("codex", self.failure(), now=now))
            self.assertEqual(next_retry, c.states["codex"].compatibility_next_retry_at)
            self.assertEqual("WAIT" if next_retry else "NONE",
                             c.decisions(now=now)["codex"].action)
        self.assertEqual(6, c.states["codex"].compatibility_attempts)
        c = self.start_controller()
        self.assertEqual("NONE", c.decisions(now=4000)["codex"].action)
        self.assertEqual(6, c.states["codex"].compatibility_attempts)

    def test_nonretryable_pause_off_and_obsolete_identity_cannot_resume(self):
        c = self.controller
        self.assertTrue(c.apply_compatibility("codex", self.failure("authentication_unavailable"), now=100))
        self.assertIsNone(c.states["codex"].compatibility_next_retry_at)
        self.assertEqual("NONE", c.decisions(now=1000)["codex"].action)
        self.provider.state = replace(self.provider.state, runtime_identity="runtime:2")
        c.refresh_local_states()
        self.assertFalse(c.apply_compatibility("codex", self.success(), now=200))
        self.assertNotIn("runtime:1", c.settings.compatible_runtime_identities.values())
        self.assertTrue(c.set_automation_enabled(False))
        self.assertEqual("NONE", c.decisions(now=300)["codex"].action)

    def test_off_and_explicit_pause_end_pending_retries_without_reenable(self):
        c = self.controller
        self.assertTrue(c.apply_compatibility("codex", self.failure(), now=100))
        self.assertTrue(c.set_automation_enabled(False))
        self.assertIsNone(c.states["codex"].compatibility_next_retry_at)
        self.assertEqual("NONE", c.decisions(now=160)["codex"].action)
        self.assertTrue(c.set_automation_enabled(True))
        self.assertEqual("NONE", c.decisions(now=160)["codex"].action)
        later = datetime(2026, 9, 23, 12).timestamp()
        self.assertTrue(c.apply_compatibility("codex", self.failure(), now=later, explicit=True))
        c.set_schedule_mode("daily")
        self.assertTrue(c.pause_until_tomorrow(now=later + 1))
        self.assertIsNone(c.states["codex"].compatibility_next_retry_at)
        self.assertEqual("WAIT", c.decisions(now=later + 2)["codex"].action)

    def test_only_quota_backend_errors_receive_bounded_pre_send_retries(self):
        for category, stage, origin, expect_retry in (
            ("rate_limits_unavailable", "quota_read", "pre_send", True),
            ("rate_limits_unavailable", "quota_read", None, True),
            ("rate_limits_unavailable", None, "pre_send", False),
            ("rate_limits_unavailable", "quota_read", "unknown_start", False),
            ("authentication_unavailable", "quota_read", "pre_send", False),
            ("protocol_unsupported", "quota_read", "pre_send", False),
        ):
            with self.subTest(category=category, stage=stage, origin=origin):
                c = self.start_controller()
                c.apply_compatibility("codex", self.success(), now=99)
                failure = replace(self.failure(category), failure_stage=stage)
                self.assertTrue(c.apply_compatibility("codex", failure, now=100,
                                                      explicit=True, failure_origin=origin))
                actual = c.states["codex"].compatibility_next_retry_at
                self.assertEqual(160 if expect_retry else None, actual)

    def test_exhausted_recovery_rechecks_once_at_a_later_slot_in_each_schedule(self):
        now = datetime(2026, 11, 25, 12).timestamp()
        for mode in ("continuous", "daily", "weekly"):
            with self.subTest(mode=mode):
                c = self.start_controller()
                c.set_schedule_mode(mode)
                state = self.provider.state.with_reset(int(now - 120), verified_at=now - 240)
                self.provider.state = state
                c.update_provider_state(state)
                failure = replace(self.failure("rate_limits_unavailable"), failure_stage="quota_read")
                c.apply_compatibility("codex", failure, now=now, explicit=True, failure_origin="pre_send")
                c.expire_compatibility(now=now + 3600)
                self.assertFalse(c.claim_recovery_opportunity("codex", now=now + 3600))
                late = now + 3 * 86400
                if mode == "continuous":
                    late = now + 5 * 3600
                self.assertTrue(c.claim_recovery_opportunity("codex", now=late))
                c.apply_compatibility("codex", failure, now=late, opportunity=True)
                self.assertIsNone(c.states["codex"].compatibility_next_retry_at)
                c = self.start_controller()
                self.assertFalse(c.claim_recovery_opportunity("codex", now=late + 15))
                self.assertEqual(state.reset_at, c.states["codex"].reset_at)
                self.assertTrue(c.claim_recovery_opportunity("codex", now=late + 86400))

    def test_later_opportunity_respects_pause_off_and_unknown_send(self):
        now = datetime(2026, 11, 25, 12).timestamp()
        c = self.start_controller()
        c.set_schedule_mode("daily")
        state = self.provider.state.with_reset(int(now - 120), verified_at=now - 240)
        self.provider.state = state
        c.update_provider_state(state)
        c.apply_compatibility("codex", self.failure(), now=now, failure_origin="pre_send")
        c.expire_compatibility(now=now + 3600)
        late = now + 3 * 86400
        self.assertTrue(c.pause_until_tomorrow(now=late))
        self.assertFalse(c.claim_recovery_opportunity("codex", now=late + 60))
        c.set_automation_enabled(False)
        self.assertFalse(c.claim_recovery_opportunity("codex", now=late + 86400))
        c.apply_compatibility("codex", self.failure(), now=late, explicit=True,
                              failure_origin="unknown_start")
        c.set_automation_enabled(True)
        self.assertFalse(c.claim_recovery_opportunity("codex", now=late + 86400))

    def test_stranded_v140_migrates_to_one_read_only_probe_with_same_runtime(self):
        now = 2_000_000_000
        old = replace(
            self.provider.state.with_reset(now - 120, verified_at=now - 240),
            status="Needs attention", last_action="ANCHOR_VERIFIED", outcome_category="READY",
            detail="The check stopped safely (app_server_timeout). Nothing was retried. See Settings for detail.",
        )
        settings = replace(self.controller.settings, compatible_runtime_identities={"codex": "runtime:1"},
                           checked_runtime_identities={"codex": "runtime:1"})
        self.store.save(settings, {"codex": old})
        attempt = self.history.reserve_trigger(
            mode="rollover", idempotency_key=f"rollover:{old.reset_at}",
            boundary_reset_at=old.reset_at, model="gpt-6-luna", reasoning_effort="low", now=now - 45,
        )
        self.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=now - 40)
        self.history.transition_trigger(attempt.attempt_id, "request_possibly_sent", now=now - 35)
        guarded = self.history.trigger_attempts()
        migrated = self.start_controller()
        state = migrated.states["codex"]
        self.assertEqual("PROBE", migrated.decisions(now=now)["codex"].action)
        self.assertEqual(old.reset_at, state.reset_at)
        self.assertEqual(old.last_action, state.last_action)
        self.assertEqual("unknown_start", state.compatibility_failure_origin)
        self.assertEqual(guarded, self.history.trigger_attempts())
        self.assertEqual("request_possibly_sent", guarded[-1].state)
        self.assertTrue(migrated.apply_compatibility("codex", self.failure(), now=now))
        self.assertIsNone(migrated.states["codex"].compatibility_next_retry_at)

    def test_expiration_is_actionable_once_and_preserves_history(self):
        c = self.controller
        self.assertTrue(c.apply_compatibility("codex", self.failure(), now=100))
        self.assertEqual(["codex"], c.expire_compatibility(now=3701))
        self.assertEqual([], c.expire_compatibility(now=3702))
        self.assertEqual("NONE", c.decisions(now=3702)["codex"].action)
        self.assertEqual(1, sum(row["phase"] == "exhausted"
                                for row in self.history.recent_compatibility_events()))

    def test_read_only_sync_updates_quota_without_erasing_recovery_or_send_guard(self):
        c = self.controller
        prior = replace(c.states["codex"], automation_blocked_until=1000,
                        last_action="ANCHOR_NOT_VERIFIED")
        c.update_provider_state(prior)
        c.apply_compatibility("codex", self.failure(), now=100)
        incident = c.states["codex"].compatibility_incident_id
        sample = replace(c.states["codex"], status="Ready", reset_at=900,
                         weekly_used_percent=20, usage_checked_at=130,
                         compatibility_incident_id=None,
                         compatibility_next_retry_at=None)
        self.assertTrue(c.apply_sync_result(sample))
        state = c.states["codex"]
        self.assertEqual(incident, state.compatibility_incident_id)
        self.assertEqual(160, state.compatibility_next_retry_at)
        self.assertEqual(900, state.reset_at)
        self.assertEqual(1000, state.automation_blocked_until)
        self.assertEqual("ANCHOR_NOT_VERIFIED", state.last_action)
        self.assertEqual("WAIT", c.decisions(now=140)["codex"].action)
        c.apply_compatibility("codex", self.success(), now=160)
        self.assertEqual("WAIT", c.decisions(now=170)["codex"].action)

    def test_notification_dedup_survives_restart(self):
        c = self.controller
        c.apply_compatibility("codex", self.failure(), now=100)
        self.assertTrue(c.mark_compatibility_notified("codex", kind="blocked"))
        self.assertFalse(c.mark_compatibility_notified("codex", kind="blocked"))
        c = self.start_controller()
        self.assertFalse(c.mark_compatibility_notified("codex", kind="blocked"))
        self.assertTrue(c.mark_compatibility_notified("codex", kind="terminal"))
        self.assertFalse(c.mark_compatibility_notified("codex", kind="terminal"))

    def test_due_opportunity_is_recorded_once_without_becoming_a_trigger_attempt(self):
        c = self.controller
        c.set_schedule_mode("daily")
        c.set_daily_start_time(4, 30)
        due = datetime(2026, 9, 23, 5, 0).timestamp()
        boundary = datetime(2026, 9, 22, 23, 0).timestamp()
        c.update_provider_state(replace(c.states["codex"], reset_at=int(boundary)))
        c.apply_compatibility("codex", self.failure(), now=due - 60)
        self.assertTrue(c.record_blocked_opportunity("codex", now=due))
        self.assertFalse(c.record_blocked_opportunity("codex", now=due + 15))
        c = self.start_controller()
        self.assertFalse(c.record_blocked_opportunity("codex", now=due + 30))
        rows = [json.loads(line) for line in self.history.path.read_text().splitlines()]
        self.assertEqual(1, sum(row.get("event") == "compatibility_blocked_start" for row in rows))
        self.assertEqual([], self.history.trigger_attempts())

    def test_recovery_refresh_keeps_verified_boundary_through_restart(self):
        clock = [900]
        provider = CodexProvider(
            history=self.history, executable_finder=lambda: Path("fake-codex"),
            identity_reader=lambda _: "runtime:1", version_reader=lambda _: "test",
            now=lambda: clock[0],
        )
        controller = ApplicationController([provider], self.store, error_history=self.history)
        controller.start()
        controller.set_automation_enabled(True)
        controller.update_provider_state(replace(
            controller.states["codex"], reset_at=940, last_verified_at=900,
            usage_checked_at=900, weekly_used_percent=10, weekly_reset_at=80_000,
            quota_state="ANCHORED",
        ))
        controller.apply_compatibility("codex", self.failure(), now=1000)
        for observed_at in (1010, 1020, 1030, 1040):
            self.history.record_observation(
                QuotaSnapshot(observed_at, (
                    QuotaWindow("codex", "primary", 0, 300, observed_at + 18_000, None),
                    QuotaWindow("codex", "secondary", 10, 10080, 80_000, None),
                )),
                Classification("UNANCHORED", "high", "sliding", {"sample_count": 4}),
                "test",
            )
        clock[0] = 1040
        controller.apply_compatibility("codex", self.success(), now=1040)
        controller.refresh_local_states()
        state = controller.states["codex"]
        self.assertEqual(940, state.reset_at)
        self.assertEqual(19040, self.history.load_recent(now=1040)[-1].windows[0].resets_at)
        self.assertEqual("ROLLOVER", controller.decisions(now=1040)["codex"].action)
        self.assertEqual("due", operational_presentation(controller.settings, state, now=1040).kind)
        controller = ApplicationController([provider], self.store, error_history=self.history)
        controller.start()
        self.assertEqual(940, controller.states["codex"].reset_at)
        self.assertEqual("ROLLOVER", controller.decisions(now=1040)["codex"].action)
        day = datetime(2026, 9, 23, 11, 0).timestamp()
        controller.update_provider_state(replace(
            controller.states["codex"],
            reset_at=int(datetime(2026, 9, 23, 5, 0).timestamp()),
            last_verified_at=day - 6 * 3600,
        ))
        controller.set_schedule_mode("daily")
        controller.set_daily_start_time(4, 30)
        self.assertEqual("WAIT", controller.decisions(now=day)["codex"].action)
        controller = ApplicationController([provider], self.store, error_history=self.history)
        controller.start()
        self.assertEqual("WAIT", controller.decisions(now=day)["codex"].action)


class PresentationTests(unittest.TestCase):
    NOW = datetime(2026, 9, 23, 11, 0).timestamp()

    def settings(self, **changes):
        from sentinel.app_state import AppSettings
        return replace(AppSettings(automation_enabled=True, schedule_mode="daily",
                                   daily_start_hour=4, daily_start_minute=30,
                                   compatible_runtime_identities={"codex": "runtime:1"},
                                   checked_runtime_identities={"codex": "runtime:1"}), **changes)

    def state(self, **changes):
        return replace(ProviderViewState.waiting("codex", "Codex", installed=True,
                                                runtime_identity="runtime:1"), **changes)

    def test_active_window_next_action_uses_existing_schedule(self):
        now = datetime(2026, 9, 23, 10).timestamp()
        active = self.state(status="Ready", quota_state="ANCHORED",
                            reset_at=int(datetime(2026, 9, 23, 15).timestamp()),
                            last_verified_at=now - 60)
        weekly = self.settings(schedule_mode="weekly", weekly_start_times=((4, 0),) * 7)
        self.assertEqual(
            "Next start around today at 3:01 PM, after this window resets",
            operational_presentation(weekly, active, now=now).next_action,
        )
        evening = replace(active, reset_at=int(datetime(2026, 9, 23, 23, 30).timestamp()))
        self.assertEqual(
            "After this window: overnight pause · first start tomorrow at 4:00 AM",
            operational_presentation(weekly, evening,
                                     now=datetime(2026, 9, 23, 20).timestamp()).next_action,
        )
        daily = self.settings(schedule_mode="daily", daily_start_hour=4,
                              daily_start_minute=0)
        self.assertEqual(
            "Next start tomorrow at 4:00 AM",
            operational_presentation(daily, active, now=now).next_action,
        )
        continuous = self.settings(schedule_mode="continuous")
        self.assertEqual(
            "Next start around today at 3:01 PM, after this window resets",
            operational_presentation(continuous, active, now=now).next_action,
        )
        unavailable = self.settings(schedule_mode="weekly", weekly_start_times=None)
        self.assertIn("usable schedule",
                      operational_presentation(unavailable, active, now=now).next_action)

    def test_agy_automation_uses_its_own_switch_and_shows_next_start(self):
        now = datetime(2026, 12, 10, 9, 47).timestamp()
        settings = self.settings(
            automation_enabled=False,
            agy_automation_enabled=True,
            schedule_mode="weekly",
            weekly_start_times=((8, 30),) * 7,
            compatible_runtime_identities={"agy": "agy:1"},
            checked_runtime_identities={"agy": "agy:1"},
        )
        state = ProviderViewState(
            "agy",
            "Antigravity Gemini",
            True,
            True,
            "Ready",
            "Gemini Models has an active five-hour window.",
            runtime_identity="agy:1",
            reset_at=int(now + 5 * 60 * 60),
            last_verified_at=now - 60,
            quota_state="ANCHORED",
            usage_checked_at=now - 60,
            weekly_used_percent=59,
            weekly_reset_at=int(now + 7 * 24 * 60 * 60),
        )

        result = operational_presentation(settings, state, now=now)

        self.assertEqual("active_window", result.kind)
        self.assertIn("after this window resets", result.next_action)
        self.assertNotIn("Automation is off", result.banner_title)

    def test_unanchored_estimate_is_not_a_confirmed_active_window(self):
        result = operational_presentation(
            self.settings(), self.state(status="Ready", quota_state="UNANCHORED",
                                        reset_at=int(self.NOW + 18000),
                                        weekly_used_percent=20, usage_checked_at=self.NOW),
            now=self.NOW,
        )
        self.assertEqual("first_window", result.kind)
        self.assertEqual("No clock running yet", result.card_headline)
        self.assertNotIn("resets", result.next_action.lower())

    def test_running_clock_and_uncertain_start_are_reported_separately(self):
        state = self.state(
            status="Ready", quota_state="ANCHORED", reset_at=int(self.NOW + 3600),
            last_verified_at=self.NOW - 10, usage_checked_at=self.NOW - 10,
            weekly_used_percent=20, last_action="ANCHOR_NOT_VERIFIED",
        )
        result = operational_presentation(self.settings(), state, now=self.NOW)
        self.assertEqual("active_window_guarded", result.kind)
        self.assertEqual("1h 00m", result.card_headline)
        self.assertIn("unconfirmed", result.banner_detail)
        self.assertIn("not be retried", result.banner_detail)
        self.assertIn("unconfirmed", result.tray_text)
        self.assertFalse(result.manual_start_visible)
        self.assertEqual("ANCHOR_NOT_VERIFIED", state.last_action)
        self.assertNotIn("Successful", result.banner_detail)

    def test_guarded_sliding_expired_or_unverified_clock_stays_unconfirmed(self):
        state = self.state(status="Waiting", outcome_category="GUARDED",
                           last_action="ANCHOR_NOT_VERIFIED", weekly_used_percent=20)
        for changes in (
            dict(quota_state="UNANCHORED", reset_at=int(self.NOW + 18000), last_verified_at=self.NOW),
            dict(quota_state="ANCHORED", reset_at=int(self.NOW - 1), last_verified_at=self.NOW - 3600),
            dict(quota_state="ANCHORED", reset_at=int(self.NOW + 3600), last_verified_at=None),
        ):
            with self.subTest(changes=changes):
                result = operational_presentation(self.settings(), replace(state, **changes), now=self.NOW)
                self.assertEqual("guarded", result.kind)
                self.assertFalse(result.manual_start_visible)

    def test_normal_daily_wait_and_weekly_pause_have_no_alarm_or_manual_start(self):
        daily = self.state(reset_at=int(datetime(2026, 9, 23, 5).timestamp()),
                           quota_state="UNANCHORED", usage_checked_at=self.NOW,
                           weekly_used_percent=20, weekly_reset_at=int(self.NOW + 50000))
        result = operational_presentation(self.settings(), daily, now=self.NOW)
        self.assertEqual("waiting", result.kind)
        self.assertIn("scheduled", result.next_action.lower())
        self.assertFalse(result.manual_start_visible)
        self.assertNotIn("attention", result.card_status.lower())
        self.assertNotIn("first window", result.banner_title.lower())
        weekly = self.state(reset_at=int(datetime(2026, 9, 23, 0, 0).timestamp()),
                            quota_state="UNANCHORED", usage_checked_at=self.NOW,
                            weekly_used_percent=20, weekly_reset_at=int(self.NOW + 50000))
        at_night = datetime(2026, 9, 23, 2).timestamp()
        result = operational_presentation(
            self.settings(schedule_mode="weekly", weekly_start_times=((4, 30),) * 7),
            weekly, now=at_night,
        )
        self.assertEqual("overnight_pause", result.kind)
        self.assertFalse(result.manual_start_visible)
        self.assertIn("pause", result.next_action.lower())
        self.assertIn("pause", result.tray_text.lower())

    def test_valid_weekly_only_is_calm_but_unknown_and_missing_weekly_are_not(self):
        weekly_only = self.state(quota_state="ABSENT", quota_evidence="valid_weekly_only",
                                 usage_checked_at=self.NOW, weekly_used_percent=18,
                                 weekly_reset_at=int(self.NOW + 50000))
        result = operational_presentation(self.settings(), weekly_only, now=self.NOW)
        self.assertEqual("no_five_hour", result.kind)
        self.assertFalse(result.manual_start_visible)
        self.assertIn("isn't reporting a five-hour window", result.banner_detail)
        for state in (replace(weekly_only, quota_evidence="inconclusive"),
                      replace(weekly_only, quota_state="UNKNOWN"),
                      replace(weekly_only, weekly_used_percent=None)):
            self.assertNotEqual("no_five_hour",
                                operational_presentation(self.settings(), state, now=self.NOW).kind)

    def test_protection_failure_off_and_reconnecting_qualify_next_action(self):
        due = self.state(reset_at=int(self.NOW - 3600), quota_state="UNANCHORED",
                         weekly_used_percent=99, weekly_reset_at=int(self.NOW + 50000))
        protected = operational_presentation(self.settings(), due, now=self.NOW)
        self.assertEqual("weekly_protected", protected.kind)
        self.assertFalse(protected.manual_start_visible)
        self.assertIn("weekly", protected.next_action.lower())
        failed = operational_presentation(self.settings(), replace(due,
            status="Needs attention", compatibility_failure_category="authentication_unavailable"), now=self.NOW)
        self.assertEqual("needs_attention", failed.kind)
        self.assertNotIn("due now", failed.next_action.lower())
        reconnecting = operational_presentation(self.settings(), replace(due,
            status="Reconnecting", compatibility_failure_category="app_server_unavailable",
            compatibility_next_retry_at=self.NOW + 60), now=self.NOW)
        self.assertEqual("reconnecting", reconnecting.kind)
        self.assertIn("reconnect", reconnecting.tray_text.lower())
        off = operational_presentation(self.settings(automation_enabled=False), due, now=self.NOW)
        self.assertEqual("automation_off", off.kind)
        self.assertFalse(off.manual_start_visible)


class LateProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.provider = StaticProvider(ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"))
        self.controller = ApplicationController(
            [self.provider], AppStateStore(Path(directory.name) / "state.json"),
            error_history=SafeHistory(Path(directory.name) / "history.jsonl"))
        self.controller.start()
        self.controller.set_automation_enabled(True)
        self.window = MainWindow(self.controller, {"codex": self.provider}, FakeStartup())
        self.window.clock_timer.stop()
        self.window.automation_timer.stop()
        self.window.thread_pool = FakeThreadPool()
        self.addCleanup(self.window.close)
        self.notices = []
        self.window.notification_requested.connect(lambda *args: self.notices.append(args))

    def pending(self):
        before = len(self.window.thread_pool.workers)
        self.window._start_operation("codex", "probe", automatic=True)
        self.assertEqual(before + 1, len(self.window.thread_pool.workers))

    def success(self):
        return CompatibilityResult(True, "Waiting", "Compatible.", "runtime:1")

    def complete_probe(self, result=None, *, error=None):
        with patch.object(self.provider, "probe", return_value=result, side_effect=error):
            self.window.thread_pool.run_next()

    def test_automation_off_or_pause_discards_late_success(self):
        for stop in ("off", "pause"):
            with self.subTest(stop=stop):
                self.pending()
                def finish_after_stop():
                    if stop == "off":
                        self.controller.set_automation_enabled(False)
                    else:
                        self.controller.set_schedule_mode("daily")
                        self.controller.pause_until_tomorrow(now=time.time())
                    return self.success()

                with patch.object(self.provider, "probe", side_effect=finish_after_stop):
                    self.window.thread_pool.run_next()
                self.assertNotIn("codex", self.controller.settings.compatible_runtime_identities)
                self.assertEqual([], self.notices)
                if stop == "off":
                    self.controller.set_automation_enabled(True)

    def test_rollover_failure_cannot_be_cleared_by_cached_quota_on_poll_or_restart(self):
        now = time.time()
        ready = self.provider.state.with_reset(int(now - 120), verified_at=now - 240)
        self.provider.state = replace(ready, quota_state="ANCHORED", usage_checked_at=now - 240)
        self.controller.update_provider_state(self.provider.state)
        self.controller.apply_compatibility("codex", self.success(), now=now)
        self.controller.refresh_local_states()
        self.assertEqual("ROLLOVER", self.controller.decisions(now=now)["codex"].action)

        # An exception from the whole worker cannot prove it occurred before send.
        with patch.object(self.provider, "run_action", create=True, side_effect=TransportTimeoutError()):
            self.window._start_operation("codex", "rollover")
            self.window.thread_pool.run_next()
        self.window.evaluate_automation(now=now + 15)
        self.window.thread_pool.run_next()
        self.assertEqual([], self.window.thread_pool.workers)
        self.assertEqual("NONE", self.controller.decisions(now=now + 15)["codex"].action)

        restarted = ApplicationController([self.provider], self.controller.store)
        restarted.start()
        self.assertEqual("NONE", restarted.decisions(now=now + 60)["codex"].action)

    def test_rollover_pre_send_timeout_only_queues_a_delayed_read_only_probe(self):
        now = time.time()
        ready = self.provider.state.with_reset(int(now - 120), verified_at=now - 240)
        self.provider.state = replace(ready, quota_state="ANCHORED", usage_checked_at=now - 240)
        self.controller.update_provider_state(self.provider.state)
        self.controller.apply_compatibility("codex", self.success(), now=now)
        result = ProviderOperationResult(
            "PREFLIGHT_FAILED", self.provider.state, False,
            preflight_failure=CompatibilityResult(
                False, "Needs attention", "No request sent.", "runtime:1",
                failure_category="app_server_timeout", failure_stage="quota_read",
            ),
        )

        with patch.object(self.provider, "run_action", create=True, return_value=result):
            with patch("sentinel.desktop.time.time", return_value=now):
                self.window._start_operation("codex", "rollover")
                self.window.thread_pool.run_next()
        state = self.controller.states["codex"]
        self.assertEqual("pre_send", state.compatibility_failure_origin)
        self.assertEqual("quota_read", state.compatibility_failure_stage)
        self.assertEqual("WAIT", self.controller.decisions(now=now + 15)["codex"].action)
        restarted = ApplicationController([self.provider], self.controller.store)
        restarted.start()
        self.assertEqual("WAIT", restarted.decisions(now=now + 15)["codex"].action)
        self.assertEqual("PROBE", restarted.decisions(now=now + 60)["codex"].action)

        self.window.evaluate_automation(now=now + 60)
        self.window.thread_pool.run_next()
        self.assertEqual({"codex": "probe"}, self.window.active_operations)
        self.assertTrue(self.controller.set_automation_enabled(False))
        with patch.object(self.provider, "probe", return_value=self.success()) as probe:
            self.window.thread_pool.run_next()
        probe.assert_not_called()
        self.assertEqual([], self.window.thread_pool.workers)
        self.assertIsNone(self.controller.states["codex"].compatibility_next_retry_at)
        self.assertEqual("NONE", self.controller.decisions(now=now + 1000)["codex"].action)

    def test_later_opportunity_queues_only_a_probe_and_failure_does_not_restart_the_episode(self):
        now = time.time()
        ready = self.provider.state.with_reset(int(now - 120), verified_at=now - 240)
        self.provider.state = replace(ready, quota_state="ANCHORED")
        self.controller.update_provider_state(self.provider.state)
        failure = CompatibilityResult(
            False, "Needs attention", "No request sent.", "runtime:1",
            failure_category="rate_limits_unavailable", failure_stage="quota_read",
        )
        for instant in (now, now + 60, now + 180, now + 480, now + 1080, now + 1980):
            self.controller.apply_compatibility("codex", failure, now=instant,
                                                failure_origin="pre_send")
        later = now + 5 * 3600
        self.window._evaluate_verified_automation(now=later)
        self.assertEqual({"codex": "probe"}, self.window.active_operations)
        with patch("sentinel.desktop.time.time", return_value=later):
            self.complete_probe(failure)
        state = self.controller.states["codex"]
        self.assertEqual("Needs attention", state.status)
        self.assertIsNone(state.compatibility_next_retry_at)
        self.assertEqual(now, state.compatibility_started_at)
        self.window._evaluate_verified_automation(now=later + 15)
        self.assertEqual([], self.window.thread_pool.workers)
        self.assertEqual([], self.controller.error_history.trigger_attempts())

    def test_pause_cancels_pending_pre_send_recovery_across_restart(self):
        now = time.time()
        self.controller.set_schedule_mode("daily")
        self.controller.apply_compatibility(
            "codex", CompatibilityResult(
                False, "Needs attention", "No request sent.", "runtime:1",
                failure_category="app_server_timeout", failure_stage="quota_read",
            ), now=now, failure_origin="pre_send",
        )
        self.assertTrue(self.controller.pause_until_tomorrow(now=now + 1))
        restarted = ApplicationController([self.provider], self.controller.store)
        restarted.start()
        self.assertIsNone(restarted.states["codex"].compatibility_next_retry_at)
        self.assertEqual("WAIT", restarted.decisions(now=now + 60)["codex"].action)
        self.assertEqual("NONE", restarted.decisions(now=now + 172800)["codex"].action)

    def test_obsolete_identity_and_newer_compatibility_state_win(self):
        self.pending()
        current = self.controller.states["codex"]
        self.controller.update_provider_state(replace(current, runtime_identity="runtime:2"))
        self.complete_probe(self.success())
        self.assertEqual("runtime:2", self.controller.states["codex"].runtime_identity)
        self.assertNotIn("codex", self.controller.settings.compatible_runtime_identities)

    def test_provider_identity_change_during_probe_rejects_stale_success(self):
        self.pending()
        self.provider.state = replace(self.provider.state, runtime_identity="runtime:2")
        self.window.evaluate_automation(now=time.time())
        self.assertEqual("runtime:1", self.controller.states["codex"].runtime_identity)
        self.assertEqual(1, len(self.window.thread_pool.workers))
        self.complete_probe(self.success())
        self.assertEqual("runtime:2", self.controller.states["codex"].runtime_identity)
        self.assertNotIn("codex", self.controller.settings.compatible_runtime_identities)
        self.assertEqual([], self.notices)

    def test_provider_identity_change_during_probe_rejects_stale_failure(self):
        self.pending()
        self.provider.state = replace(self.provider.state, runtime_identity="runtime:2")
        self.window.evaluate_automation(now=time.time())
        self.assertEqual(1, len(self.window.thread_pool.workers))
        self.complete_probe(error=TransportTimeoutError())
        self.assertEqual("runtime:2", self.controller.states["codex"].runtime_identity)
        self.assertIsNone(self.controller.states["codex"].compatibility_incident_id)
        self.assertEqual([], self.notices)

    def test_technical_details_show_blocked_and_recovered_incident_after_restart(self):
        now = time.time()
        state = replace(self.controller.states["codex"], reset_at=int(now - 100),
                        last_verified_at=now - 200, weekly_used_percent=10,
                        weekly_reset_at=int(now + 80_000))
        self.controller.update_provider_state(state)
        failure = CompatibilityResult(False, "Needs attention", "Temporary failure.",
                                      "runtime:1", failure_category="app_server_timeout")
        self.controller.apply_compatibility("codex", failure, now=now)
        self.assertTrue(self.controller.record_blocked_opportunity("codex", now=now + 1))
        self.assertFalse(self.controller.record_blocked_opportunity("codex", now=now + 2))
        self.controller.apply_compatibility("codex", self.success(), now=now + 3)
        self.controller.start()
        self.window.show_page(1)
        self.window.refresh_clock(now=now + 4)
        detail = self.window.diagnostic_text.text()
        self.assertIn("app_server_timeout", detail)
        self.assertIn("Scheduled start blocked", detail)
        self.assertIn("Recovered", detail)
        self.assertEqual(1, sum(row["phase"] == "blocked_start" for row in
                                self.controller.error_history.recent_compatibility_events()))
        self.assertEqual([], self.controller.error_history.trigger_attempts())
        self.assertEqual(0, self.provider.probe_calls)

    def test_late_failure_cannot_override_newer_compatibility_success(self):
        self.pending()
        self.controller.apply_compatibility("codex", self.success(), explicit=True)
        self.complete_probe(CompatibilityResult(
            False, "Needs attention", "Late failure.", "runtime:1",
            failure_category="app_server_timeout"))
        self.assertEqual("runtime:1", self.controller.settings.compatible_runtime_identities["codex"])
        self.assertTrue(self.controller.states["codex"].automation_supported)

    def test_duplicate_scheduler_ticks_queue_one_probe(self):
        current = time.time()
        self.window.evaluate_automation(now=current)
        self.window.evaluate_automation(now=current + 1)
        self.assertEqual(1, len(self.window.thread_pool.workers))
        self.assertEqual({}, self.window.active_operations)
        self.window.thread_pool.run_next()
        self.assertEqual(1, len(self.window.thread_pool.workers))
        self.assertEqual("probe", self.window.active_operations["codex"])

    def test_blocked_and_terminal_notifications_each_emit_once_then_recovery_once(self):
        self.controller.apply_compatibility("codex", CompatibilityResult(
            False, "Needs attention", "Temporary failure.", "runtime:1",
            failure_category="app_server_timeout"), now=time.time())
        self.window._notify_compatibility("codex", "Blocked", "No start.", kind="blocked")
        self.window._notify_compatibility("codex", "Blocked", "No start.", kind="blocked")
        self.window._notify_compatibility("codex", "Action needed", "Check Codex.", kind="terminal")
        self.window._notify_compatibility("codex", "Action needed", "Check Codex.", kind="terminal")
        self.assertEqual(["Blocked", "Action needed"], [title for title, _ in self.notices])
        self.pending()
        self.complete_probe(self.success())
        self.assertEqual("Codex connection restored", self.notices[-1][0])
        self.assertEqual(3, len(self.notices))

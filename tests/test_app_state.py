import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from sentinel.app_state import (
    AppSettings,
    AppStateStore,
    ProviderViewState,
    automation_decision,
    format_countdown,
    preserve_verified_boundary,
)


TORONTO = ZoneInfo("America/Toronto")
WEEKLY_TIMES = (
    (4, 0),
    (4, 0),
    (4, 0),
    (4, 0),
    (4, 0),
    (5, 0),
    (5, 0),
)


class AppStateTests(unittest.TestCase):
    def test_missing_or_corrupt_settings_fail_safe_with_automation_off(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app-state.json"
            store = AppStateStore(path)
            self.assertFalse(store.load().automation_enabled)
            path.write_text("{broken", encoding="utf-8")
            self.assertFalse(store.load().automation_enabled)

    def test_non_utf8_state_bytes_fail_safe_without_trusting_cached_state(self):
        corrupt_payloads = {
            "single invalid byte": b"\xff",
            "utf16 bom": b"\xff\xfe{\x00}\x00",
            "truncated multibyte utf8": b'{"settings":{} }\xe2\x82',
            "invalid byte in json": b'{"settings":{"automation_enabled":true\xff}}',
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app-state.json"
            store = AppStateStore(path)
            for label, payload in corrupt_payloads.items():
                with self.subTest(label=label):
                    path.write_bytes(payload)
                    self.assertEqual(AppSettings(), store.load())
                    self.assertEqual({}, store.load_provider_cache())

    def test_safe_settings_and_provider_cache_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app-state.json"
            store = AppStateStore(path)
            settings = AppSettings(
                True,
                True,
                True,
                {"codex": "native:123"},
                schedule_mode="daily",
                daily_start_hour=6,
                daily_start_minute=30,
                weekly_start_times=WEEKLY_TIMES,
            )
            state = ProviderViewState(
                provider_id="codex",
                display_name="Codex",
                installed=True,
                automation_supported=True,
                status="Ready",
                detail="Window is ready.",
                runtime_identity="native:123",
                reset_at=2_000_000_000,
                last_verified_at=1_999_990_000,
                last_action="Verified window",
                used_percent=4,
                usage_checked_at=1_999_990_000,
                outcome_category="RECOVERABLE",
                recovery_signature="NOT_ELIGIBLE|UNKNOWN|2000000000|4||",
                recovery_attempts=2,
                recovery_not_before=1_999_990_120,
            )
            store.save(settings, {"codex": state})
            loaded = store.load()
            self.assertEqual(settings, loaded)
            self.assertEqual(state, store.load_provider_cache()["codex"])
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("prompt", json.dumps(raw).lower())
            self.assertNotIn("token", json.dumps(raw).lower())

    def test_old_daily_settings_load_without_initializing_weekly_routine(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app-state.json"
            path.write_text(
                json.dumps(
                    {
                        "settings": {
                            "automation_enabled": True,
                            "schedule_mode": "daily",
                            "daily_start_hour": 6,
                            "daily_start_minute": 45,
                        }
                    }
                ),
                encoding="utf-8",
            )

            settings = AppStateStore(path).load()

            self.assertEqual("daily", settings.schedule_mode)
            self.assertEqual((6, 45), (
                settings.daily_start_hour,
                settings.daily_start_minute,
            ))
            self.assertIsNone(settings.weekly_start_times)

    def test_partial_weekly_settings_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app-state.json"
            path.write_text(
                json.dumps(
                    {
                        "settings": {
                            "automation_enabled": True,
                            "schedule_mode": "weekly",
                            "weekly_start_times": [[4, 0]],
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = AppStateStore(path).load()
            state = ProviderViewState.waiting(
                "codex", "Codex", installed=True, runtime_identity="native:same"
            ).with_reset(
                int(datetime(2026, 8, 30, 22, 0, tzinfo=TORONTO).timestamp()),
                verified_at=100,
            )

            decision = automation_decision(
                settings.automation_enabled,
                state,
                now=datetime(2026, 8, 31, 4, 0, tzinfo=TORONTO).timestamp(),
                compatible_runtime_identity="native:same",
                schedule_mode=settings.schedule_mode,
                weekly_times=settings.weekly_start_times,
                timezone=TORONTO,
            )

            self.assertIsNone(settings.weekly_start_times)
            self.assertEqual("NONE", decision.action)

    def test_invalid_schedule_settings_fall_back_to_safe_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app-state.json"
            path.write_text(
                json.dumps(
                    {
                        "settings": {
                            "automation_enabled": True,
                            "schedule_mode": "surprise",
                            "daily_start_hour": 99,
                            "daily_start_minute": True,
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = AppStateStore(path).load()
            self.assertEqual("continuous", settings.schedule_mode)
            self.assertEqual(4, settings.daily_start_hour)
            self.assertEqual(0, settings.daily_start_minute)

    def test_countdown_is_derived_locally_from_cached_reset(self):
        self.assertEqual("1h 01m", format_countdown(10_000, 6_340))
        self.assertEqual("Reset reached", format_countdown(10_000, 10_001))
        self.assertEqual("Not verified yet", format_countdown(None, 10_001))

    def test_automation_off_never_requests_provider_work(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True)
        self.assertEqual("NONE", automation_decision(False, state, now=100).action)

    def test_changed_runtime_runs_probe_only_when_automation_is_enabled(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:new"
        )
        self.assertEqual(
            "PROBE",
            automation_decision(
                True,
                state,
                now=100,
                compatible_runtime_identity="native:old",
            ).action,
        )

    def test_verified_future_reset_waits_without_provider_traffic(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(1_000, verified_at=10)
        decision = automation_decision(
            True,
            state,
            now=900,
            compatible_runtime_identity="native:same",
        )
        self.assertEqual("WAIT", decision.action)

    def test_missed_boundary_after_sleep_is_evaluated_as_rollover(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(1_000, verified_at=900)

        decision = automation_decision(
            True,
            state,
            now=1_600,
            compatible_runtime_identity="native:same",
        )

        self.assertEqual("ROLLOVER", decision.action)

    def test_daily_mode_waits_when_reset_expired_before_selected_time(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        timezone = ZoneInfo("America/Toronto")
        reset = datetime(2026, 8, 31, 3, 32, tzinfo=timezone).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        decision = automation_decision(
            True, state,
            now=datetime(2026, 8, 31, 3, 50, tzinfo=timezone).timestamp(),
            compatible_runtime_identity="native:same",
            schedule_mode="daily", daily_hour=4, daily_minute=0,
            timezone=timezone,
        )

        self.assertEqual("WAIT", decision.action)

    def test_daily_mode_catches_up_once_after_sleeping_past_due_time(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        timezone = ZoneInfo("America/Toronto")
        reset = datetime(2026, 8, 31, 3, 32, tzinfo=timezone).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        decision = automation_decision(
            True, state,
            now=datetime(2026, 8, 31, 7, 0, tzinfo=timezone).timestamp(),
            compatible_runtime_identity="native:same",
            schedule_mode="daily", daily_hour=4, daily_minute=0,
            timezone=timezone,
        )

        self.assertEqual("ROLLOVER", decision.action)

    def test_daily_mode_does_not_start_after_active_window_missed_time(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        timezone = ZoneInfo("America/Toronto")
        reset = datetime(2026, 8, 31, 5, 0, tzinfo=timezone).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        decision = automation_decision(
            True, state,
            now=datetime(2026, 8, 31, 7, 0, tzinfo=timezone).timestamp(),
            compatible_runtime_identity="native:same",
            schedule_mode="daily", daily_hour=4, daily_minute=0,
            timezone=timezone,
        )

        self.assertEqual("WAIT", decision.action)

    def test_switching_daily_to_continuous_makes_an_expired_boundary_due(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        timezone = ZoneInfo("America/Toronto")
        reset = datetime(2026, 8, 31, 3, 32, tzinfo=timezone).timestamp()
        now = datetime(2026, 8, 31, 3, 40, tzinfo=timezone).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        daily = automation_decision(
            True,
            state,
            now=now,
            compatible_runtime_identity="native:same",
            schedule_mode="daily",
            daily_hour=4,
            daily_minute=0,
            timezone=timezone,
        )
        continuous = automation_decision(
            True,
            state,
            now=now,
            compatible_runtime_identity="native:same",
            schedule_mode="continuous",
        )

        self.assertEqual("WAIT", daily.action)
        self.assertEqual("ROLLOVER", continuous.action)

    def test_automation_off_then_on_recovers_one_missed_boundary(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(1_000, verified_at=900)

        off = automation_decision(
            False,
            state,
            now=1_100,
            compatible_runtime_identity="native:same",
        )
        on = automation_decision(
            True,
            state,
            now=1_100,
            compatible_runtime_identity="native:same",
        )

        self.assertEqual("NONE", off.action)
        self.assertEqual("ROLLOVER", on.action)

    def test_needs_attention_state_never_retries_automatically(self):
        state = ProviderViewState(
            provider_id="codex",
            display_name="Codex",
            installed=True,
            automation_supported=True,
            status="Needs attention",
            detail="The request outcome was ambiguous.",
            runtime_identity="native:same",
            reset_at=1_000,
        )
        decision = automation_decision(
            True,
            state,
            now=1_100,
            compatible_runtime_identity="native:same",
        )

        self.assertEqual("NONE", decision.action)

    def test_expired_exhausted_window_is_rechecked_after_reset_buffer(self):
        state = ProviderViewState(
            provider_id="codex",
            display_name="Codex",
            installed=True,
            automation_supported=True,
            status="Waiting",
            detail="Codex reports that the five-hour window is exhausted.",
            runtime_identity="native:same",
            reset_at=1_000,
            quota_state="EXHAUSTED",
        )

        before = automation_decision(
            True,
            state,
            now=1_059,
            compatible_runtime_identity="native:same",
        )
        after = automation_decision(
            True,
            state,
            now=1_060,
            compatible_runtime_identity="native:same",
        )

        self.assertEqual("WAIT", before.action)
        self.assertEqual("ROLLOVER", after.action)

    def test_daily_mode_fails_closed_on_an_unusable_cached_reset_timestamp(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(10**20, verified_at=100)

        decision = automation_decision(
            True,
            state,
            now=200,
            compatible_runtime_identity="native:same",
            schedule_mode="daily",
            daily_hour=4,
            daily_minute=0,
        )

        self.assertEqual("NONE", decision.action)

    def test_weekly_mode_waits_during_protected_overnight_period(self):
        reset = datetime(2026, 8, 30, 22, 0, tzinfo=TORONTO).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        decision = automation_decision(
            True,
            state,
            now=datetime(2026, 8, 31, 3, 0, tzinfo=TORONTO).timestamp(),
            compatible_runtime_identity="native:same",
            schedule_mode="weekly",
            weekly_times=WEEKLY_TIMES,
            timezone=TORONTO,
        )

        self.assertEqual("WAIT", decision.action)
        self.assertIn("overnight", decision.reason.lower())

    def test_weekly_mode_rolls_during_daytime(self):
        reset = datetime(2026, 8, 31, 9, 0, tzinfo=TORONTO).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        decision = automation_decision(
            True,
            state,
            now=reset + 60,
            compatible_runtime_identity="native:same",
            schedule_mode="weekly",
            weekly_times=WEEKLY_TIMES,
            timezone=TORONTO,
        )

        self.assertEqual("ROLLOVER", decision.action)
        self.assertIn("daytime", decision.reason.lower())

    def test_weekly_active_window_crossing_start_does_not_trigger(self):
        reset = datetime(2026, 8, 31, 8, 0, tzinfo=TORONTO).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        decision = automation_decision(
            True,
            state,
            now=datetime(2026, 8, 31, 4, 0, tzinfo=TORONTO).timestamp(),
            compatible_runtime_identity="native:same",
            schedule_mode="weekly",
            weekly_times=WEEKLY_TIMES,
            timezone=TORONTO,
        )

        self.assertEqual("WAIT", decision.action)

    def test_weekly_sleep_after_scheduled_start_catches_up(self):
        reset = datetime(2026, 8, 31, 2, 0, tzinfo=TORONTO).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="native:same"
        ).with_reset(int(reset), verified_at=reset - 100)

        decision = automation_decision(
            True,
            state,
            now=datetime(2026, 8, 31, 7, 0, tzinfo=TORONTO).timestamp(),
            compatible_runtime_identity="native:same",
            schedule_mode="weekly",
            weekly_times=WEEKLY_TIMES,
            timezone=TORONTO,
        )

        self.assertEqual("ROLLOVER", decision.action)
        self.assertIn("scheduled", decision.reason.lower())



class AgySingleSampleCacheMigrationTests(unittest.TestCase):
    def test_old_single_sample_active_cache_does_not_mask_unanchored_evidence(self):
        previous = ProviderViewState(
            "agy",
            "Antigravity Gemini",
            True,
            True,
            "Ready",
            "Gemini Models has an active five-hour window.",
            runtime_identity="agy:1.5.27:test",
            reset_at=19_000,
            last_verified_at=1_000,
            usage_checked_at=1_000,
            quota_state="ACTIVE",
        )
        observed = ProviderViewState(
            "agy",
            "Antigravity Gemini",
            True,
            True,
            "Waiting",
            "Gemini Models is waiting for its first five-hour window.",
            runtime_identity="agy:1.5.27:test",
            reset_at=19_000,
            usage_checked_at=1_030,
            quota_state="UNANCHORED",
        )

        result = preserve_verified_boundary(previous, observed)

        self.assertEqual("UNANCHORED", result.quota_state)
        self.assertIsNone(result.last_verified_at)


class AgyScheduledFirstStartDecisionTests(unittest.TestCase):
    TARGET = datetime(2026, 12, 10, 4, 0, tzinfo=TORONTO).timestamp()

    def state(self, *, checked_at: float, reset_at: float | None) -> ProviderViewState:
        return ProviderViewState(
            "agy",
            "Antigravity Gemini",
            True,
            True,
            "Waiting",
            "Gemini Models is waiting for its first five-hour window.",
            runtime_identity="agy:1.5.27:test",
            reset_at=int(reset_at) if reset_at is not None else None,
            usage_checked_at=checked_at,
            quota_state="UNANCHORED" if reset_at is not None else "NOT_STARTED",
        )

    def decide(self, state: ProviderViewState, *, now: float):
        return automation_decision(
            True,
            state,
            now=now,
            compatible_runtime_identity="agy:1.5.27:test",
            checked_runtime_identity="agy:1.5.27:test",
            schedule_mode="weekly",
            weekly_times=WEEKLY_TIMES,
            timezone=TORONTO,
        )

    def test_sliding_five_hour_placeholder_is_not_an_active_window(self):
        checked_at = self.TARGET - 4 * 60
        state = self.state(checked_at=checked_at, reset_at=checked_at + 5 * 60 * 60)

        decision = self.decide(state, now=self.TARGET)

        self.assertEqual("BOOTSTRAP", decision.action)
        self.assertIn("scheduled Antigravity first start", decision.reason)

    def test_missing_five_hour_bucket_can_use_the_same_scheduled_start(self):
        state = self.state(checked_at=self.TARGET - 4 * 60, reset_at=None)

        decision = self.decide(state, now=self.TARGET)

        self.assertEqual("BOOTSTRAP", decision.action)

    def test_stale_evidence_refreshes_only_near_the_scheduled_start(self):
        checked_at = self.TARGET - 3 * 60 * 60
        state = self.state(checked_at=checked_at, reset_at=checked_at + 5 * 60 * 60)

        far = self.decide(state, now=self.TARGET - 20 * 60)
        near = self.decide(state, now=self.TARGET - 10 * 60)

        self.assertEqual("WAIT", far.action)
        self.assertEqual("PROBE", near.action)

    def test_stale_evidence_forces_read_only_probe_not_a_late_request(self):
        checked_at = self.TARGET - 4 * 60
        state = self.state(checked_at=checked_at, reset_at=checked_at + 5 * 60 * 60)

        decision = self.decide(state, now=self.TARGET + 20 * 60)

        self.assertEqual("PROBE", decision.action)

    def test_fresh_observation_after_the_target_waits_without_catch_up(self):
        checked_at = self.TARGET + 10 * 60
        state = self.state(checked_at=checked_at, reset_at=checked_at + 5 * 60 * 60)

        decision = self.decide(state, now=checked_at + 90)

        self.assertEqual("WAIT", decision.action)
        self.assertNotEqual("BOOTSTRAP", decision.action)


if __name__ == "__main__":
    unittest.main()

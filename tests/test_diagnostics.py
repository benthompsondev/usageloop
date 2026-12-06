"""The Settings health surface has to be readable and honest without Qt running."""

from pathlib import Path
import unittest

from sentinel.app_state import AppSettings, ProviderViewState
from sentinel.host import is_windows, platform_label
from sentinel.diagnostics import (
    build_health_rows,
    local_state_health,
    overall_summary,
    provider_health,
    startup_health,
    technical_summary,
)


NOW = 1_788_100_000.0


def state(**overrides):
    base = dict(
        provider_id="codex",
        display_name="Codex",
        installed=True,
        automation_supported=True,
        status="Waiting",
        detail="Detected.",
    )
    base.update(overrides)
    return ProviderViewState(**base)


class ProviderHealthTests(unittest.TestCase):
    def health(self, provider_state, *, automation=True, compatible=None):
        return provider_health(
            provider_state,
            automation_enabled=automation,
            compatible_identity=compatible,
            now=NOW,
        )

    def test_missing_provider_is_neutral_not_an_error(self):
        row = self.health(state(installed=False))
        self.assertEqual("Not found", row.status)
        self.assertEqual("neutral", row.tone)
        self.assertIn("skipped", row.detail)
        # Missing Codex is the one failure a user can act on, so the row says
        # where UsageLoop looked rather than only that it looked.
        expected = "not installed" if is_windows() else "$CODEX_HOME"
        self.assertIn(expected, row.detail)

    def test_needs_attention_is_an_error_and_says_nothing_was_retried(self):
        row = self.health(state(status="Needs attention"))
        self.assertEqual("Needs attention", row.status)
        self.assertEqual("error", row.tone)
        self.assertIn("retried", row.detail)

    def test_unsupported_automation_reads_as_paused(self):
        row = self.health(state(automation_supported=False))
        self.assertEqual("Paused", row.status)
        self.assertEqual("warning", row.tone)

    def test_open_window_reads_as_ready(self):
        row = self.health(state(reset_at=int(NOW + 9000), last_verified_at=NOW - 60))
        self.assertEqual("Ready", row.status)
        self.assertEqual("success", row.tone)

    def test_old_verification_keeps_a_fixed_countdown_ready(self):
        row = self.health(
            state(
                reset_at=int(NOW + 9000),
                last_verified_at=NOW - 7 * 3600,
            )
        )
        self.assertEqual("Ready", row.status)
        self.assertEqual("success", row.tone)

    def test_automation_off_reads_as_detected_and_points_at_the_switch(self):
        row = self.health(state(), automation=False)
        self.assertEqual("Detected", row.status)
        self.assertIn("main switch", row.detail)

    def test_checking_state_is_reported_while_a_check_runs(self):
        row = self.health(state(status="Starting"))
        self.assertEqual("Checking", row.status)
        self.assertEqual("info", row.tone)

    def test_compatible_runtime_waiting_is_informational(self):
        row = self.health(
            state(runtime_identity="id-1", usage_checked_at=NOW), compatible="id-1"
        )
        self.assertEqual("Waiting", row.status)
        self.assertEqual("info", row.tone)

    def test_compatible_provider_without_a_quota_read_is_not_claimed_as_waiting(self):
        row = self.health(state(runtime_identity="id-1"), compatible="id-1")
        self.assertEqual("Not checked", row.status)
        self.assertEqual("info", row.tone)
        self.assertIn("No five-hour window reading", row.detail)

    def test_no_row_leaks_raw_internal_wording(self):
        for provider_state in (
            state(),
            state(installed=False),
            state(status="Needs attention"),
            state(automation_supported=False),
            state(status="Starting"),
        ):
            row = self.health(provider_state)
            for banned in ("runtime_identity", "None", "app-server", "idempotency"):
                self.assertNotIn(banned, row.detail)


class LocalStateHealthTests(unittest.TestCase):
    def test_write_failure_is_reported_from_in_memory_state(self):
        row = local_state_health(
            state_file_exists=True,
            newest_observation_at=NOW,
            now=NOW,
            persistence_error=True,
        )

        self.assertEqual("Needs attention", row.status)
        self.assertEqual("error", row.tone)
        self.assertIn("could not be saved", row.detail)
    def test_first_run_is_not_a_problem(self):
        row = local_state_health(
            state_file_exists=False, newest_observation_at=None, now=NOW
        )
        self.assertEqual("Not saved yet", row.status)
        self.assertEqual("neutral", row.tone)

    def test_recent_reading_is_healthy(self):
        row = local_state_health(
            state_file_exists=True, newest_observation_at=NOW - 60, now=NOW
        )
        self.assertEqual("Healthy", row.status)
        self.assertEqual("success", row.tone)

    def test_old_reading_is_healthy_when_saved_state_is_readable(self):
        row = local_state_health(
            state_file_exists=True,
            newest_observation_at=NOW - 7 * 3600,
            now=NOW,
        )
        self.assertEqual("Healthy", row.status)
        self.assertEqual("success", row.tone)

    def test_saved_but_no_readings_is_still_healthy(self):
        row = local_state_health(
            state_file_exists=True, newest_observation_at=None, now=NOW
        )
        self.assertEqual("Healthy", row.status)


class StartupHealthTests(unittest.TestCase):
    def test_enabled_and_disabled_both_read_plainly(self):
        self.assertEqual("Enabled", startup_health(True).status)
        self.assertEqual("Disabled", startup_health(False).status)
        self.assertEqual("neutral", startup_health(False).tone)


class SummaryTests(unittest.TestCase):
    def rows(self, **overrides):
        settings = AppSettings(automation_enabled=overrides.pop("automation", False))
        states = overrides.pop("states", {"codex": state()})
        return build_health_rows(
            states,
            settings,
            startup_enabled=overrides.pop("startup", False),
            state_file_exists=overrides.pop("state_file", True),
            now=NOW,
        )

    def test_every_expected_row_is_present(self):
        rows = self.rows(states={"codex": state()})
        labels = [row.label for row in rows]
        self.assertEqual(
            [
                "Codex installed",
                "5-hour window",
                "Weekly allowance",
                "Automation",
                "Local state",
                f"{platform_label()} startup",
            ],
            labels,
        )

    def test_overall_reports_attention_when_any_row_is_an_error(self):
        rows = self.rows(states={"codex": state(status="Needs attention")})
        self.assertEqual("error", overall_summary(rows).tone)

    def test_overall_does_not_warn_for_an_old_fixed_clock(self):
        rows = self.rows(
            states={
                "codex": state(
                    reset_at=int(NOW + 9000),
                    last_verified_at=NOW - 7 * 3600,
                )
            }
        )
        self.assertEqual("info", overall_summary(rows).tone)

    def test_all_good_requires_automation_on_and_a_ready_provider(self):
        rows = self.rows(
            automation=True,
            states={"codex": state(status="Ready", reset_at=int(NOW + 9000), last_verified_at=NOW, weekly_used_percent=10)},
        )
        summary = overall_summary(rows, automation_enabled=True)
        self.assertEqual("All good", summary.status)
        self.assertEqual("success", summary.tone)

    def test_installed_but_switched_off_reports_setup_ok_not_all_good(self):
        """Claiming success before anything is verified is how trust is lost."""
        rows = self.rows(states={"codex": state(reset_at=int(NOW + 9000), last_verified_at=NOW)})
        summary = overall_summary(rows, automation_enabled=False)
        self.assertEqual("Setup OK", summary.status)
        self.assertEqual("info", summary.tone)
        self.assertIn("installed correctly", summary.detail)

    def test_automation_on_with_nothing_verified_is_still_only_setup_ok(self):
        rows = self.rows(automation=True, states={"codex": state()})
        summary = overall_summary(rows, automation_enabled=True)
        self.assertEqual("Setup OK", summary.status)

    def test_automation_row_states_the_off_guarantee(self):
        rows = self.rows(automation=False)
        automation = next(row for row in rows if row.label == "Automation")
        self.assertEqual("Off", automation.status)
        self.assertIn("No Codex request is sent", automation.detail)


class TechnicalSummaryTests(unittest.TestCase):
    def test_summary_keeps_window_evidence_separate_from_start_outcome(self):
        text = technical_summary({"codex": state(
            quota_state="ANCHORED", last_action="ANCHOR_NOT_VERIFIED",
        )}, AppSettings())
        self.assertIn("Quota state: ANCHORED", text)
        self.assertIn("Last start outcome: ANCHOR_NOT_VERIFIED", text)

    def test_summary_distinguishes_failed_compatibility_and_pre_send_recovery(self):
        for origin, status in [(None, "Compatibility check failed"),
                               ("pre_send", "Start check failed before send")]:
            with self.subTest(origin=origin):
                text = technical_summary({"codex": state(
                    automation_supported=False, compatibility_failure_origin=origin,
                    compatibility_failure_category="app_server_timeout",
                    compatibility_failure_stage="quota_read",
                    compatibility_next_retry_at=NOW + 60,
                )}, AppSettings(automation_enabled=True), now=NOW)
                self.assertIn(f"Check status: {status} (quota read; app_server_timeout)", text)
                self.assertIn("No start request sent.", text)
                self.assertIn("Next safe action: Wait for the read-only recheck", text)

    def test_summary_keeps_unconfirmed_attempt_separate_from_fresh_quota(self):
        text = technical_summary({"codex": state(
            quota_state="ANCHORED", last_action="VERIFICATION_UNAVAILABLE",
            usage_checked_at=NOW - 60, reset_at=int(NOW + 120),
        )}, AppSettings(automation_enabled=True), now=NOW)
        self.assertIn("Start unconfirmed; this attempt will not be retried.", text)
        self.assertIn("local (snapshot)", text)
        self.assertIn("Next safe action: Review Recent starts.", text)

    def test_summary_explains_missing_stale_and_inconclusive_readings(self):
        for provider, expected in [
            (state(), "not checked"),
            (state(usage_checked_at=NOW - 60, reset_at=int(NOW - 1)), "stale"),
            (state(usage_checked_at=NOW - 60, quota_state="UNKNOWN"), "inconclusive"),
        ]:
            with self.subTest(reading=expected):
                text = technical_summary({"codex": provider}, AppSettings(), now=NOW)
                self.assertIn("Last quota reading: ", text)
                self.assertIn(expected, text)
                self.assertIn("Next safe action: Use Sync schedule", text)

    def test_failure_summary_never_echoes_raw_stage_category_or_runtime_identity(self):
        text = technical_summary({"codex": state(
            automation_supported=False,
            compatibility_failure_origin="unknown_start",
            compatibility_failure_category="private_account",
            compatibility_failure_stage="C:/private/auth.json",
            runtime_identity="secret@example.test",
        )}, AppSettings(), now=NOW)
        self.assertIn("Start unconfirmed; send status unknown (unknown)", text)
        self.assertIn("This attempt will not be retried.", text)
        for private_text in ("private_account", "auth.json", "secret@example.test"):
            self.assertNotIn(private_text, text)

    def test_summary_reports_sanitized_persistence_failure(self):
        text = technical_summary(
            {"codex": state()},
            AppSettings(),
            persistence_error=True,
        )

        self.assertIn("Local state: Needs attention", text)
        self.assertNotIn(str(Path.home()), text)
    def summary(self, **kwargs):
        return technical_summary(
            {"codex": state(runtime_version="0.96.0", runtime_identity="id-1")},
            AppSettings(**kwargs),
        )

    def test_summary_keeps_the_troubleshooting_detail(self):
        text = self.summary()
        for expected in ("Codex", "Installed: yes", "Version: 0.96.0", "Raw state:", "Automation"):
            self.assertIn(expected, text)

    def test_summary_names_the_product_and_version(self):
        self.assertIn("UsageLoop", self.summary().splitlines()[0])

    def test_summary_names_canonical_local_data_without_expanding_the_user_path(self):
        # The summary is pasted into public bug reports, so the location is
        # named symbolically on both hosts and the real home path never leaks.
        text = self.summary()
        expected = (
            r"Local data: %LOCALAPPDATA%\UsageLoop"
            if is_windows()
            else "Local data: ${XDG_STATE_HOME:-~/.local/state}/usageloop"
        )
        self.assertIn(expected, text)
        self.assertNotIn(str(Path.home()), text)

    def test_summary_names_the_host_it_was_captured_on(self):
        self.assertIn(platform_label(), self.summary().splitlines()[0])

    def test_summary_names_where_codex_is_looked_for(self):
        # The first question on a "Codex not found" report is where it looked.
        text = self.summary()
        expected = "registered Codex MSIX" if is_windows() else "installed Linux Codex runtimes"
        self.assertIn(f"Discovery: ", text)
        self.assertIn("explicit override", text)
        self.assertIn(expected, text)
        self.assertNotIn(str(Path.home()), text)

    def test_summary_reports_confirmed_compatibility(self):
        text = technical_summary(
            {"codex": state(runtime_identity="id-1")},
            AppSettings(compatible_runtime_identities={"codex": "id-1"}),
        )
        self.assertIn("Compatibility: passed", text)

    def test_summary_carries_nothing_private(self):
        """The summary is meant to be pasted into a bug report.

        "prompt-free" is allowed because it describes the mechanism; what must
        never appear is an actual secret, path to one, or account identity.
        """
        text = self.summary().lower()
        for banned in ("auth.json", "@", "bearer", "sk-ant", "password", "credential"):
            self.assertNotIn(banned, text)

    def test_compatibility_history_formats_only_safe_fields(self):
        text = technical_summary(
            {"codex": state()}, AppSettings(),
            compatibility_events=[{
                "event": "compatibility_blocked_start", "phase": "blocked_start",
                "occurred_at": 1_800_000_000, "opportunity_at": 1_800_000_000,
                "category": "app_server_timeout",
                "raw_error": "Bearer secret in C:/private/auth.json",
            }],
        )
        self.assertIn("Scheduled start blocked (app_server_timeout)", text)
        self.assertNotIn("Bearer secret", text)
        self.assertNotIn("auth.json", text)
        self.assertNotIn("prompt:", text)

    def test_summary_explains_codex_mechanism_for_troubleshooting(self):
        text = self.summary()
        self.assertIn("Codex support", text)
        self.assertIn("account/rateLimits/read", text)
        self.assertIn("thread/start + turn/start", text)
        self.assertNotIn("Claude", text)


if __name__ == "__main__":
    unittest.main()

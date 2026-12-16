import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo

from PySide6.QtCore import QTime, Qt
from PySide6.QtGui import QAccessible, QColor, QDesktopServices, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QAbstractSpinBox,
    QComboBox,
    QDateTimeEdit,
    QLabel,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyleOptionSpinBox,
)

from sentinel.app_controller import ApplicationController
from sentinel.app_state import AppStateStore, ProviderViewState
from sentinel.desktop import (
    DesktopShell,
    MainWindow,
    present_provider_state,
    tray_tooltip_text,
)
from sentinel.diagnostics import ConnectionStatus
from sentinel.provider_runtime import CHAIN_RESULT_OUTCOMES, ProviderOperationResult
from sentinel.host import is_windows, platform_label
from sentinel.product import PRODUCT
from sentinel.providers import CompatibilityResult
from sentinel.monitoring import BankedReset, MonitoringSettings, MonitoringSnapshot, normalize_activity
from sentinel.quota import QuotaSnapshot, QuotaWindow
from sentinel.protocol import AuthenticationUnavailableError
from sentinel.transport import TransportTimeoutError
from sentinel.ui_components import (
    CHAIN_OUTCOME_COPY,
    _automatic_action_copy,
    daily_schedule_example,
    weekly_schedule_preview_details,
    weekly_schedule_preview,
)
from sentinel.ui_theme import TOKENS
from sentinel.updates import (
    ReleaseAsset,
    ReleaseInfo,
    UpdateCheckResult,
    UpdateError,
    VerifiedInstaller,
)


class FakeProvider:
    def __init__(self, state):
        self.provider_id = state.provider_id
        self.state = state
        self.probe_calls = 0
        self.action_calls = 0
        self.sync_calls = 0
        self.snapshot_reads = []
        self.activity_reads = []
        self.connection_reads = []
        self.connection_result = ConnectionStatus.CONNECTED

    def detect(self):
        return self.state

    def probe(self):
        self.probe_calls += 1

    def run_action(self, mode, *, current_state=None):
        self.action_calls += 1

    def read_usage_snapshot(self, runtime_identity):
        self.snapshot_reads.append(runtime_identity)
        return MonitoringSnapshot(QuotaSnapshot(
            500, (QuotaWindow("codex", "primary", 22, 300, 18_000, None),
                  QuotaWindow("codex", "secondary", 15, 10080, 900_000, None)),
            reset_credit_count=2,
        ))

    def read_token_activity(self, runtime_identity):
        self.activity_reads.append(runtime_identity)
        return normalize_activity({"summary": {"lifetimeTokens": 100}, "dailyUsageBuckets": [
            {"startDate": "1969-12-29", "tokens": 12},
            {"startDate": "1969-12-31", "tokens": 0},
            {"startDate": "1970-01-01", "tokens": 24},
        ]}, 500)

    def check_connection(self, runtime_identity):
        self.connection_reads.append(runtime_identity)
        return self.connection_result

    def sync_usage(self, *, current_state=None):
        self.sync_calls += 1
        synced = ProviderViewState(
            "codex", "Codex", True, True, "Ready", "Synced.",
            runtime_identity="runtime:1", reset_at=18_000,
            last_verified_at=130, used_percent=12, usage_checked_at=130,
            weekly_used_percent=20, weekly_reset_at=900_000,
        )
        return ProviderOperationResult("SYNC_UPDATED", synced, False)


class FakeThreadPool:
    def __init__(self):
        self.workers = []

    def start(self, worker):
        self.workers.append(worker)

    def run_next(self):
        self.workers.pop(0).run()
        QApplication.instance().processEvents()


class FakeStartup:
    def __init__(self):
        self.enabled = False

    def is_enabled(self):
        return self.enabled

    def set_enabled(self, enabled):
        self.enabled = enabled


class FakeInstallerUpdater:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.launches = []

    def launch_installer(self, installer):
        self.launches.append(installer)
        if self.fail:
            raise UpdateError("Windows refused the installer.")


class DesktopTests(unittest.TestCase):
    def test_dashboard_toggle_persists_on_and_off_and_updates_settings(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(2_000_000_000, verified_at=100)
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()

        window.dashboard_automation_toggle.setChecked(True)

        self.assertTrue(window.controller.settings.automation_enabled)
        self.assertTrue(window.automation_toggle.isChecked())
        self.assertTrue(window.dashboard_automation_toggle.isChecked())
        self.assertNotIn(
            "No automatic requests", window.schedule_card.next_label.text()
        )
        restarted = window.controller.store.load()
        self.assertTrue(restarted.automation_enabled)

        window.dashboard_automation_toggle.setChecked(False)

        self.assertFalse(window.controller.settings.automation_enabled)
        self.assertFalse(window.automation_toggle.isChecked())
        self.assertFalse(window.dashboard_automation_toggle.isChecked())
        self.assertFalse(window.controller.store.load().automation_enabled)
        self.assertEqual(0, provider.action_calls)

    def test_settings_toggle_updates_dashboard_toggle(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )

        window.automation_toggle.setChecked(True)
        self.assertTrue(window.dashboard_automation_toggle.isChecked())

        window.automation_toggle.setChecked(False)
        self.assertFalse(window.dashboard_automation_toggle.isChecked())

    def test_dashboard_toggle_preserves_daily_and_continuous_schedule_modes(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(2_000_000_000, verified_at=100)
        for mode in ("daily", "continuous"):
            with self.subTest(mode=mode):
                window, _provider = self.make_window(state)
                window.thread_pool = FakeThreadPool()
                window.controller.set_schedule_mode(mode)
                window.refresh_clock(now=1_000)

                window.dashboard_automation_toggle.setChecked(True)

                self.assertEqual(mode, window.controller.settings.schedule_mode)
                self.assertEqual(mode, window.controller.store.load().schedule_mode)
                window.close()

    def test_failed_dashboard_save_rolls_both_toggles_back_and_pauses(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        window.thread_pool = FakeThreadPool()

        with patch.object(
            window.controller.store,
            "save",
            side_effect=RuntimeError("unexpected state backend failure"),
        ), patch.object(QMessageBox, "warning") as warning:
            window.dashboard_automation_toggle.setChecked(True)

        self.assertFalse(window.controller.settings.automation_enabled)
        self.assertFalse(window.dashboard_automation_toggle.isChecked())
        self.assertFalse(window.automation_toggle.isChecked())
        self.assertEqual("state_write_failed", window.controller.persistence_error)
        self.assertEqual("WAIT", window.controller.decisions(now=100)["codex"].action)
        self.assertEqual([], window.thread_pool.workers)
        self.assertEqual(0, provider.action_calls)
        warning.assert_called_once()

    def test_overall_status_glyph_is_compact_noninteractive_and_stateful(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True)
        window, _provider = self.make_window(state)

        self.assertIsInstance(window.overall_icon, QLabel)
        self.assertLessEqual(window.overall_icon.width(), 32)
        self.assertLessEqual(window.overall_icon.height(), 32)
        self.assertEqual(Qt.FocusPolicy.NoFocus, window.overall_icon.focusPolicy())
        self.assertEqual("info", window.overall_icon.property("tone"))
        self.assertEqual("○", window.overall_icon.text())

        window.controller.update_provider_state(
            state.with_reset(20_000, verified_at=100)
        )
        window.controller.set_automation_enabled(True)
        window.refresh_clock(now=1_000)
        self.assertEqual("success", window.overall_icon.property("tone"))
        self.assertEqual("✓", window.overall_icon.text())

        window.controller.persistence_error = "state_write_failed"
        window.refresh_clock(now=1_000)
        self.assertEqual("warning", window.overall_icon.property("tone"))
        self.assertEqual("!", window.overall_icon.text())

    def test_failed_setting_save_reverts_visible_toggle_and_shows_attention(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        with patch.object(
            window.controller.store,
            "save",
            side_effect=PermissionError("private path"),
        ), patch.object(QMessageBox, "warning") as warning:
            window.automation_toggle.setChecked(True)

        self.assertFalse(window.controller.settings.automation_enabled)
        self.assertFalse(window.automation_toggle.isChecked())
        self.assertEqual("UsageLoop needs attention", window.overall_title.text())
        self.assertIn("Local state: Needs attention", window.diagnostic_text.text())
        warning.assert_called_once()
        self.assertEqual(0, provider.action_calls)

    def test_failed_startup_preference_save_restores_registration_and_toggle(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )

        with patch.object(
            window.controller.store,
            "save",
            side_effect=PermissionError("private path"),
        ), patch.object(QMessageBox, "warning"):
            window.startup_toggle.setChecked(True)

        self.assertFalse(window.controller.settings.start_with_windows)
        self.assertFalse(window.startup_manager.is_enabled())
        self.assertFalse(window.startup_toggle.isChecked())

    def test_failed_preflight_state_save_starts_no_provider_worker(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        window.thread_pool = FakeThreadPool()

        with patch.object(
            window.controller.store,
            "save",
            side_effect=PermissionError("private path"),
        ):
            window._start_operation("codex", "rollover")

        self.assertEqual([], window.thread_pool.workers)
        self.assertNotIn("codex", window.active_operations)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual("UsageLoop needs attention", window.overall_title.text())

    def test_packaged_entrypoint_runs_as_a_script(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [
                os.fspath(Path(os.sys.executable)),
                os.fspath(repo_root / "packaging" / "entrypoint.py"),
                "--help",
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--background", result.stdout)

    def test_packaging_excludes_unrelated_icu_dlls_from_path(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        spec = (repo_root / "packaging" / "UsageLoop.spec").read_text(
            encoding="utf-8"
        )

        self.assertIn('"icuuc.dll"', spec)
        self.assertIn('"icudt78.dll"', spec)
        self.assertIn("a.binaries = [", spec)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_window(self, state, *, platform_name=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        provider = FakeProvider(state)
        controller = ApplicationController(
            [provider], AppStateStore(Path(temporary.name) / "state.json")
        )
        controller.start()
        window = MainWindow(
            controller,
            {state.provider_id: provider},
            FakeStartup(),
            confirm_enable=lambda: True,
            confirm_bootstrap=lambda: True,
            platform_name=platform_name,
        )
        self.addCleanup(window.close)
        return window, provider

    def test_antigravity_is_optional_manual_and_never_drives_codex(self):
        from sentinel.agy import Bucket
        from dataclasses import replace
        with patch("sentinel.agy_card.find_agy_executable", return_value=None) as discover:
            window, _ = self.make_window(ProviderViewState.waiting("codex", "Codex", installed=False))
            card = window.antigravity
            before = window.controller.settings
            card.check()
            self.assertTrue(card.card.isHidden())
            window.antigravity_toggle.click()
            self.assertFalse(card.card.isHidden())
            self.assertEqual(replace(before, antigravity_enabled=True), window.controller.store.load())
            window.refresh_clock()
            discover.assert_not_called()
            card.button.click()
            discover.assert_called_once()
            self.assertIn("1.5.22", card.status.text())
            window.refresh_clock()
            self.assertFalse(window.agy_install.isHidden())
            with patch("sentinel.desktop.QDesktopServices.openUrl") as opened:
                window.agy_install.click()
            self.assertEqual("https://antigravity.google/docs/install/", opened.call_args.args[0].toString())
            card.set_enabled(True)
            window.refresh_clock()
            self.assertTrue(window.agy_install.isHidden())
            card.present((Bucket("5h", 0, 1001),), 1000)
            self.assertEqual(0, card.rows["Gemini", "5h"][1].value())
            card.tick(1001)
            self.assertFalse(card.buckets)
            card.present((Bucket("weekly", 60, None),), 1000)
            card.tick(1900)
            self.assertFalse(card.buckets)
            window.antigravity_toggle.click()
            card.present((Bucket("weekly", 30, None),), 2000)
            self.assertFalse(card.buckets)
            self.assertTrue(card.card.isHidden())
            self.assertEqual(before, window.controller.store.load())

    def test_antigravity_background_is_separate_and_cannot_replay_missed_checks(self):
        from sentinel.agy_card import REFRESH_SECONDS
        with patch("sentinel.agy_card.find_agy_executable", return_value=None) as discover:
            window, _ = self.make_window(ProviderViewState.waiting("codex", "Codex", installed=False))
            card = window.antigravity
            window.antigravity_toggle.click()
            window.agy_background.click()
            discover.assert_called_once()
            state = window.controller.store.load()
            self.assertTrue(state.antigravity_background)
            self.assertFalse(state.automation_enabled)
            self.assertEqual(0, state.monitoring.interval_minutes)
            with patch("sentinel.agy_card.time.monotonic", return_value=card.next_read + 8 * REFRESH_SECONDS):
                window.refresh_clock()
                window.refresh_clock()
                self.assertEqual(2, discover.call_count)
            window.antigravity_toggle.click()
            self.assertFalse(window.controller.store.load().antigravity_background)
            window.antigravity_toggle.click()
            self.assertFalse(window.agy_background.isChecked())
            self.assertEqual(2, discover.call_count)

    def test_antigravity_restart_stays_idle_unless_background_opted_in(self):
        from sentinel.agy_card import AntigravityCard
        with patch("sentinel.agy_card.find_agy_executable", return_value=None) as discover:
            for enabled, background in ((False, True), (True, False), (True, True)):
                card = AntigravityCard(enabled, background)
                card.tick(1000)
                card.tick(1001)
                self.assertEqual(int(enabled and background), discover.call_count)
                card.set_enabled(False)
                self.assertFalse(card.background)

    def test_antigravity_presents_one_snapshot_everywhere_and_clears_on_failure(self):
        from sentinel.agy import Bucket
        import time
        window, _ = self.make_window(ProviderViewState.waiting("codex", "Codex", installed=False))
        shell = DesktopShell(window)
        self.addCleanup(shell.tray.hide)
        window.antigravity_toggle.click()
        window.show_mini_usage()
        now = time.time()
        card = window.antigravity
        card.present((Bucket("weekly", 0, now + 600), Bucket("5h", 100, None, "Claude / GPT")), now)
        window.refresh_clock(now=now)
        self.assertIn("0%", shell.agy_lines[0].text())
        self.assertIn("Claude / GPT", window.mini_usage_window.agy_summary.text())
        self.assertIn("Start unconfirmed", card.rows["Claude / GPT", "5h"][0].text())
        window.refresh_clock(now=now+601)
        self.assertFalse(card.panels["Gemini"].isVisibleTo(card.card))
        self.assertIn("Claude / GPT", shell.agy_lines[0].text())
        card._fail()
        window.refresh_clock()
        self.assertNotIn("100%", window.mini_usage_window.agy_summary.text())
        window.antigravity_toggle.click()
        self.assertFalse(shell.agy_check.isVisible())
        self.assertTrue(window.mini_usage_window.agy_panel.isHidden())
        self.assertTrue(all(not h.text() for h in card.headings.values()))
        self.assertTrue(all(not l.text() and not l.toolTip() and m.value() == -1
                            for l, m in card.rows.values()))

    def test_antigravity_real_process_transport_with_synthetic_cli(self):
        import json
        import sys
        import time
        from PySide6.QtCore import QProcess
        window, _ = self.make_window(ProviderViewState.waiting("codex", "Codex", installed=False))
        window.antigravity_toggle.click()
        card = window.antigravity
        report = {"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"window": "5h", "remaining_fraction": 0.63}]}
        ]}}}
        real_start = QProcess.start
        calls = []

        def simulate(process, executable, args):
            self.assertEqual(sys.executable, executable)
            calls.append(args)
            output = "1.5.31" if args == ["--version"] else json.dumps(report)
            return real_start(process, sys.executable, ["-I", "-c", f"print({output!r})"])

        with patch("sentinel.agy_card.find_agy_executable", return_value=sys.executable), \
                patch.object(QProcess, "start", simulate):
            card.check()
            card.check()
            deadline = time.monotonic() + 8
            while card.process and time.monotonic() < deadline:
                QTest.qWait(10)
        self.assertEqual([["--version"], ["usage", "--json"]], calls)
        self.assertEqual(63, card.rows["Gemini", "5h"][1].value())
        self.assertIsNone(card.process)
        self.assertTrue(card.button.isEnabled())
        self.assertFalse(window.controller.settings.automation_enabled)

    def test_antigravity_single_flight_and_disable_discard_late_result(self):
        from unittest.mock import MagicMock
        from PySide6.QtCore import QProcess
        window, _ = self.make_window(ProviderViewState.waiting("codex", "Codex", installed=True))
        window.antigravity_toggle.click()
        card = window.antigravity
        pending = MagicMock()
        with patch("sentinel.agy_card.find_agy_executable", return_value="agy"), patch.object(card, "_start") as start:
            card.check()
            start.assert_called_once_with(["--version"])
            card.process = pending
            pending.bytesAvailable.return_value = 7
            pending.readAllStandardOutput.return_value = b"1.5.31"
            card.check()
            start.assert_called_once()
            card._finish(pending, 0, QProcess.ExitStatus.NormalExit, ["--version"])
            start.assert_called_with(["usage", "--json"])
            late = card.process = MagicMock()
            window.antigravity_toggle.click()
            late.kill.assert_called_once()
            window.antigravity_toggle.click()
            card._finish(late, 0, QProcess.ExitStatus.NormalExit, ["usage", "--json"])
            late.readAllStandardOutput.assert_not_called()
            self.assertFalse(card.buckets)

    def test_window_shows_primary_control_and_provider_state(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        self.assertEqual(
            "Keep my 5-hour windows ready", window.automation_title_label.text()
        )
        # A freshly detected provider has never been checked, so it must not
        # borrow the language of a window that is actually counting down.
        self.assertEqual(
            "NOT CHECKED", window.provider_cards["codex"].status_label.text()
        )
        self.assertEqual("See how much you have left", window.overall_title.text())
        self.assertIn("Scheduling is optional", window.overall_detail.text())
        self.assertEqual("primaryButton", window.refresh_usage_button.objectName())
        self.assertTrue(window.recheck_dashboard_button.isHidden())
        self.assertLessEqual(window.minimumSizeHint().width(), 1366)
        self.assertLessEqual(window.minimumSizeHint().height(), 768)
        self.assertEqual(3, window.findChild(QStackedWidget).count())

    def test_dashboard_recheck_appears_after_a_failed_check(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        )
        window, provider = self.make_window(state)
        self.assertTrue(window.recheck_dashboard_button.isHidden())
        window.controller.apply_compatibility(
            "codex", CompatibilityResult(False, "Needs attention", "Sign in to Codex.", "runtime:1")
        )
        window.refresh_clock()
        self.assertFalse(window.recheck_dashboard_button.isHidden())
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(
            ["Dashboard", "Settings", "About"],
            [button.text() for button in window.nav_buttons],
        )
        self.assertIn("Reads allowance", window.refresh_usage_button.toolTip())
        self.assertIn(
            "does not add quota or bypass limits",
            window.dashboard_clarifier.text(),
        )

    def test_refresh_usage_updates_dashboard_and_cached_details_without_updating_schedule(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        before = window.controller.store.path.read_bytes()
        window.refresh_usage_button.click()
        self.assertIsNone(window.usage_snapshot)
        self.assertEqual(0, window.controller.settings.monitoring.interval_minutes)
        self.assertEqual("Refreshing usage…", window.refresh_usage_button.text())
        self.assertFalse(window.provider_cards["codex"].sync_button.isEnabled())
        self.assertEqual(1, len(window.thread_pool.workers))
        window.thread_pool.run_next()
        window.refresh_clock(now=600)
        self.assertEqual(78, window.usage_cards.metrics["five_hour"][2].value())
        self.assertEqual(85, window.usage_cards.metrics["weekly"][2].value())
        self.assertEqual("2 available", window.usage_cards.reset_count.text())
        window.usage_cards.reset_details_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)
        self.assertTrue(dialog.isVisible())
        self.assertEqual([], window.thread_pool.workers)
        self.assertIn("78% remaining", dialog.allowance_rows["five_hour"][1].text())
        self.assertIn("85% remaining", dialog.allowance_rows["weekly"][1].text())
        window.refresh_clock(now=1000)
        self.assertIn("Older reading", window.dashboard_usage_summary.text())
        self.assertEqual("Last reported: 2", window.usage_cards.reset_count.text())
        self.assertEqual("2", dialog.reset_credits.text())
        self.assertTrue(dialog.last_checked.text().startswith("Last checked:"))
        self.assertEqual(["runtime:1"], provider.snapshot_reads)
        self.assertEqual((0, 0, 0), (provider.action_calls, provider.sync_calls, provider.probe_calls))
        self.assertEqual(before, window.controller.store.path.read_bytes())
        self.assertEqual(state, window.controller.states["codex"])

    def test_tab_moves_from_the_snapshot_tabs_into_the_page(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, _provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.refresh_usage_button.click()
        window.thread_pool.run_next()
        window.usage_cards.reset_details_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)
        dialog.activateWindow()
        dialog.tab_bar.setFocus(Qt.FocusReason.TabFocusReason)
        QApplication.instance().processEvents()
        reached = []
        for _ in range(12):
            QTest.keyClick(QApplication.focusWidget() or dialog, Qt.Key.Key_Tab)
            reached.append(QApplication.focusWidget())
        self.assertIsNot(dialog.tab_bar, reached[0])
        self.assertIn("Close", [w.text() for w in reached if isinstance(w, QPushButton)])

    def test_mini_view_shares_one_read_and_leaves_the_verified_clock_independent(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(20_000, verified_at=100)
        window, provider = self.make_window(state)
        pool = FakeThreadPool()
        window.thread_pool = pool
        saved = window.controller.store.path.read_bytes()
        window.refresh_clock(now=600)
        self.assertTrue(window.usage_cards.countdown.text().startswith("Reset in"))
        self.assertEqual("From schedule check", window.usage_cards.reset_source.text())
        window.show_mini_usage()
        mini = window.mini_usage_window
        self.assertEqual([], pool.workers)
        self.assertFalse(mini.always_on_top.isChecked())
        mini.always_on_top.click()
        self.assertTrue(mini.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

        mini.refresh_button.click()
        self.assertEqual(1, len(pool.workers))
        self.assertFalse(window.refresh_usage_button.isEnabled())
        pool.run_next()
        window.refresh_clock(now=600)
        self.assertEqual(["runtime:1"], provider.snapshot_reads)
        self.assertEqual(78, mini.bar.value())
        self.assertEqual("From usage check", window.usage_cards.reset_source.text())
        self.assertEqual(window.usage_cards.countdown.text().split(" in ")[1], mini.countdown.text().split(" in ")[1])
        self.assertTrue(mini.countdown.text().startswith("Reported reset"))
        initial = mini.countdown.text()
        window.refresh_clock(now=660)
        self.assertNotEqual(initial, mini.countdown.text())
        window.refresh_clock(now=900)
        self.assertTrue(mini.countdown.text().startswith("Last reported reset"))
        self.assertEqual("From an earlier usage check", window.usage_cards.reset_source.text())
        self.assertEqual([], pool.workers)
        self.assertEqual(20_000, window.controller.states["codex"].reset_at)
        self.assertEqual(saved, window.controller.store.path.read_bytes())

        reading = window.monitor_snapshot
        window.usage_cards.present(reading, now=600, interval=5, verified_reset_at=18_000)
        self.assertEqual("Matches schedule check", window.usage_cards.reset_source.text())
        self.assertTrue(window.usage_cards.pace.accessibleName().startswith("Usage pace"))
        window.usage_cards.present(reading, now=18_000, interval=5, verified_reset_at=20_000)
        self.assertEqual("From schedule check", window.usage_cards.reset_source.text())
        self.assertEqual("—", window.usage_cards.metrics["five_hour"][1].text())

        window.show()
        window.hide_on_close = True
        window.close()
        self.assertFalse(window.isVisible())
        self.assertTrue(mini.isVisible())
        window.force_close = True
        window.close()
        self.assertFalse(mini.isVisible())

    def test_failed_usage_read_opens_connection_check_without_starting_automation(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        provider.connection_result = ConnectionStatus.SIGN_IN_REQUIRED
        before = window.controller.store.path.read_bytes()
        with patch.object(provider, "read_usage_snapshot", side_effect=AuthenticationUnavailableError()):
            window.show_usage_snapshot()
            window.thread_pool.run_next()
        self.assertTrue(window.usage_snapshot.connection_button.isVisible())
        window.usage_snapshot.connection_button.click()
        self.assertFalse(window.usage_snapshot.isVisible())
        self.assertEqual(1, window.pages.currentIndex())
        self.assertEqual(1, len(window.thread_pool.workers))
        window.thread_pool.run_next()
        self.assertEqual("Codex sign-in needed", window.connection_status.text())
        self.assertEqual(["runtime:1"], provider.connection_reads)
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(before, window.controller.store.path.read_bytes())

    def test_dashboard_and_tray_highlight_a_reported_expiry_only_while_current(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, _ = self.make_window(state)
        shell = DesktopShell(window)
        window.monitor_snapshot = MonitoringSnapshot(
            QuotaSnapshot(500, (), reset_credit_count=1),
            resets=(BankedReset("fixture", 800, None, True),),
        )
        window.monitor_identity = "runtime:1"
        window.refresh_clock(now=600)
        shell.refresh_menu(now=600)
        self.assertEqual("1 available", window.usage_cards.reset_count.text())
        self.assertFalse(window.usage_cards.urgency.isHidden())
        self.assertEqual("warning", window.usage_cards.urgency.property("tone"))
        self.assertIn("Banked resets: 1", shell.reset_status_action.text())
        self.assertIn("left", shell.reset_status_action.text())
        self.assertIn(shell.reset_status_action.text(), window.current_tray_tooltip)
        window.refresh_clock(now=800)
        shell.refresh_menu(now=800)
        self.assertEqual("Last reported: 1", window.usage_cards.reset_count.text())
        self.assertTrue(window.usage_cards.urgency.isHidden())
        self.assertFalse(shell.reset_status_action.isVisible())

    def test_connection_check_recovers_from_sign_in_without_scheduler_changes(self):
        from dataclasses import replace

        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.show_page(1)
        stored_before = window.controller.store.path.read_bytes()
        provider.connection_result = ConnectionStatus.SIGN_IN_REQUIRED
        window.monitor_snapshot = MonitoringSnapshot(QuotaSnapshot(500, ()))
        window.monitor_identity = "runtime:1"
        window.connection_button.click()
        window.check_codex_connection()
        window._start_monitor_read("snapshot", background=True)
        self.assertEqual(1, len(window.thread_pool.workers))
        self.assertFalse(window.connection_button.isEnabled())
        window.thread_pool.run_next()

        self.assertEqual("Codex sign-in needed", window.connection_status.text())
        self.assertIn("Connection check: sign_in_required", window.diagnostic_text.text())
        self.assertIsNone(window.monitor_snapshot)
        self.assertTrue(window.connection_button.isEnabled())
        provider.connection_result = ConnectionStatus.CONNECTED
        window.connection_button.click()
        window.thread_pool.run_next()
        self.assertEqual("Connected", window.connection_status.text())
        self.assertEqual(["runtime:1", "runtime:1"], provider.connection_reads)
        self.assertEqual((0, 0, 0, []), (provider.probe_calls, provider.action_calls,
                                        provider.sync_calls, provider.snapshot_reads))
        self.assertEqual(state, window.controller.states["codex"])
        self.assertEqual(stored_before, window.controller.store.path.read_bytes())

        window.controller.apply_local_states({"codex": replace(state, runtime_identity="runtime:2")})
        window.refresh_clock()
        self.assertEqual("Codex changed", window.connection_status.text())
        self.assertNotIn("Connection check: connected", window.diagnostic_text.text())

    def test_connection_check_can_find_a_runtime_when_previous_detection_was_empty(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=False)
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.connection_button.click()
        window.thread_pool.run_next()
        self.assertEqual([None], provider.connection_reads)
        self.assertEqual("Connected", window.connection_status.text())
        self.assertFalse(window.controller.states["codex"].installed)

    def test_test_alert_does_not_confirm_delivery_or_touch_codex(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        alert_events = []
        window.notification_requested.connect(lambda title, message: alert_events.append((title, message)))
        saved_before = window.controller.store.path.read_bytes()
        window.test_alert_button.click()
        self.assertEqual([], alert_events)
        self.assertIn("system tray", window.test_alert_feedback.text())

        window.monitor_notifications_available = True
        window.test_alert_button.click()
        self.assertEqual("UsageLoop test alert", alert_events[0][0])
        self.assertIn("Test requested", window.test_alert_feedback.text())
        self.assertEqual([], window.thread_pool.workers)
        self.assertEqual([], provider.connection_reads)
        self.assertEqual(saved_before, window.controller.store.path.read_bytes())

    def test_background_monitor_is_opt_in_and_keeps_working_after_panel_closes(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        shell = DesktopShell(window)
        window._maybe_refresh_usage()
        self.assertFalse(window.thread_pool.workers)

        shell.usage_snapshot_action.trigger()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)
        window.thread_pool.run_next()
        shell.refresh_menu(now=600)
        self.assertIn("5h 78% left", shell.usage_status_action.text())
        shell.refresh_menu(now=1000)
        self.assertEqual("Usage reading is old", shell.usage_status_action.text())
        dialog.close()

        window.monitoring_options.interval.setCurrentIndex(window.monitoring_options.interval.findData(5))
        self.assertEqual(5, window.controller.store.load().monitoring.interval_minutes)
        with patch("sentinel.desktop.time.monotonic", return_value=100):
            window._maybe_refresh_usage()
            window._maybe_refresh_usage()
        self.assertEqual(1, len(window.thread_pool.workers))
        window.thread_pool.run_next()
        with patch("sentinel.desktop.time.monotonic", return_value=390):
            window._maybe_refresh_usage()
        self.assertFalse(window.thread_pool.workers)
        with patch("sentinel.desktop.time.monotonic", return_value=20_000):
            window._maybe_refresh_usage()
            window._maybe_refresh_usage()
        self.assertEqual(1, len(window.thread_pool.workers))
        window.thread_pool.run_next()
        window.monitoring_options.interval.setCurrentIndex(window.monitoring_options.interval.findData(0))
        window._maybe_refresh_usage()
        self.assertEqual(["runtime:1"] * 3, provider.snapshot_reads)
        self.assertFalse(window.thread_pool.workers)
        self.assertFalse(window.controller.settings.automation_enabled)
        self.assertFalse(window.thread_pool.workers)

    def test_token_activity_runs_on_demand_and_does_not_change_the_scheduler(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        before = window.controller.store.path.read_bytes()
        window.activity_dashboard_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.ACTIVITY_TAB, dialog.tabs.currentIndex())
        self.assertEqual([], window.thread_pool.workers)
        self.assertEqual([], provider.activity_reads)
        dialog.activity_button.click()
        window.thread_pool.run_next()
        self.assertEqual(["runtime:1"], provider.activity_reads)
        self.assertIn("100", dialog.activity_total.text())
        self.assertEqual("36", dialog.activity_values[0].text())
        self.assertEqual("3 of 7", dialog.activity_values[1].text())
        self.assertEqual("24 tokens", dialog.busiest_amount.text())
        self.assertEqual(21, dialog.activity_grid.count())
        dialog.activity_range.setCurrentIndex(dialog.activity_range.findData(14))
        self.assertEqual("3 of 14", dialog.activity_values[1].text())
        self.assertEqual(42, dialog.activity_grid.count())
        self.assertEqual([], window.thread_pool.workers)
        window.refresh_usage_button.click()
        window.thread_pool.run_next()
        self.assertEqual(42, dialog.activity_grid.count())
        self.assertEqual(["runtime:1"], provider.activity_reads)
        dialog.close()
        self.assertEqual(0, dialog.activity_grid.count())
        self.assertEqual(before, window.controller.store.path.read_bytes())

    def test_activity_discards_in_flight_results_from_a_closed_view(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.activity_dashboard_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)

        dialog.activity_button.click()
        dialog.close()
        window.activity_dashboard_button.click()
        window.thread_pool.run_next()
        self.assertEqual(["runtime:1"], provider.activity_reads)
        self.assertIsNone(dialog.activity)
        self.assertTrue(dialog.activity_button.isEnabled())

        # The signed-in account can change even when the executable has not.
        replacement = normalize_activity({"summary": {"lifetimeTokens": 42}}, 600)
        with patch.object(provider, "read_token_activity", return_value=replacement) as read:
            dialog.activity_button.click()
            window.thread_pool.run_next()
        read.assert_called_once_with("runtime:1")
        self.assertIs(dialog.activity, replacement)

    def test_runtime_invalidation_discards_activity_even_if_original_runtime_returns(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        replacement = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:2")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.activity_dashboard_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)

        dialog.activity_button.click()
        with patch.dict(window.controller.states, codex=replacement):
            window.refresh_clock()
        window.refresh_clock()
        window.thread_pool.run_next()

        self.assertEqual(["runtime:1"], provider.activity_reads)
        self.assertIsNone(dialog.activity)
        self.assertTrue(dialog.activity_button.isEnabled())

    def test_open_activity_never_keeps_previous_account_values_during_manual_refresh(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.activity_dashboard_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)

        dialog.activity_button.click()
        window.thread_pool.run_next()
        self.assertEqual(100, dialog.activity.lifetime_tokens)

        with patch.object(provider, "read_token_activity", side_effect=AuthenticationUnavailableError()):
            dialog.activity_button.click()
            self.assertIsNone(dialog.activity)
            self.assertFalse(dialog.activity_button.isEnabled())
            window.thread_pool.run_next()
        self.assertIsNone(dialog.activity)
        self.assertEqual("Couldn’t load Codex activity.", dialog.read_status.text())

        replacement = normalize_activity({"summary": {"lifetimeTokens": 42}}, 600)
        with patch.object(provider, "read_token_activity", return_value=replacement):
            dialog.activity_button.click()
            window.thread_pool.run_next()
        self.assertIs(dialog.activity, replacement)

    def test_manual_activity_refresh_replaces_delayed_and_revised_history(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.activity_dashboard_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)

        original = normalize_activity({
            "summary": {"lifetimeTokens": 150},
            "dailyUsageBuckets": [{"startDate": "1969-12-30", "tokens": 30},
                                  {"startDate": "1969-12-31", "tokens": 50}],
        }, 500)
        revised = normalize_activity({
            "summary": {"lifetimeTokens": 140},
            "dailyUsageBuckets": [{"startDate": "1969-12-29", "tokens": 12},
                                  {"startDate": "1969-12-31", "tokens": 20},
                                  {"startDate": "1970-01-01", "tokens": 0}],
        }, 900)
        with patch.object(provider, "read_token_activity", side_effect=[original, revised]) as read:
            dialog.activity_button.click()
            window.thread_pool.run_next()
            self.assertEqual("80", dialog.activity_values[0].text())
            self.assertEqual("2 of 7", dialog.activity_values[1].text())
            dialog.activity_button.click()
            self.assertFalse(dialog.activity_button.isEnabled())
            window.thread_pool.run_next()

        self.assertEqual([("runtime:1",), ("runtime:1",)], [call.args for call in read.call_args_list])
        self.assertIs(dialog.activity, revised)
        self.assertEqual("32", dialog.activity_values[0].text())
        self.assertEqual("3 of 7", dialog.activity_values[1].text())
        self.assertEqual("Lifetime tokens: 140", dialog.activity_total.text())
        values = dict(dialog.activity.days)
        self.assertIsNone(values[datetime(1969, 12, 30).date()])
        self.assertEqual(0, values[datetime(1970, 1, 1).date()])

    def test_failed_activity_refresh_clears_results_and_allows_retry(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.activity_dashboard_button.click()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)
        reading = normalize_activity({"summary": {"lifetimeTokens": 42}}, 600)

        with patch.object(provider, "read_token_activity", side_effect=[
            reading, TransportTimeoutError(), reading
        ]) as read:
            dialog.activity_button.click()
            window.thread_pool.run_next()
            self.assertIs(dialog.activity, reading)
            dialog.activity_button.click()
            window.thread_pool.run_next()
            self.assertIsNone(dialog.activity)
            self.assertEqual("Not checked", dialog.activity_status.text())
            self.assertEqual("Couldn’t load Codex activity.", dialog.read_status.text())
            dialog.activity_button.click()
            window.thread_pool.run_next()

        self.assertEqual(3, read.call_count)
        self.assertIs(dialog.activity, reading)
        self.assertTrue(dialog.read_status.isHidden())

    def test_sign_out_clears_old_account_readings_then_accepts_new_read(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.show_usage_snapshot()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)
        window.thread_pool.run_next()
        self.assertEqual("2", dialog.reset_credits.text())
        with patch.object(provider, "read_usage_snapshot", side_effect=AuthenticationUnavailableError()):
            dialog.refresh_button.click()
            window.thread_pool.run_next()
        self.assertIsNone(window.monitor_snapshot)
        self.assertEqual("Not checked", dialog.last_checked.text())
        empty = MonitoringSnapshot(QuotaSnapshot(600, (), reset_credit_count=0))
        with patch.object(provider, "read_usage_snapshot", return_value=empty):
            dialog.refresh_button.click()
            window.thread_pool.run_next()
        self.assertEqual("0", dialog.reset_credits.text())
        self.assertEqual("—", dialog.allowance_rows["five_hour"][1].text())

    def test_monitor_yields_to_a_scheduled_operation(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.controller.set_monitoring(MonitoringSettings(interval_minutes=5))
        window.active_operations["codex"] = "rollover"
        window._maybe_refresh_usage()
        self.assertEqual([], window.thread_pool.workers)
        self.assertEqual([], provider.snapshot_reads)

    def test_background_refresh_after_external_reset_observes_new_count_without_advancing_schedule(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(18_000, verified_at=100)
        window, provider = self.make_window(state)
        pool = FakeThreadPool()
        window.thread_pool = pool
        window.controller.set_monitoring(MonitoringSettings(interval_minutes=5))

        window.refresh_usage_button.click()
        pool.run_next()
        self.assertEqual(2, window.monitor_snapshot.quota.reset_credit_count)

        window.start_usage_sync("codex")
        window.monitor_next_read = 0
        window._maybe_refresh_usage()
        self.assertEqual(["sync"], list(window.active_operations.values()))
        self.assertEqual(1, len(pool.workers))
        pool.run_next()
        verified = window.controller.states["codex"]
        saved = window.controller.store.path.read_bytes()

        # Redemption happens in Codex. The next background read only sees the result.
        after_redemption = MonitoringSnapshot(QuotaSnapshot(
            600, (QuotaWindow("codex", "primary", 0, 300, 30_000, None),),
            reset_credit_count=1,
        ))
        with patch.object(provider, "read_usage_snapshot", return_value=after_redemption) as read:
            window._maybe_refresh_usage()
            pool.run_next()
        read.assert_called_once_with("runtime:1")
        self.assertEqual(1, window.monitor_snapshot.quota.reset_credit_count)
        self.assertEqual(verified, window.controller.states["codex"])
        self.assertEqual(saved, window.controller.store.path.read_bytes())
        self.assertEqual((1, 0, 0), (provider.sync_calls, provider.action_calls, provider.probe_calls))

    def test_usage_snapshot_marks_expiry_and_keeps_last_read_after_failure(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.show_usage_snapshot()
        dialog = window.usage_snapshot
        self.addCleanup(dialog.close)
        window.thread_pool.run_next()
        window.refresh_clock(now=18_000)
        self.assertIn("Reset time passed", dialog.allowance_rows["five_hour"][3].text())
        self.assertIn("78% remaining", dialog.allowance_rows["five_hour"][1].text())
        stored = dialog.last_checked.text()
        with patch.object(provider, "read_usage_snapshot", side_effect=TransportTimeoutError()):
            dialog.refresh_button.click()
            window.thread_pool.run_next()
        self.assertEqual("Couldn’t refresh usage.", dialog.read_status.text())
        self.assertEqual(stored, dialog.last_checked.text())
        other = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:2")
        window.controller.update_provider_state(other)
        window.refresh_clock(now=18_001)
        self.assertEqual("Not reported", dialog.reset_credits.text())
        self.assertEqual("Not checked", dialog.last_checked.text())

    def test_local_countdown_refresh_does_not_call_provider(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(10_000, verified_at=100)
        window, provider = self.make_window(state)
        window.refresh_clock(now=6_340)
        self.assertEqual("1h 01m", window.provider_cards["codex"].countdown_label.text())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)

    def test_automation_off_evaluation_performs_zero_provider_operations(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        )
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.evaluate_automation(now=100)
        window.thread_pool.run_next()
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)

    def test_unavailable_provider_renders_needs_attention(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=False)
        window, _provider = self.make_window(state)
        self.assertEqual("NEEDS ATTENTION", window.provider_cards["codex"].status_label.text())

    def test_shipped_window_contains_no_claude_copy(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        visible_copy = " ".join(label.text() for label in window.findChildren(QLabel))
        self.assertNotIn("Claude", visible_copy)

    def test_codex_card_shows_clock_usage_weekly_safety_and_last_action(self):
        state = ProviderViewState(
            "codex",
            "Codex",
            True,
            True,
            "Ready",
            "Verified.",
            reset_at=1000,
            last_verified_at=90,
            last_action="Anchor verified",
            used_percent=12,
            usage_checked_at=90,
            weekly_used_percent=34,
            weekly_reset_at=5000,
        )
        window, provider = self.make_window(state)
        window.controller.set_automation_enabled(True)
        window.refresh_clock(now=100)
        card = window.provider_cards["codex"]
        self.assertEqual("CLOCK RUNNING", card.status_label.text())
        self.assertEqual("Five-hour clock verified", window.overall_title.text())
        self.assertEqual("0h 15m", card.countdown_label.text())
        self.assertIn("12% used", card.usage_label.text())
        self.assertIn("34% used", window.weekly_detail.text())
        self.assertEqual("66% remaining", window.weekly_value.text())
        self.assertEqual(66, window.weekly_bar.value())
        self.assertIn("Last automatic start", window.last_action_label.text())
        # A cached observation/outcome alone is not an automatic-start record.
        self.assertIn("None yet", window.last_action_label.text())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)

    def test_weekly_guard_threshold_is_not_presented_as_safe(self):
        state = ProviderViewState(
            "codex",
            "Codex",
            True,
            True,
            "Ready",
            "Verified.",
            reset_at=1000,
            last_verified_at=90,
            used_percent=0,
            usage_checked_at=90,
            weekly_used_percent=99,
            weekly_reset_at=5000,
        )
        window, _provider = self.make_window(state)

        window.refresh_clock(now=100)

        self.assertEqual("PROTECTED", window.weekly_status.text())

    def test_clipboard_failure_is_visible_instead_of_silent(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        with (
            patch("sentinel.desktop.QApplication.clipboard", side_effect=RuntimeError),
            patch("sentinel.desktop.QMessageBox.warning") as warning,
        ):
            window.copy_summary_button.click()

        self.assertEqual("Copy failed", window.copy_summary_button.text())
        warning.assert_called_once()

    def test_daily_schedule_settings_persist_and_update_summary_without_provider_work(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(2_000_000_000, verified_at=1_999_990_000)
        window, provider = self.make_window(state)

        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("daily"))
        window.daily_time.setTime(QTime(6, 30))
        self.app.processEvents()

        self.assertEqual("daily", window.controller.settings.schedule_mode)
        self.assertEqual(6, window.controller.settings.daily_start_hour)
        self.assertEqual(30, window.controller.settings.daily_start_minute)
        self.assertEqual("At 6:30 AM each day", window.schedule_card.mode_label.text())
        self.assertIn("Your current window ends", window.daily_schedule_example.text())
        self.assertIn("UsageLoop will start the next one", window.daily_schedule_example.text())
        self.assertIn("6:30 AM", window.daily_schedule_example.text())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)

    def test_settings_use_plain_schedule_labels(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )

        self.assertEqual(
            ["Continuous", "Once each day", "Weekly routine"],
            [window.schedule_mode.itemText(index) for index in range(3)],
        )
        self.assertEqual(
            "When should the next 5-hour window start?",
            window.schedule_mode_title.text(),
        )
        self.assertEqual("Start time", window.daily_time_title.text())
        self.assertIn(
            "Choose continuous rollover, one daily start time, or a weekly routine.",
            [label.text() for label in window.pages.widget(1).findChildren(QLabel)],
        )

    def test_settings_primary_controls_have_accessible_names(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )

        self.assertEqual(
            "Keep my 5-hour windows ready",
            window.automation_toggle.accessibleName(),
        )
        self.assertEqual(
            f"Start UsageLoop with {platform_label()}",
            window.startup_toggle.accessibleName(),
        )
        self.assertEqual(
            "When should the next 5-hour window start?",
            window.schedule_mode.accessibleName(),
        )
        self.assertEqual(
            "Once each day start time",
            window.daily_time.accessibleName(),
        )
        for control in (
            window.automation_toggle,
            window.startup_toggle,
            window.schedule_mode,
            window.daily_time,
        ):
            with self.subTest(control=control.accessibleName()):
                interface = QAccessible.queryAccessibleInterface(control)
                self.assertIsNotNone(interface)
                reported = interface.text(QAccessible.Text.Name)
                if isinstance(control, QComboBox) and not is_windows():
                    # Qt's Linux accessibility bridge reports a combo box by its
                    # current value rather than its accessibleName. The name is
                    # still set on the widget, so assistive tech that reads the
                    # property gets it; assert both facts instead of pretending
                    # the platforms behave identically.
                    self.assertTrue(reported)
                    self.assertTrue(control.accessibleName())
                    continue
                self.assertEqual(control.accessibleName(), reported)

    def test_guide_first_run_and_schedule_use_the_visible_mode_names(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        guide = (Path(__file__).resolve().parents[1] / "docs" / "guide.md").read_text(
            encoding="utf-8"
        )
        sections = (
            guide.split("Automation has three local schedule choices:", 1)[1].split("##", 1)[0],
            guide.split("### Set up scheduling", 1)[1].split("##", 1)[0],
        )
        for section in sections:
            for index in range(window.schedule_mode.count()):
                name = window.schedule_mode.itemText(index)
                with self.subTest(mode=name, section=section[:40]):
                    self.assertIn(f"**{name}**", section)

    def test_weekly_editor_seeds_once_and_supports_group_and_individual_times(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(2_000_000_000, verified_at=1_999_990_000)
        window, provider = self.make_window(state)
        window.daily_time.setTime(QTime(6, 30))

        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        self.app.processEvents()

        self.assertFalse(window.weekly_schedule_panel.isHidden())
        self.assertTrue(window.weekly_custom_days.body.isHidden())
        self.assertEqual(2, len(window.weekly_group_cards))
        self.assertEqual(((6, 30),) * 7, window.controller.settings.weekly_start_times)

        window.weekday_quick_time.setTime(QTime(4, 0))
        window.apply_weekdays.click()
        window.weekend_quick_time.setTime(QTime(5, 0))
        window.apply_weekend.click()
        window.weekly_day_times[2].setTime(QTime(4, 30))
        self.app.processEvents()

        expected = (
            (4, 0),
            (4, 0),
            (4, 30),
            (4, 0),
            (4, 0),
            (5, 0),
            (5, 0),
        )
        self.assertEqual(expected, window.controller.settings.weekly_start_times)
        self.assertEqual(expected, window.controller.store.load().weekly_start_times)
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)

    def test_apply_weekly_groups_acknowledge_and_persist(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        callbacks = []

        with patch(
            "sentinel.desktop.QTimer.singleShot",
            side_effect=lambda delay, callback: callbacks.append((delay, callback)),
        ):
            window.weekday_quick_time.setTime(QTime(6, 15))
            window.apply_weekdays.click()
            window.weekend_quick_time.setTime(QTime(7, 45))
            window.apply_weekend.click()

        expected = ((6, 15),) * 5 + ((7, 45),) * 2
        self.assertEqual(expected, window.controller.settings.weekly_start_times)
        self.assertEqual(expected, window.controller.store.load().weekly_start_times)
        self.assertEqual("Applied", window.apply_weekdays.text())
        self.assertEqual("Applied", window.apply_weekend.text())
        self.assertTrue(window.apply_weekdays.isEnabled())
        self.assertTrue(window.apply_weekend.isEnabled())
        self.assertEqual([1_500, 1_500], [delay for delay, _callback in callbacks])

        for _delay, callback in callbacks:
            callback()

        self.assertEqual("Apply Mon–Fri", window.apply_weekdays.text())
        self.assertEqual("Apply Sat–Sun", window.apply_weekend.text())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)

    def test_schedule_times_use_native_section_aware_step_controls(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        editors = [
            window.daily_time,
            window.weekday_quick_time,
            window.weekend_quick_time,
            *window.weekly_day_times,
        ]

        for editor in editors:
            with self.subTest(editor=editor.objectName()):
                self.assertEqual("h:mm AP", editor.displayFormat())
                self.assertEqual(
                    QAbstractSpinBox.ButtonSymbols.UpDownArrows,
                    editor.buttonSymbols(),
                )
                self.assertIn("hour, minute, or AM/PM", editor.toolTip())

    def test_weekly_schedule_controls_have_accessible_names_and_apply_help(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )

        self.assertEqual(
            "Weekdays start time", window.weekday_quick_time.accessibleName()
        )
        self.assertEqual(
            "Weekends start time", window.weekend_quick_time.accessibleName()
        )
        self.assertEqual(
            [
                f"{day} start time"
                for day in (
                    "Monday",
                    "Tuesday",
                    "Wednesday",
                    "Thursday",
                    "Friday",
                    "Saturday",
                    "Sunday",
                )
            ],
            [editor.accessibleName() for editor in window.weekly_day_times],
        )
        self.assertEqual(
            "Apply this time to Monday through Friday.",
            window.apply_weekdays.toolTip(),
        )
        self.assertEqual(
            "Apply this time to Saturday and Sunday.",
            window.apply_weekend.toolTip(),
        )

    def test_time_entry_painted_chevrons_match_spinner_direction(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        window.show_page(1)
        editor = window.weekday_quick_time
        window.show()
        editor.setFocus()
        self.app.processEvents()

        image = QImage(editor.size(), QImage.Format.Format_ARGB32)
        image.fill(QColor("black"))
        editor.render(image)
        option = QStyleOptionSpinBox()
        editor.initStyleOption(option)
        accent = QColor(TOKENS.accent)

        def edge_spans(control):
            rect = editor.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox,
                option,
                control,
                editor,
            )
            center = rect.center()
            rows = {}
            for y in range(center.y() - 6, center.y() + 7):
                matching = []
                for x in range(center.x() - 6, center.x() + 7):
                    pixel = image.pixelColor(x, y)
                    distance = (
                        abs(pixel.red() - accent.red())
                        + abs(pixel.green() - accent.green())
                        + abs(pixel.blue() - accent.blue())
                    )
                    if distance < 80:
                        matching.append(x)
                if matching:
                    rows[y] = max(matching) - min(matching)
            self.assertGreaterEqual(len(rows), 4)
            return rows[min(rows)], rows[max(rows)]

        up_top, up_bottom = edge_spans(QStyle.SubControl.SC_SpinBoxUp)
        down_top, down_bottom = edge_spans(QStyle.SubControl.SC_SpinBoxDown)

        self.assertLess(up_top, up_bottom)
        self.assertGreater(down_top, down_bottom)

    def test_weekly_time_supports_keyboard_sections_and_midnight_noon(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        editor = window.weekday_quick_time
        window.show()
        editor.setFocus()
        editor.setTime(QTime(11, 59))

        editor.setCurrentSection(QDateTimeEdit.Section.HourSection)
        QTest.keyClick(editor, Qt.Key.Key_Up)
        self.assertEqual(QTime(12, 59), editor.time())

        editor.setCurrentSection(QDateTimeEdit.Section.AmPmSection)
        QTest.keyClick(editor, Qt.Key.Key_Down)
        self.assertEqual(QTime(0, 59), editor.time())

        editor.selectAll()
        QTest.keyClicks(editor, "12:00 PM")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(QTime(12, 0), editor.time())

        editor.selectAll()
        QTest.keyClicks(editor, "12:00 AM")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(QTime(0, 0), editor.time())

    def test_weekly_time_visible_mouse_step_increments_selected_section(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        editor = window.weekend_quick_time
        window.show()
        self.app.processEvents()
        editor.setTime(QTime(5, 0))
        editor.setCurrentSection(QDateTimeEdit.Section.MinuteSection)
        option = QStyleOptionSpinBox()
        editor.initStyleOption(option)
        up_button = editor.style().subControlRect(
            QStyle.ComplexControl.CC_SpinBox,
            option,
            QStyle.SubControl.SC_SpinBoxUp,
            editor,
        )

        self.assertGreaterEqual(up_button.width(), 24)
        self.assertGreaterEqual(up_button.height(), 10)
        QTest.mouseClick(
            editor,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            up_button.center(),
        )
        self.assertEqual(QTime(5, 1), editor.time())

    def test_individual_time_edit_updates_persisted_schedule_and_preview(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        window.weekly_custom_days.toggle.setChecked(True)
        self.app.processEvents()
        before = window.weekly_preview_first_value.text()

        with patch("sentinel.desktop.time.time", return_value=1_788_129_000):
            window.weekly_day_times[0].setTime(QTime(7, 15))
            self.app.processEvents()

        self.assertEqual((7, 15), window.controller.settings.weekly_start_times[0])
        self.assertEqual(
            window.controller.settings.weekly_start_times,
            window.controller.store.load().weekly_start_times,
        )
        self.assertNotEqual(before, window.weekly_preview_first_value.text())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)

    def test_individual_day_override_resyncs_weekday_and_weekend_quick_sets(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        self.app.processEvents()

        window.weekly_day_times[0].setTime(QTime(7, 15))
        window.weekly_day_times[5].setTime(QTime(8, 45))
        self.app.processEvents()

        self.assertEqual(QTime(7, 15), window.weekday_quick_time.time())
        self.assertEqual(QTime(8, 45), window.weekend_quick_time.time())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)

    def test_failed_weekly_edit_restores_last_durable_time(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        self.app.processEvents()

        with patch.object(
            window.controller.store, "save", side_effect=OSError("write failed")
        ), patch.object(QMessageBox, "warning") as warning:
            window.weekly_day_times[0].setTime(QTime(8, 15))
            self.app.processEvents()

        self.assertEqual((4, 0), window.controller.settings.weekly_start_times[0])
        self.assertEqual(QTime(4, 0), window.weekly_day_times[0].time())
        warning.assert_called_once()

    def test_weekly_preview_explains_next_start_reset_and_pause(self):
        zone = ZoneInfo("America/Toronto")
        now = datetime(2026, 8, 30, 12, 0, tzinfo=zone).timestamp()
        times = ((4, 0),) * 5 + ((5, 0),) * 2

        preview = weekly_schedule_preview(times, now=now, timezone=zone)

        self.assertEqual(
            "Tomorrow: first start around 4:00 AM · next reset around 9:00 AM\n"
            "Overnight pause begins around 11:00 PM.",
            preview,
        )
        details = weekly_schedule_preview_details(times, now=now, timezone=zone)
        self.assertEqual("Tomorrow", details.day)
        self.assertEqual("4:00 AM", details.first_start)
        self.assertEqual("9:00 AM", details.next_reset)
        self.assertEqual("11:00 PM", details.pause_start)

    def test_weekly_preview_has_separate_scannable_metrics(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        )
        window, _provider = self.make_window(state)
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        self.app.processEvents()

        self.assertEqual("First start", window.weekly_preview_first_title.text())
        self.assertRegex(window.weekly_preview_first_value.text(), r"\d{1,2}:\d{2} [AP]M")
        self.assertEqual("Next reset", window.weekly_preview_reset_title.text())
        self.assertRegex(window.weekly_preview_reset_value.text(), r"\d{1,2}:\d{2} [AP]M")
        self.assertEqual("Overnight pause", window.weekly_preview_pause_title.text())
        self.assertRegex(window.weekly_preview_pause_value.text(), r"\d{1,2}:\d{2} [AP]M")

    def test_weekly_dashboard_reports_overnight_pause_truthfully(self):
        reset = int(datetime(2026, 8, 30, 22, 0).timestamp())
        now = datetime(2026, 8, 31, 3, 0).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(reset, verified_at=reset - 100)
        window, _provider = self.make_window(state)
        window.controller.set_automation_enabled(True)
        window.controller.set_schedule_mode("weekly")
        window.controller.apply_compatibility(
            "codex", CompatibilityResult(True, "Ready", "Compatible.", "runtime:1")
        )

        window.refresh_clock(now=now)

        self.assertEqual("Weekly routine", window.schedule_card.mode_label.text())
        self.assertIn("Overnight pause", window.schedule_card.next_label.text())
        self.assertIn("4:00 AM", window.schedule_card.next_label.text())

    def test_weekly_dashboard_reports_active_window_crossing_start(self):
        reset = int(datetime(2026, 8, 31, 8, 0).timestamp())
        now = datetime(2026, 8, 31, 4, 0).timestamp()
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(reset, verified_at=reset - 100)
        window, _provider = self.make_window(state)
        window.controller.set_automation_enabled(True)
        window.controller.set_schedule_mode("weekly")
        window.controller.apply_compatibility(
            "codex", CompatibilityResult(True, "Ready", "Compatible.", "runtime:1")
        )

        window.refresh_clock(now=now)

        self.assertIn("Next start around", window.schedule_card.next_label.text())
        self.assertIn("after this window resets", window.schedule_card.next_label.text())
        self.assertNotIn("verified", window.schedule_card.next_label.text().lower())

    def test_weekly_pause_starts_no_rollover_and_due_rollover_starts_at_most_one(self):
        reset = int(datetime(2026, 8, 30, 22, 0).timestamp())
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(reset, verified_at=reset - 100)
        window, provider = self.make_window(state)
        window.thread_pool = FakeThreadPool()
        window.controller.set_automation_enabled(True)
        window.controller.set_schedule_mode("weekly")
        window.controller.apply_compatibility(
            "codex", CompatibilityResult(True, "Ready", "Compatible.", "runtime:1")
        )

        window.evaluate_automation(
            now=datetime(2026, 8, 31, 3, 0).timestamp()
        )
        window.thread_pool.run_next()

        self.assertEqual([], window.thread_pool.workers)
        self.assertEqual(0, provider.action_calls)

        window.evaluate_automation(
            now=datetime(2026, 8, 31, 4, 0).timestamp()
        )
        window.evaluate_automation(
            now=datetime(2026, 8, 31, 4, 1).timestamp()
        )
        self.assertEqual(1, len(window.thread_pool.workers))
        window.thread_pool.run_next()

        self.assertEqual(1, len(window.thread_pool.workers))
        self.assertEqual("rollover", window.active_operations["codex"])
        self.assertEqual(0, provider.action_calls)

    def test_about_has_plain_product_explanation_and_star_link(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        self.assertIn(
            "If Codex reports a 5-hour window",
            window.about_description.text(),
        )
        self.assertIn("does not increase your quota", window.about_description.text())
        self.assertIn(
            "A GitHub star helps other Codex users",
            window.star_description.text(),
        )
        self.assertEqual("★ Open GitHub to star UsageLoop", window.star_button.text())
        self.assertEqual(3, len(window.about_steps))
        self.assertEqual("Project links", window.about_action_title.text())

        with patch.object(QDesktopServices, "openUrl", return_value=True) as open_url:
            window.star_button.click()

        open_url.assert_called_once()
        self.assertEqual(PRODUCT.github_url, open_url.call_args.args[0].toString())

    def test_about_opens_the_two_centralized_feedback_forms(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )

        with patch.object(QDesktopServices, "openUrl", return_value=True) as open_url:
            window.about_link_buttons["Report a problem"].click()
            window.about_link_buttons["Request a feature"].click()

        self.assertEqual(
            [PRODUCT.bug_report_url, PRODUCT.feature_request_url],
            [call.args[0].toString() for call in open_url.call_args_list],
        )

    def test_manual_sync_is_available_when_automation_is_off_and_never_triggers(self):
        state = ProviderViewState(
            "codex", "Codex", True, True, "Ready", "Stale.",
            runtime_identity="runtime:1", reset_at=9_000,
            last_verified_at=20, used_percent=80, usage_checked_at=20,
            weekly_used_percent=90, weekly_reset_at=800_000,
        )
        window, provider = self.make_window(state)
        pool = FakeThreadPool()
        window.thread_pool = pool

        window.start_usage_sync("codex")
        pool.workers[0].run()
        self.app.processEvents()

        self.assertEqual(1, provider.sync_calls)
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(12, window.controller.states["codex"].used_percent)
        self.assertEqual(20, window.controller.states["codex"].weekly_used_percent)
        self.assertIn("Sync complete", window.provider_cards["codex"].sync_status.text())

    def test_explicit_recheck_recovers_failed_compatibility_without_a_turn(self):
        state = ProviderViewState(
            "codex", "Codex", True, False, "Needs attention", "Transient failure.",
            runtime_identity="runtime:1", reset_at=2_000_000_000,
            automation_blocked_until=2_000_000_100, last_action="Uncertain start",
        )
        window, provider = self.make_window(state)
        pool = FakeThreadPool()
        window.thread_pool = pool
        failed = CompatibilityResult(False, "Needs attention", "Transient failure.", "runtime:1")
        window.controller.apply_compatibility("codex", failed)
        window.refresh_clock()
        self.assertFalse(window.recheck_dashboard_button.isHidden())
        with patch.object(provider, "probe", return_value=CompatibilityResult(
            True, "Waiting", "Compatibility confirmed.", "runtime:1"
        )) as probe:
            window.recheck_button.click()
            window.recheck_compatibility()
            self.assertEqual(1, len(pool.workers))
            pool.run_next()
            self.assertEqual(1, len(pool.workers))
            self.assertFalse(window.recheck_button.isEnabled())
            self.assertEqual("CHECKING CONNECTION", window.provider_cards["codex"].status_label.text())
            self.assertIn("No model request", window.overall_detail.text())
            pool.workers[0].run()
            self.app.processEvents()
        probe.assert_called_once()
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)
        self.assertFalse(window.controller.settings.automation_enabled)
        saved = window.controller.store.load()
        self.assertEqual("runtime:1", saved.compatible_runtime_identities["codex"])
        recovered = window.controller.states["codex"]
        self.assertEqual(2_000_000_100, recovered.automation_blocked_until)
        self.assertEqual("Uncertain start", recovered.last_action)
        self.assertTrue(window.recheck_dashboard_button.isHidden())
        self.assertEqual("Automation is off", window.overall_title.text())

    def test_linux_saved_checked_but_incompatible_state_recovers_read_only(self):
        # Synthetic values reproduce the installed failure: Sync left Ready
        # copy behind, but the checked and compatible runtime identities differ.
        from dataclasses import replace
        state = ProviderViewState(
            "codex", "Codex", True, False, "Ready",
            "Codex usage was updated from a fixed reset clock.",
            runtime_identity="runtime:new", reset_at=100, usage_checked_at=90,
            weekly_used_percent=16, weekly_reset_at=900_000,
        )
        window, provider = self.make_window(state, platform_name="Linux")
        provider.state = replace(state, automation_supported=True)
        window.automation_timer.stop()
        window.clock_timer.stop()
        settings = replace(
            window.controller.settings, automation_enabled=True,
            checked_runtime_identities={"codex": "runtime:new"},
            compatible_runtime_identities={"codex": "runtime:old"},
        )
        window.controller.store.save(settings, {"codex": state})
        window.controller.start()
        self.assertEqual("Needs attention", window.controller.states["codex"].status)
        self.assertEqual("NONE", window.controller.decisions(now=200)["codex"].action)
        window.thread_pool = FakeThreadPool()
        window.evaluate_automation(now=200)
        window.thread_pool.run_next()
        self.assertEqual([], window.thread_pool.workers)
        with patch.object(provider, "probe", return_value=CompatibilityResult(
            True, "Waiting", "Compatibility confirmed.", "runtime:new"
        )):
            window.recheck_compatibility()
            window.thread_pool.run_next()
            window.thread_pool.workers[0].run()
            self.app.processEvents()
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)
        self.assertEqual(1, len(window.thread_pool.workers))
        self.assertTrue(window.controller.settings.automation_enabled)
        self.assertEqual(100, window.controller.states["codex"].reset_at)
        self.assertIn("Compatibility: passed", window.diagnostic_text.text())
        window.controller.start()
        self.assertTrue(window.controller.states["codex"].automation_supported)
        self.assertEqual("runtime:new", window.controller.settings.compatible_runtime_identities["codex"])

    def test_failed_explicit_recheck_stays_paused_and_can_be_rechecked(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        window, provider = self.make_window(state)
        pool = FakeThreadPool()
        window.thread_pool = pool
        with patch.object(provider, "probe", return_value=CompatibilityResult(
            False, "Needs attention", "Sign in to Codex, then recheck.", "runtime:1"
        )):
            window.recheck_compatibility()
            pool.run_next()
            pool.workers[0].run()
            self.app.processEvents()
        self.assertFalse(window.controller.states["codex"].automation_supported)
        self.assertTrue(window.recheck_button.isEnabled())
        self.assertIn("Sign in", window.compatibility_status.text())
        self.assertEqual(0, provider.action_calls)

    def test_recheck_cannot_overlap_any_active_operation(self):
        window, provider = self.make_window(ProviderViewState.waiting("codex", "Codex", installed=True))
        window.thread_pool = FakeThreadPool()
        for action in ("sync", "rollover", "bootstrap", "probe"):
            window.active_operations["codex"] = action
            window.recheck_compatibility()
        self.assertEqual([], window.thread_pool.workers)
        self.assertEqual(0, provider.action_calls)

    def test_usage_sync_cannot_hide_a_failed_compatibility_check(self):
        window, provider = self.make_window(ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ))
        window.controller.apply_compatibility("codex", CompatibilityResult(
            False, "Needs attention", "Compatibility failed.", "runtime:1"
        ))
        window.thread_pool = FakeThreadPool()
        window.start_usage_sync("codex")
        window.thread_pool.workers[0].run()
        self.app.processEvents()
        window.refresh_clock(now=100)
        self.assertEqual("UsageLoop stopped safely", window.overall_title.text())
        self.assertFalse(window.recheck_dashboard_button.isHidden())
        self.assertEqual(0, provider.action_calls)

    def test_repeated_sync_presses_cannot_overlap_sampling(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        )
        window, provider = self.make_window(state)
        pool = FakeThreadPool()
        window.thread_pool = pool

        window.start_usage_sync("codex")
        window.start_usage_sync("codex")

        self.assertEqual(1, len(pool.workers))
        self.assertEqual("Syncing…", window.provider_cards["codex"].sync_status.text())
        self.assertFalse(window.provider_cards["codex"].sync_button.isEnabled())
        self.assertEqual(0, provider.sync_calls)

    def test_sync_is_unavailable_when_codex_is_missing(self):
        state = ProviderViewState.waiting("codex", "Codex", installed=False)
        window, provider = self.make_window(state)
        pool = FakeThreadPool()
        window.thread_pool = pool

        window.start_usage_sync("codex")

        self.assertEqual([], pool.workers)
        self.assertEqual(0, provider.sync_calls)
        self.assertEqual(
            "Codex not available", window.provider_cards["codex"].sync_status.text()
        )

    def test_old_fixed_countdown_does_not_trigger_provider_work(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(30_000, verified_at=100)
        window, provider = self.make_window(state)
        window.refresh_clock(now=25_000)
        self.assertEqual("AUTOMATION OFF", window.provider_cards["codex"].status_label.text())
        self.assertEqual("1h 23m", window.provider_cards["codex"].countdown_label.text())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)

    def test_update_panel_does_not_check_until_user_clicks(self):
        class FakeUpdater:
            def __init__(self):
                self.check_calls = 0

            def check(self):
                self.check_calls += 1

        state = ProviderViewState.waiting("codex", "Codex", installed=True)
        updater = FakeUpdater()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        provider = FakeProvider(state)
        controller = ApplicationController(
            [provider], AppStateStore(Path(temporary.name) / "state.json")
        )
        controller.start()
        window = MainWindow(
            controller,
            {state.provider_id: provider},
            FakeStartup(),
            updater=updater,
            confirm_enable=lambda: True,
            confirm_bootstrap=lambda: True,
            platform_name="Windows",
        )
        self.addCleanup(window.close)
        self.assertEqual(0, updater.check_calls)
        self.assertEqual("Check for updates", window.update_panel.action_button.text())

    def test_linux_gets_a_real_update_panel_targeting_the_linux_archive(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True),
            platform_name="Linux",
        )

        # Same user-initiated check as Windows, different artifact and wording.
        self.assertIsNotNone(window.update_panel)
        self.assertTrue(window.pages.widget(2).isAncestorOf(window.update_panel))
        self.assertFalse(window.update_panel.is_windows)
        self.assertEqual(
            "Check for updates", window.update_panel.action_button.text()
        )
        copy = " ".join(
            label.text() for label in window.update_panel.findChildren(QLabel)
        )
        self.assertIn("Updates", copy)
        self.assertIn("cannot use subscription quota", copy)
        self.assertFalse(window.pages.widget(1).isAncestorOf(window.update_panel))

    def _prepare_install(self, window, updater):
        window.update_panel.updater = updater
        window.update_panel.confirm_install = lambda _version: True
        window.update_panel.release = ReleaseInfo(
            "0.9.1",
            (),
            "https://github.com/benthompsondev/usageloop/releases/tag/v0.9.1",
            ReleaseAsset(PRODUCT.installer_filename, "https://github.com/example"),
            ReleaseAsset(PRODUCT.checksum_filename, "https://github.com/example"),
        )
        window.update_panel.installer = VerifiedInstaller(
            Path(PRODUCT.installer_filename), "0" * 64
        )
        window.update_panel._set_state("downloaded", "Installer verified.")
        window.update_panel.action_button.setText("Install update")

    def test_successful_installer_start_schedules_exit_without_provider_traffic(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True),
            platform_name="Windows",
        )
        updater = FakeInstallerUpdater()
        self._prepare_install(window, updater)

        with patch("sentinel.desktop.QTimer.singleShot") as single_shot:
            window.update_panel.action_button.click()

        self.assertEqual(1, len(updater.launches))
        self.assertTrue(window.force_close)
        single_shot.assert_called_once()
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)

    def test_failed_installer_start_keeps_app_open(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True),
            platform_name="Windows",
        )
        updater = FakeInstallerUpdater(fail=True)
        self._prepare_install(window, updater)

        with patch("sentinel.desktop.QTimer.singleShot") as single_shot:
            window.update_panel.action_button.click()

        self.assertFalse(window.force_close)
        single_shot.assert_not_called()
        self.assertEqual("error", window.update_panel.state)
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)

    def test_shutdown_handoff_failure_is_visible_and_keeps_app_open(self):
        window, provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True),
            platform_name="Windows",
        )
        updater = FakeInstallerUpdater()
        self._prepare_install(window, updater)

        with patch(
            "sentinel.desktop.QTimer.singleShot",
            side_effect=RuntimeError("Qt timer unavailable"),
        ):
            window.update_panel.action_button.click()

        self.assertEqual(1, len(updater.launches))
        self.assertFalse(window.force_close)
        self.assertEqual("error", window.update_panel.state)
        self.assertIn("close automatically", window.update_panel.state_label.text())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)

    def test_tray_shell_can_hide_and_restore_same_window(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        shell = DesktopShell(window)
        self.addCleanup(shell.tray.hide)
        window.show()
        shell.hide_window()
        self.assertFalse(window.isVisible())
        shell.restore_window()
        self.assertTrue(window.isVisible())

    def test_tray_quit_closes_the_window_instead_of_hiding_it(self):
        window, _provider = self.make_window(
            ProviderViewState.waiting("codex", "Codex", installed=True)
        )
        shell = DesktopShell(window)
        self.addCleanup(shell.tray.hide)
        window.show()
        shell.quit()
        self.assertTrue(window.force_close)
        self.assertFalse(window.isVisible())

    def test_tray_tooltip_refresh_uses_only_cached_state(self):
        state = ProviderViewState.waiting(
            "codex", "Codex", installed=True, runtime_identity="runtime:1"
        ).with_reset(14_000, verified_at=100)
        window, provider = self.make_window(state)
        window.controller.set_automation_enabled(True)
        window.controller.apply_compatibility(
            "codex", CompatibilityResult(True, "Ready", "Compatible.", "runtime:1")
        )
        shell = DesktopShell(window)
        self.addCleanup(shell.tray.hide)

        window.refresh_clock(now=740)

        self.assertEqual("UsageLoop · 3h 41m left", shell.tray.toolTip())
        self.assertEqual(0, provider.probe_calls)
        self.assertEqual(0, provider.action_calls)
        self.assertEqual(0, provider.sync_calls)


class TrayTooltipTests(unittest.TestCase):
    def state(self, **overrides):
        values = dict(
            provider_id="codex",
            display_name="Codex",
            installed=True,
            automation_supported=True,
            status="Waiting",
            detail="Detected.",
            runtime_identity="runtime:1",
        )
        values.update(overrides)
        return ProviderViewState(**values)

    def settings(self, **overrides):
        from sentinel.app_state import AppSettings

        values = dict(automation_enabled=True,
                      compatible_runtime_identities={"codex": "runtime:1"},
                      checked_runtime_identities={"codex": "runtime:1"})
        values.update(overrides)
        return AppSettings(**values)

    def test_automation_off(self):
        tooltip = tray_tooltip_text(
            self.settings(automation_enabled=False), self.state(), now=100
        )
        self.assertEqual("UsageLoop · Automation off", tooltip)

    def test_active_countdown(self):
        tooltip = tray_tooltip_text(
            self.settings(), self.state(status="Ready", reset_at=13_360), now=100
        )
        self.assertEqual("UsageLoop · 3h 41m left", tooltip)

    def test_daily_next_start(self):
        reset = datetime(2026, 9, 1, 5, 0).timestamp()
        now = datetime(2026, 9, 1, 5, 2).timestamp()
        tooltip = tray_tooltip_text(
            self.settings(
                schedule_mode="daily", daily_start_hour=4, daily_start_minute=0
            ),
            self.state(reset_at=int(reset)),
            now=now,
        )
        self.assertEqual("UsageLoop · Waiting for scheduled start tomorrow at 4:00 AM", tooltip)

    def test_weekly_overnight_pause_uses_next_first_start(self):
        reset = datetime(2026, 8, 30, 22, 0).timestamp()
        now = datetime(2026, 8, 31, 3, 0).timestamp()
        tooltip = tray_tooltip_text(
            self.settings(
                schedule_mode="weekly",
                weekly_start_times=((4, 0),) * 5 + ((5, 0),) * 2,
            ),
            self.state(reset_at=int(reset)),
            now=now,
        )

        self.assertEqual("UsageLoop · Overnight pause · first start today at 4:00 AM", tooltip)

    def test_healthy_rollover_due_now_never_reports_status_unavailable(self):
        tooltip = tray_tooltip_text(
            self.settings(
                compatible_runtime_identities={"codex": "runtime:1"},
                checked_runtime_identities={"codex": "runtime:1"},
            ),
            self.state(status="Ready", reset_at=100),
            now=161,
        )

        self.assertEqual("UsageLoop · Next window due now", tooltip)
        self.assertNotIn("Status unavailable", tooltip)

    def test_bootstrap_without_a_first_window_has_a_clear_tooltip(self):
        tooltip = tray_tooltip_text(
            self.settings(
                compatible_runtime_identities={"codex": "runtime:1"},
                checked_runtime_identities={"codex": "runtime:1"},
            ),
            self.state(status="Ready", reset_at=None, quota_state="UNANCHORED",
                       weekly_used_percent=20, usage_checked_at=90),
            now=100,
        )

        self.assertEqual("UsageLoop · Waiting for first window", tooltip)

    def test_waiting_for_codex_status(self):
        tooltip = tray_tooltip_text(self.settings(), self.state(), now=100)
        self.assertEqual("UsageLoop · Waiting for Codex status", tooltip)

    def test_no_cached_state_waits_for_codex_status(self):
        tooltip = tray_tooltip_text(self.settings(), None, now=100)
        self.assertEqual("UsageLoop · Waiting for Codex status", tooltip)

    def test_needs_attention(self):
        tooltip = tray_tooltip_text(
            self.settings(), self.state(status="Needs attention"), now=100
        )
        self.assertEqual("UsageLoop · Needs attention", tooltip)

    def test_unknown_or_degraded_state_is_consumer_safe(self):
        internal_status = "INTERNAL_DEGRADED_42"
        tooltip = tray_tooltip_text(
            self.settings(), self.state(status=internal_status), now=100
        )
        self.assertEqual("UsageLoop · Status unavailable", tooltip)
        self.assertNotIn(internal_status, tooltip)
        self.assertLessEqual(len(tooltip), 127)




class FirstRunStateMappingTests(unittest.TestCase):
    """A provider that has never been checked must not sound like one that has."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def provider(self, **overrides):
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

    def test_detected_with_no_evidence_and_automation_off_offers_setup(self):
        presented = present_provider_state(
            self.provider(), now=100, automation_enabled=False
        )
        self.assertEqual("AUTOMATION OFF", presented.status)
        self.assertEqual("No reset clock verified yet", presented.headline)
        self.assertIn("Turn on UsageLoop", presented.detail)
        self.assertEqual("neutral", presented.tone)

    def test_detected_with_no_evidence_and_automation_on_says_not_checked(self):
        presented = present_provider_state(
            self.provider(), now=100, automation_enabled=True
        )
        self.assertEqual("WAITING FOR RESET", presented.status)
        self.assertEqual("No reset clock verified yet", presented.headline)
        self.assertEqual("info", presented.tone)

    def test_no_first_run_state_claims_a_reset_it_never_saw(self):
        for enabled in (False, True):
            presented = present_provider_state(
                self.provider(), now=100, automation_enabled=enabled
            )
            with self.subTest(automation=enabled):
                self.assertNotIn("Waiting for reset", presented.headline)
                self.assertEqual("Reset time not verified", presented.reset)
                self.assertEqual("Not checked yet", presented.verified)

    def test_a_known_boundary_still_reports_the_countdown(self):
        presented = present_provider_state(
            self.provider(status="Ready", reset_at=1000, last_verified_at=90),
            now=100,
            automation_enabled=True,
        )
        self.assertEqual("CLOCK RUNNING", presented.status)
        self.assertEqual("0h 15m", presented.headline)

    def test_an_ended_window_is_waiting_not_not_checked(self):
        presented = present_provider_state(
            self.provider(status="Waiting", reset_at=50, last_verified_at=40),
            now=100,
            automation_enabled=False,
        )
        self.assertEqual("AUTOMATION OFF", presented.status)
        self.assertEqual("Reset reached", presented.headline)
        self.assertIn("Turn UsageLoop on", presented.detail)

    def test_needs_attention_still_wins_over_first_run_wording(self):
        presented = present_provider_state(
            self.provider(status="Needs attention"), now=100, automation_enabled=False
        )
        self.assertEqual("NEEDS ATTENTION", presented.status)

    def test_starting_still_wins_over_first_run_wording(self):
        presented = present_provider_state(
            self.provider(status="Starting"), now=100, automation_enabled=False
        )
        self.assertEqual("STARTING NEXT WINDOW", presented.status)

    def test_consumer_copy_explains_quota_and_sync_without_internal_terms(self):
        presented = present_provider_state(
            self.provider(
                status="Ready",
                reset_at=1_700_001_000,
                last_verified_at=1_700_000_090,
                last_action="Started and verified the next window",
            ),
            now=1_700_000_100,
            automation_enabled=True,
        )
        self.assertTrue(presented.verified.startswith("Last synced "))
        self.assertIn("Last automatic start", presented.action)
        self.assertIn("Successful", presented.action)

    def test_unverified_start_is_never_presented_as_successful(self):
        presented = present_provider_state(
            self.provider(
                status="Needs attention",
                last_action="Start not verified; no retry",
            ),
            now=1_700_000_100,
            automation_enabled=True,
        )

        self.assertEqual(
            "Last automatic start: Outcome unclear · No retry",
            presented.action,
        )
        self.assertNotIn("Successful", presented.action)

    def test_every_declared_chain_outcome_has_consumer_copy(self):
        self.assertEqual(CHAIN_RESULT_OUTCOMES, frozenset(CHAIN_OUTCOME_COPY))
        for outcome in CHAIN_RESULT_OUTCOMES:
            with self.subTest(outcome=outcome):
                copy = _automatic_action_copy(
                    self.provider(last_action=outcome, last_verified_at=90),
                    now=100,
                )
                self.assertTrue(copy.startswith("Last automatic start:"))
                self.assertNotIn(outcome, copy)
                self.assertNotIn(outcome.replace("_", " ").title(), copy)

    def test_weekly_protection_outcomes_name_the_weekly_guard(self):
        for outcome in ("WEEKLY_UNAVAILABLE", "WEEKLY_EXHAUSTED"):
            with self.subTest(outcome=outcome):
                copy = _automatic_action_copy(
                    self.provider(last_action=outcome), now=100
                )
                self.assertIn("Weekly", copy)
                self.assertNotIn(outcome, copy)

    def test_daily_example_uses_past_tense_and_tomorrow_after_a_missed_time(self):
        zone = ZoneInfo("America/Toronto")
        now = datetime(2026, 9, 1, 7, 9, tzinfo=zone).timestamp()
        reset = datetime(2026, 9, 1, 5, 9, tzinfo=zone).timestamp()

        copy = daily_schedule_example(
            reset, hour=4, minute=0, now=now, timezone=zone
        )

        self.assertEqual(
            "Your previous window ended today at 5:09 AM. "
            "UsageLoop will start the next one tomorrow at 4:00 AM.",
            copy,
        )

    def test_daily_example_uses_future_tense_and_truthful_days(self):
        zone = ZoneInfo("America/Toronto")
        now = datetime(2026, 9, 1, 7, 9, tzinfo=zone).timestamp()
        reset = datetime(2026, 9, 1, 13, 30, tzinfo=zone).timestamp()

        copy = daily_schedule_example(
            reset, hour=4, minute=0, now=now, timezone=zone
        )

        self.assertEqual(
            "Your current window ends today at 1:30 PM. "
            "UsageLoop will start the next one tomorrow at 4:00 AM.",
            copy,
        )

    def test_daily_example_uses_explicit_dates_when_the_reset_is_distant(self):
        zone = ZoneInfo("America/Toronto")
        now = datetime(2026, 9, 1, 7, 9, tzinfo=zone).timestamp()
        reset = datetime(2026, 9, 10, 13, 30, tzinfo=zone).timestamp()

        copy = daily_schedule_example(
            reset, hour=4, minute=0, now=now, timezone=zone
        )

        self.assertEqual(
            "Your current window ends Thu, Sep 10 at 1:30 PM. "
            "UsageLoop will start the next one Fri, Sep 11 at 4:00 AM.",
            copy,
        )

    def test_daily_example_says_when_the_scheduled_start_is_due_now(self):
        zone = ZoneInfo("America/Toronto")
        now = datetime(2026, 9, 1, 7, 9, tzinfo=zone).timestamp()
        reset = datetime(2026, 9, 1, 1, 0, tzinfo=zone).timestamp()

        copy = daily_schedule_example(
            reset, hour=4, minute=0, now=now, timezone=zone
        )

        self.assertEqual(
            "Your previous window ended today at 1:00 AM. "
            "UsageLoop is due to start the next one now.",
            copy,
        )

    def test_missing_provider_is_unchanged(self):
        presented = present_provider_state(
            self.provider(installed=False), now=100, automation_enabled=False
        )
        self.assertEqual("NEEDS ATTENTION", presented.status)



if __name__ == "__main__":
    unittest.main()

"""Disposable packaged MainWindow acceptance. No production provider or startup I/O."""
from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import time
import traceback
from unittest.mock import patch

from PySide6.QtCore import QPoint, QSettings, QTimer
from PySide6.QtGui import QFontDatabase, QTextLayout
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from . import i18n
from .agy_activity import read_agy_activity
from .app_controller import ApplicationController
from .app_state import AppSettings, AppStateStore, ProviderViewState
from .desktop import MainWindow
from .diagnostics import ConnectionStatus
from .history import SafeHistory
from .product import PRODUCT
from .transport import TransportTimeoutError
from .monitoring import normalize_activity, MonitoringSnapshot, normalize_monitoring
from .updates import HostArtifact, UpdateCheckResult, parse_release


def require(condition: bool, detail: str) -> None:
    # PyInstaller optimizes away assert statements.
    if not condition:
        raise RuntimeError(detail)


class SyntheticProvider:
    provider_id = "codex"

    def __init__(self, root: Path):
        now = time.time()
        self.state = ProviderViewState(
            "codex", "Codex", True, True, "Ready", "Fixed reset verified.",
            runtime_identity="synthetic-runtime", runtime_version="fixture",
            reset_at=int(now + 3600), last_verified_at=now, used_percent=18,
            usage_checked_at=now, weekly_used_percent=34,
            weekly_reset_at=int(now + 86400), quota_state="ANCHORED",
            last_action="ANCHOR_NOT_VERIFIED", outcome_category="GUARDED",
        )
        self.history = SafeHistory(root / "history.jsonl")
        self.history.record_error("packaged_acceptance_synthetic")

    def detect(self):
        return self.state

    def check_connection(self, _runtime_identity: str | None) -> ConnectionStatus:
        return ConnectionStatus.SIGN_IN_REQUIRED

    def read_usage_snapshot(self, _runtime_identity: str) -> MonitoringSnapshot:
        now = int(time.time())
        return normalize_monitoring({
            "rateLimits": {
                "limitId": "codex", "planType": "plus",
                "primary": {"usedPercent": 18, "windowDurationMins": 300, "resetsAt": self.state.reset_at},
                "secondary": {"usedPercent": 90, "windowDurationMins": 10080, "resetsAt": now + 86400},
            },
            "rateLimitResetCredits": {"availableCount": 2, "credits": [
                {"id": "fixture-soon", "status": "available", "resetType": "codexRateLimits",
                 "grantedAt": now - 86400, "expiresAt": now + 18000},
                {"id": "fixture-later", "status": "available", "resetType": "codexRateLimits",
                 "grantedAt": now - 86400, "expiresAt": now + 8 * 86400},
            ]},
        }, now)

    def read_token_activity(self, _runtime_identity: str):
        now = time.time()
        today = datetime.fromtimestamp(now, timezone.utc).date()
        samples = [(6, 730_000), (5, 5_420_000), (4, 1_200_000),
                   (2, 2_640_000), (1, 0), (0, 820_000)]
        return normalize_activity({
            "summary": {"lifetimeTokens": 42_420_000},
            "dailyUsageBuckets": [
                {"startDate": (today - timedelta(days=offset)).isoformat(), "tokens": amount}
                for offset, amount in samples
            ],
        }, now)

    def __getattr__(self, name):
        raise RuntimeError(f"Acceptance must not perform provider operation: {name}")


class SyntheticAgyActivity:
    provider_id = "agy"

    def __init__(self, root: Path):
        self.gemini_root = root / "gemini"
        logs = self.gemini_root / "antigravity" / "brain" / "mock" / ".system_generated" / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        record = {
            "type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 3,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "input_tokens": 20, "output_tokens": 15, "cache_read_tokens": 200,
        }
        (logs / "transcript.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    def detect(self):
        return ProviderViewState.waiting("agy", "Antigravity", installed=False)

    def read_token_activity(self, _identity):
        return read_agy_activity(now=time.time(), gemini_root=self.gemini_root)


class NoStartup:
    def is_enabled(self):
        return False

    def set_enabled(self, _enabled):
        raise RuntimeError("Acceptance must not change startup registration")


class SyntheticUpdater:
    def __init__(self):
        self.checks = 0
        artifact = HostArtifact.for_host(PRODUCT.version)
        self.notes = ("Update notes keep wrapped sentences together.",
                      "The update panel shows the published changes.")
        release_url = "https://github.com/fixture/usageloop-dual/releases/latest"
        self.release = parse_release({
            "tag_name": PRODUCT.version,
            "html_url": release_url,
            "body": ("A sample introduction.\n\n## Update summary\n"
                     "- **Update notes** keep wrapped\n  sentences together.\n"
                     "- The update panel shows the [published changes](https://example.invalid).\n"
                     "## Other details\n- Quit from the tray."),
            "assets": [
                {"name": name, "browser_download_url": f"{release_url}/{name}"}
                for name in (artifact.payload_name, artifact.checksum_name)
            ],
        }, installed_version="0.0.0")

    def check(self):
        self.checks += 1
        return UpdateCheckResult("update_available", self.release)

    def __getattr__(self, name):
        raise RuntimeError(f"Acceptance must not download or install: {name}")


def run_ui_acceptance(app: QApplication, output: Path) -> int:
    """Capture real packaged widgets and fail with a report, never an error dialog."""
    output.mkdir(parents=True, exist_ok=True)
    report = {"version": PRODUCT.version, "qt_platform": app.platformName(),
              "tray_available": QSystemTrayIcon.isSystemTrayAvailable(), "languages": []}
    previous_language = i18n.current_language()
    app.setStyle("Fusion")
    try:
        with tempfile.TemporaryDirectory(prefix="usageloop-ui-acceptance-") as directory:
            root = Path(directory)
            # Patch only the language store; every other persistent path is explicit.
            def settings_factory(*_args):
                return QSettings(str(root / "language.ini"), QSettings.Format.IniFormat)
            settings_factory.Status = QSettings.Status
            with patch.object(i18n, "QSettings", settings_factory), \
                    patch.dict(os.environ, {"USAGELOOP_LANGUAGE": ""}):
                for language, _label in i18n.LANGUAGES:
                    if language == "system":
                        continue
                    i18n.save_language(language)
                    i18n.configure_language()
                    require(i18n.current_language() == language, "Saved language did not reload")
                    require(i18n.tr("Unknown acceptance key") == "Unknown acceptance key", "English fallback failed")
                    store = AppStateStore(root / f"{language}.json")
                    store.save(AppSettings(first_run_complete=True, schedule_mode="daily",
                                           daily_start_hour=6, daily_start_minute=45), {})
                    provider = SyntheticProvider(root)
                    agy = SyntheticAgyActivity(root)
                    controller = ApplicationController([provider, agy], store)
                    controller.start()
                    updater = SyntheticUpdater()
                    window = MainWindow(controller, controller.providers, NoStartup(),
                        updater=updater, confirm_enable=lambda: False,
                        confirm_bootstrap=lambda: False, confirm_install=lambda _v: False)
                    window.clock_timer.stop()
                    window.automation_timer.stop()
                    before = asdict(controller.settings)
                    require(not before["automation_enabled"], "Synthetic automation must be off")
                    target = output / language
                    target.mkdir(exist_ok=True)
                    for width, height in ((720, 560), (1366, 768)):
                        window.resize(width, height)
                        window.show()
                        for nav, (page, name) in enumerate(zip(
                            window.NAV_PAGES, ("dashboard", "schedule", "history", "settings", "about")
                        )):
                            window.nav_buttons[nav].click()
                            for _ in range(4):
                                app.processEvents()
                            require(window.pages.currentIndex() == page, "Navigation failed")
                            require(window.size().width() == width, "Window exceeded supported width")
                            if page == window.SETTINGS_PAGE:
                                require(window.language_choice.currentData() == language, "Language selection mismatch")
                                def row_y(control):
                                    return control.mapTo(window, QPoint()).y()
                                require(max(row_y(window.automation_toggle), row_y(window.startup_toggle))
                                        < row_y(window.language_choice)
                                        < row_y(window.monitoring_options.interval), "Settings order changed")
                            if page == window.SCHEDULE_PAGE:
                                require(window.schedule_mode.isVisible(), "Schedule editor not visible")
                            if page == window.HISTORY_PAGE:
                                require(window.history_tabs.count() == 2, "Provider histories missing")
                                window.history_tabs.setCurrentWidget(window.history_lists["agy"])
                                require(not window.activity_dashboard_button.isVisible(),
                                        "Codex activity is visible on the Antigravity tab")
                                require(window.agy_activity_button.isVisible(),
                                        "Antigravity activity is missing from its history tab")
                                window.history_tabs.setCurrentWidget(window.history_lists["codex"])
                                require(window.activity_dashboard_button.isVisible(),
                                        "Codex activity is missing from the Codex tab")
                                require(not window.agy_activity_button.isVisible(),
                                        "Antigravity activity is visible on the Codex tab")
                            if page == window.ABOUT_PAGE:
                                require(window.update_panel.isVisible(), "Updates missing from About")
                                require(window.update_panel.action_button.isVisible(), "Update action missing")
                            require(window.grab().save(str(target / f"{name}-{width}x{height}.png")), "Capture failed")
                    window.nav_buttons[window.NAV_PAGES.index(window.SETTINGS_PAGE)].click()
                    state_before_connection = store.path.read_bytes()
                    window.connection_button.click()
                    require(window.thread_pool.waitForDone(5_000), "Connection check did not finish")
                    app.processEvents()
                    require(window.connection_status.text() == i18n.tr("Codex sign-in needed"),
                            "Connection result is missing or untranslated")
                    require(store.path.read_bytes() == state_before_connection, "Connection check changed settings")
                    card = window.settings_connection_card
                    window.pages.widget(1).ensureWidgetVisible(card)
                    app.processEvents()
                    require(card.grab().save(str(target / "connection.png")), "Connection capture failed")
                    window.nav_buttons[0].click()
                    window.refresh_usage_button.click()
                    require(window.thread_pool.waitForDone(5_000), "Snapshot read did not finish")
                    app.processEvents()
                    require(window.usage_cards.reset_count.text() == i18n.tr("{0} available").format(2),
                            "Banked resets missing from dashboard")
                    require(window.usage_cards.metrics["five_hour"][2].value() == 82,
                            "Five-hour allowance missing from dashboard")
                    require(window.usage_cards.countdown.text() and window.usage_cards.pace.text(),
                            "Reported countdown or usage pace missing")
                    window.resize(1366, 900)
                    # This presentation-only fixture never enables a scheduler timer.
                    # Simulate a routine already underway with a confirmed reset.
                    start = datetime.now() - timedelta(hours=2)
                    times = ((start.hour, start.minute),) * 5 + ((start.hour, 0),) * 2
                    demo = replace(controller.settings, automation_enabled=True, schedule_mode="weekly",
                                   weekly_start_times=times,
                                   compatible_runtime_identities={"codex": provider.state.runtime_identity})
                    healthy = replace(provider.state, last_action=None, outcome_category=None)
                    with patch.object(controller, "settings", demo), patch.dict(controller.states, codex=healthy):
                        window.refresh_clock()
                        for _ in range(4):
                            app.processEvents()
                        require(window.automation_toggle.isChecked(), "Preview automation control is off")
                        require(window.schedule_card.manage_button.height()
                                >= window.schedule_card.manage_button.minimumSizeHint().height(),
                                "Preview schedule actions did not finish laying out")
                        require(window.grab().save(str(target / "dashboard-usage.png")), "Usage dashboard capture failed")
                    window.refresh_clock()
                    window.usage_cards.reset_details_button.click()
                    snapshot = window.usage_snapshot
                    require(snapshot is not None and snapshot.isVisible(), "Usage snapshot did not open")
                    require(snapshot.reset_credits.text() == "2", "Banked resets missing from snapshot")
                    require(i18n.tr("{0:g}% remaining").format(82) in snapshot.allowance_rows["five_hour"][1].text(),
                            "Five-hour allowance missing from snapshot")
                    require(snapshot.tabs.currentIndex() == snapshot.RESETS_TAB and snapshot.reset_rows,
                            "Reset details did not open the expiry rows")
                    require(controller.settings.monitoring.interval_minutes == 0, "Background refresh was not opt-in")
                    require(asdict(store.load()) == before, "Snapshot changed usage or automation settings")
                    app.processEvents()
                    require(all(expiry.isVisible() for _, expiry, _, _ in snapshot.reset_rows),
                            "Banked reset expiry rows did not become visible")
                    require(snapshot.grab().save(str(target / "banked-resets.png")), "Banked resets capture failed")
                    snapshot.tabs.setCurrentIndex(snapshot.ALLOWANCE_TAB)
                    app.processEvents()
                    require(snapshot.grab().save(str(target / "usage-snapshot.png")), "Snapshot capture failed")
                    snapshot.tabs.setCurrentIndex(snapshot.ACTIVITY_TAB)
                    snapshot.activity_button.click()
                    require(window.thread_pool.waitForDone(5_000), "Token activity did not finish")
                    app.processEvents()
                    require(snapshot.activity_grid.count() == 21, "Seven-day activity did not render")
                    require(snapshot.activity_values[1].text() == i18n.tr("{0} of {1}").format(
                        i18n.ui_locale().toString(6), i18n.ui_locale().toString(7)),
                        "Activity missing-data count is incorrect")
                    app.processEvents()
                    require(all(snapshot.activity_grid.itemAt(index).widget().isVisible()
                                for index in range(snapshot.activity_grid.count())),
                            "Daily activity rows did not become visible")
                    received_label = i18n.tr("Last successful check: {0}").partition("{0}")[0]
                    require(snapshot.activity_status.text().startswith(received_label),
                            "Activity check time did not render")
                    require(snapshot.activity_note.isVisible() and snapshot.activity_note.text() ==
                            i18n.tr("Codex totals can arrive late or change after a check."),
                            "Codex data freshness note is missing")
                    require(snapshot.activity_note.height() >=
                            snapshot.activity_note.heightForWidth(snapshot.activity_note.width()),
                            "Codex data freshness note is clipped")
                    require(snapshot.grab().save(str(target / "token-activity.png")), "Token activity capture failed")
                    snapshot.activity_range.setCurrentIndex(snapshot.activity_range.findData(14))
                    require(snapshot.activity_grid.count() == 42, "Fourteen-day activity did not render")
                    snapshot.activity_button.click()
                    require(snapshot.activity is None and not snapshot.activity_button.isEnabled(),
                            "Manual refresh kept a previous account reading")
                    snapshot.close()
                    window.show_usage_snapshot(tab=snapshot.ACTIVITY_TAB, refresh=False)
                    require(window.thread_pool.waitForDone(5_000), "Closed-view activity read did not finish")
                    app.processEvents()
                    require(snapshot.activity is None and snapshot.activity_button.isEnabled(),
                            "An old activity read entered a reopened view")
                    with patch.object(provider, "read_token_activity", side_effect=TransportTimeoutError()):
                        snapshot.activity_button.click()
                        require(window.thread_pool.waitForDone(5_000), "Failed activity read did not finish")
                        app.processEvents()
                    require(snapshot.activity is None and snapshot.read_status.text() ==
                            i18n.tr("Couldn’t load Codex activity.") and snapshot.activity_button.isEnabled(),
                            "Failed activity read did not clear the view or allow retry")
                    snapshot.activity_button.click()
                    require(window.thread_pool.waitForDone(5_000), "Activity retry did not finish")
                    app.processEvents()
                    require(snapshot.activity_grid.count() == 42 and snapshot.read_status.isHidden(),
                            "Activity retry did not restore results")
                    snapshot.close()
                    window.nav_buttons[window.NAV_PAGES.index(window.HISTORY_PAGE)].click()
                    window.history_tabs.setCurrentWidget(window.history_lists["agy"])
                    window.agy_activity_button.click()
                    require(window.thread_pool.waitForDone(5_000), "Antigravity activity read did not finish")
                    app.processEvents()
                    agy_dialog = window.agy_activity_dialog
                    require(agy_dialog is not None and agy_dialog.isVisible()
                            and agy_dialog.windowTitle() == i18n.tr("Antigravity activity"),
                            "The Antigravity activity dialog did not open")
                    require(agy_dialog.activity_values[0].text() == i18n.ui_locale().toString(35),
                            "Antigravity activity did not render the local total")
                    require(agy_dialog.tab_bar.isHidden() and snapshot.activity is None,
                            "Antigravity activity exposed Codex data")
                    require(agy_dialog.grab().save(str(target / "antigravity-activity.png")),
                            "Antigravity activity capture failed")
                    agy_dialog.activity_range.setCurrentIndex(agy_dialog.activity_range.findData(14))
                    require(agy_dialog.activity_grid.count() == 42,
                            "Antigravity fourteen-day activity did not render")
                    agy_dialog.close()
                    window.show_mini_usage()
                    mini = window.mini_usage_window
                    require(mini is not None and mini.countdown.text() and mini.bar.value() == 82,
                            "Mini view did not use the shared allowance snapshot")
                    app.processEvents()
                    require(mini.grab().save(str(target / "mini-usage.png")), "Mini view capture failed")
                    mini.close()
                    window.nav_buttons[window.NAV_PAGES.index(window.ABOUT_PAGE)].click()
                    require(updater.checks == 0, "Updater checked without a click")
                    window.update_panel.action_button.click()
                    deadline = time.monotonic() + 5
                    while window.update_panel.state == "checking" and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.01)
                    require(updater.checks == 1 and window.update_panel.state == "available", "Manual update check failed")
                    notes_label = window.update_panel.notes_label
                    require(notes_label.isVisible() and notes_label.text().splitlines()[1:]
                            == [f"• {note}" for note in updater.notes],
                            "Update summary did not render as two complete items")
                    for _ in range(4):
                        app.processEvents()
                    require(window.update_panel.action_button.text() == i18n.tr(
                        "Download installer" if window.is_windows else "Download update"), "Untranslated update action")
                    require(window.grab().save(str(target / "update-available.png")), "Update capture failed")
                    # Use the actual connected language control. It must save without
                    # changing this session, scheduling, or automation.
                    next_language = "en" if language != "en" else "ja"
                    window.language_choice.setCurrentIndex(window.language_choice.findData(next_language))
                    require(i18n.language_preference() == next_language, "Language control did not save")
                    require(i18n.current_language() == language, "Language changed mid-session")
                    require(asdict(controller.settings) == before, "Language changed automation or schedule")
                    require(asdict(store.load()) == before, "Language changed saved app settings")
                    captured = []
                    def cancel_confirmation():
                        dialog = app.activeModalWidget()
                        if isinstance(dialog, QMessageBox):
                            captured.append(dialog.grab().save(str(target / "confirmation.png")))
                            dialog.reject()
                    QTimer.singleShot(0, cancel_confirmation)
                    require(not window.update_panel._confirm_install(PRODUCT.version), "Confirmation did not cancel")
                    require(captured == [True], "Actual install confirmation was not captured")
                    window.show_page(window.SCHEDULE_PAGE)
                    window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
                    app.processEvents()
                    require(window.weekly_schedule_panel.isVisible()
                            and window.weekly_schedule_panel.grab().save(str(target / "weekly-schedule.png")),
                            "Weekly schedule capture failed")
                    glyphs = None
                    if language == "ja" and QFontDatabase.families():
                        layout = QTextLayout("日本語 設定 更新 開始を確認できません", window.font())
                        layout.beginLayout()
                        layout.createLine()
                        layout.endLayout()
                        glyphs = [glyph for run in layout.glyphRuns() for glyph in run.glyphIndexes()]
                        require(bool(glyphs) and all(glyphs), "Japanese glyphs missing")
                    report["languages"].append({"language": language, "pages": window.pages.count(),
                        "sizes": [[720, 560], [1366, 768]], "manual_update": True,
                        "language_saved_without_settings_changes": True, "usage_snapshot": True,
                        "connection_check": True, "activity_refresh": True,
                        "japanese_glyphs": len(glyphs) if glyphs else None})
                    window.force_close = True
                    window.close()
                    window.deleteLater()
                    app.processEvents()
        report["passed"] = True
        return 0
    except Exception:
        report["passed"] = False
        report["failure"] = traceback.format_exc()
        return 1
    finally:
        i18n._language = previous_language
        (output / "acceptance.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
